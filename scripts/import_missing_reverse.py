#!/usr/bin/env python3
"""Additive, reversible import of BRuKS cross-reference articles without Chinese text.

The first importer skipped every BRuKS article whose body has no Chinese text, so
cross-references such as «проверить» («сов. см. проверять»), «купить», «сделать»
are missing from the database. This tool ONLY INSERTS those missing rows.

* It never UPDATEs an existing row and never DELETEs one that it did not insert.
* plan: read-only PostgreSQL transaction; writes a private SQLite plan file.
* apply: explicit database-name confirmation, durable journal, re-check of every
  row before insert (re-running is safe), post-write verification per batch.
* rollback: deletes only rows that still match the planned content exactly and
  have an ID above the baseline recorded before the first insert.

No application settings or .env are read. Credentials come from explicit DB_*
environment variables (or the NAME of a variable that holds a PostgreSQL URL).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))
from backfill_articles import (  # noqa: E402  (shared, already tested safety helpers)
    SafetyError, assert_regular, connect, encode, file_hash, fingerprint, meta,
    private_database, process_lock, put_meta, read_database, require_schema,
    source_manifest,
)
from dictionary_sources import iter_source_articles  # noqa: E402
from dictapp.reverse_article import parse_reverse_article  # noqa: E402

# Same definitions as scripts/import_dsl.py, so "no Chinese" means exactly what
# the first importer meant when it logged NO_HANZI and skipped the article.
_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_TAG_RE = re.compile(r"\[/?[A-Za-z0-9*]+\]")
_BRACE_RE = re.compile(r"\{[^}]*\}")
_REF_RE = re.compile(r"\[ref\](.*?)\[/ref\]", re.IGNORECASE | re.DOTALL)

# Matches the partial index ix_entries_ru_prefix80, and uses the database's own
# lower() on both sides, so the locale cannot make Python and SQL disagree.
LOOKUP_SQL = """left(lower(ru), 80) = ANY(SELECT left(lower(x), 80) FROM unnest($1::text[]) AS x)
    AND ru IS NOT NULL AND btrim(ru) <> '' AND btrim(ru) <> '_'"""
ROW_FIELDS = "id, hanzi, pinyin, ru, pos, examples, raw_dsl, article::text AS article"
ADVISORY_LOCK = 7740413


def normalize_head(value: str) -> str:
    value = (value or "").replace("﻿", "").replace(" ", " ")
    return re.sub(r"[ \t]+", " ", value).strip()


def clean_dsl_text(value: str) -> str:
    text = (value or "").replace("﻿", "").replace(" ", " ")
    text = _TAG_RE.sub("", text)
    text = _BRACE_RE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def legacy_html(body: str) -> str:
    """Same text the first importer stored in `examples` (kept for parity)."""
    text = (body or "").replace("﻿", "").replace(" ", " ")

    def link(match):
        label = match.group(1).strip()
        return f'<a href="/search?q={label}">{label}</a>' if label else ""

    text = _REF_RE.sub(link, text)
    text = _TAG_RE.sub("", text)
    text = _BRACE_RE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip().replace("\n", "<br>")


_LETTER = re.compile(r"[A-Za-zА-Яа-яЁё0-9]")


def _reference_rows(article: dict):
    """(text, references) for each row, exactly as the app lays them out."""
    if article.get("version") == 2:
        for block in article.get("blocks", []):
            yield block["text"], block.get("references", [])
    else:
        for sense in article.get("senses", []):
            if sense.get("definition") or sense.get("number") is not None or sense.get("references"):
                yield sense["definition"], sense.get("references", [])


def _bounded(text: str, start: int, end: int) -> bool:
    return not (start > 0 and _LETTER.match(text[start - 1])) and not (end < len(text) and _LETTER.match(text[end]))


def disambiguate_references(article: dict) -> int:
    """Make the app underline the intended word, not a substring of an earlier one.

    The iOS renderer links the FIRST occurrence of a reference label in the row,
    so «тж. сделаться, сов. см. делать» underlines the «делать» inside
    «сделаться». The label (link text used only for locating it) is extended to
    the left, whole words at a time, until its first occurrence is the intended
    whole-word one. Targets, text and raw DSL are never changed. Returns the
    number of references changed.
    """
    changed = 0
    for text, references in _reference_rows(article):
        search_from = 0
        for reference in references:
            label = reference.get("label") or reference["target"]
            first = text.find(label, search_from)
            if first < 0:
                first = text.find(reference["target"], search_from)
                label = reference["target"]
            if first < 0:
                continue
            if _bounded(text, first, first + len(label)):
                search_from = first + len(label)
                continue
            intended = next((m.start() for m in re.finditer(re.escape(label), text)
                             if m.start() >= search_from and _bounded(text, m.start(), m.end())), None)
            if intended is None:
                search_from = first + len(label)  # nothing better exists: keep parser output
                continue
            words = [m.start() for m in re.finditer(r"\S+", text[search_from:intended])]
            for word_start in reversed(words):
                start = search_from + word_start
                candidate = text[start:intended + len(label)]
                if text.find(candidate, search_from) == start:
                    reference["label"] = candidate
                    changed += 1
                    break
            search_from = intended + len(label)
    return changed


def candidate_key(head: str, body: str) -> str:
    return hashlib.sha256((head + "\0" + body).encode("utf-8")).hexdigest()


def build_candidates(source_dir):
    """Articles with no Chinese text, parsed with the production reverse parser."""
    counts, seen, items = Counter(), set(), []
    for article in iter_source_articles(Path(source_dir), source_names={"dabruks.dsl"}):
        if _CJK_RE.search(clean_dsl_text(article.body)):
            continue
        counts["without_chinese"] += 1
        for raw_head in article.heads:
            head = normalize_head(raw_head)
            parsed = parse_reverse_article(head, article.body) if head else None
            if parsed is None:
                counts["unsupported_format"] += 1
                continue
            key = candidate_key(head, article.body)
            if key in seen:
                counts["duplicate_in_source"] += 1
                continue
            seen.add(key)
            if disambiguate_references(parsed):
                counts["link_labels_extended"] += 1
            items.append({"key": key, "head": head, "raw": article.body,
                          "article": encode(parsed), "examples": legacy_html(article.body)})
    return items, counts


def row_is_unchanged(row, item) -> bool:
    """True only for a row that is exactly what this tool would have inserted."""
    return (row["hanzi"] == "" and row["pinyin"] is None and row["pos"] is None
            and row["ru"] == item["head"] and row["raw_dsl"] == item["raw"]
            and row["examples"] == item["examples"]
            and json.loads(row["article"]) == json.loads(item["article"]))


async def existing_pairs(db, heads):
    rows = await db.fetch(f"SELECT ru, raw_dsl FROM public.entries WHERE {LOOKUP_SQL}", heads)
    return {(row["ru"], row["raw_dsl"]) for row in rows}


async def sequence_state(db):
    """Inserting would fail (not corrupt) if the ID sequence were behind max(id)."""
    maximum = await db.fetchval("SELECT coalesce(max(id), 0) FROM public.entries")
    sequence = await db.fetchval("SELECT pg_get_serial_sequence('public.entries', 'id')")
    if not sequence or not re.fullmatch(r'[A-Za-z0-9_."]+', sequence):
        return False, maximum, "entries.id has no serial sequence"
    row = await db.fetchrow(f"SELECT last_value, is_called FROM {sequence}")
    ok = row["last_value"] >= maximum if row["is_called"] else row["last_value"] > maximum
    return ok, maximum, f"sequence last_value={row['last_value']}"


def batches(rows, size):
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


def export_items(source_dir, output):
    """No database: freeze the candidates into one small private file.

    The server does not need the 380 MB source dictionary: only this file.
    """
    items, counts = build_candidates(source_dir)
    exported = private_database(output)
    try:
        put_meta(exported, "kind", "insert_items")
        put_meta(exported, "complete", False)
        put_meta(exported, "sources", source_manifest(source_dir))
        exported.execute("CREATE TABLE items (key TEXT PRIMARY KEY, head TEXT NOT NULL, raw TEXT NOT NULL,"
                         " article TEXT NOT NULL, examples TEXT NOT NULL)")
        exported.executemany("INSERT INTO items VALUES (?,?,?,?,?)",
                             [(i["key"], i["head"], i["raw"], i["article"], i["examples"]) for i in items])
        counts["exported"] = len(items)
        put_meta(exported, "counts", dict(counts))
        put_meta(exported, "complete", True)
        exported.commit()
        return dict(counts)
    finally:
        exported.close()


def load_items(source_dir, items_path):
    if bool(source_dir) == bool(items_path):
        raise SafetyError("Give exactly one of --source-dir or --items")
    if source_dir:
        items, counts = build_candidates(source_dir)
        return items, counts, source_manifest(source_dir)
    exported = read_database(items_path, "insert_items")
    try:
        items = [dict(r) for r in exported.execute("SELECT key, head, raw, article, examples FROM items ORDER BY head, key")]
        for item in items:  # the file is data, not trusted code: re-derive what we can
            if item["key"] != candidate_key(item["head"], item["raw"]):
                raise SafetyError("Exported items file is inconsistent")
            if parse_reverse_article(item["head"], item["raw"]) is None:
                raise SafetyError("Exported item no longer parses with this code version")
        return items, Counter(meta(exported, "counts")), meta(exported, "sources")
    finally:
        exported.close()


async def make_plan(source_dir, output, dsn_env=None, chunk=500, items_path=None):
    items, counts, sources = load_items(source_dir, items_path)
    plan = private_database(output)
    db = None
    try:
        put_meta(plan, "kind", "insert_plan")
        put_meta(plan, "complete", False)
        put_meta(plan, "sources", sources)
        plan.execute("CREATE TABLE items (key TEXT PRIMARY KEY, head TEXT NOT NULL, raw TEXT NOT NULL,"
                     " article TEXT NOT NULL, examples TEXT NOT NULL)")
        db, endpoint = await connect(dsn_env)
        async with db.transaction(isolation="repeatable_read", readonly=True):
            await require_schema(db)
            put_meta(plan, "target", await fingerprint(db, endpoint))
            ok, maximum, detail = await sequence_state(db)
            if not ok:
                raise SafetyError("ID sequence is behind the table: " + detail)
            counts["database_bytes"] = await db.fetchval("SELECT pg_database_size(current_database())")
            fresh = []
            for part in batches(items, chunk):
                present = await existing_pairs(db, [item["head"] for item in part])
                for item in part:
                    if (item["head"], item["raw"]) in present:
                        counts["already_present"] += 1
                    else:
                        fresh.append(item)
        for item in fresh:
            plan.execute("INSERT INTO items VALUES (?,?,?,?,?)",
                         (item["key"], item["head"], item["raw"], item["article"], item["examples"]))
        counts["new"] = len(fresh)
        counts["approx_new_bytes"] = sum(len(i["head"]) + 2 * len(i["raw"]) + len(i["article"])
                                         + len(i["examples"]) for i in fresh)
        put_meta(plan, "baseline_max_id_at_plan", maximum)
        put_meta(plan, "counts", dict(counts))
        put_meta(plan, "complete", True)
        plan.commit()
        return dict(counts)
    finally:
        if db is not None:
            await db.close()
        plan.close()


def open_journal(path, plan_hash, target, baseline, rollback):
    path = Path(path)
    if not path.exists():
        if rollback:
            raise SafetyError("Rollback journal does not exist")
        journal = private_database(path)
        put_meta(journal, "kind", "insert_journal")
        put_meta(journal, "plan_sha256", plan_hash)
        put_meta(journal, "target", target)
        put_meta(journal, "baseline_max_id", baseline)
        journal.execute("CREATE TABLE rows (key TEXT PRIMARY KEY, head TEXT NOT NULL,"
                        " entry_id INTEGER, state TEXT NOT NULL)")
        journal.commit()
        return journal
    journal = sqlite3.connect(assert_regular(path))
    journal.row_factory = sqlite3.Row
    journal.execute("PRAGMA synchronous=FULL")
    if meta(journal, "kind") != "insert_journal" or meta(journal, "plan_sha256") != plan_hash:
        journal.close()
        raise SafetyError("Journal belongs to a different plan")
    return journal


INSERT_SQL = ("INSERT INTO public.entries (hanzi, pinyin, ru, pos, examples, raw_dsl, article) "
              "VALUES ('', NULL, $1, NULL, $2, $3, $4::json) RETURNING id")


async def mutate(plan_path, journal_path, confirmed_database, dsn_env=None, batch_size=200,
                 rollback=False, only=None):
    plan = read_database(plan_path, "insert_plan")
    plan_hash = file_hash(plan_path)
    db = journal = None
    try:
        expected = meta(plan, "target")
        if confirmed_database != expected["database"]:
            raise SafetyError("Explicit database confirmation does not match plan")
        items = [dict(r) for r in plan.execute("SELECT key, head, raw, article, examples FROM items ORDER BY head, key")]
        if only:
            items = [i for i in items if i["head"] in only]
        db, endpoint = await connect(dsn_env)
        first_apply = not rollback and not Path(journal_path).exists()
        async with db.transaction(isolation="repeatable_read", readonly=True):
            await require_schema(db)
            current = await fingerprint(db, endpoint)
            # Row count and edge rows legitimately change after our own inserts.
            ignored = set() if first_apply else {"entry_count", "anchor_sha256", "server_version"}
            if {k: v for k, v in current.items() if k not in ignored} != {k: v for k, v in expected.items() if k not in ignored}:
                raise SafetyError("Database identity or content differs from the approved plan")
            if not rollback:
                ok, _, detail = await sequence_state(db)
                if not ok:
                    raise SafetyError("ID sequence is behind the table: " + detail)
            baseline = await db.fetchval("SELECT coalesce(max(id), 0) FROM public.entries")
        with process_lock(journal_path):
            journal = open_journal(journal_path, plan_hash, expected, baseline, rollback)
            baseline = meta(journal, "baseline_max_id")
            counts = Counter()
            for part in batches(items, batch_size):
                if not rollback:
                    journal.executemany("INSERT OR IGNORE INTO rows VALUES (?,?,NULL,'pending')",
                                        [(i["key"], i["head"]) for i in part])
                    journal.commit()  # durable intent BEFORE the database commit
                done = []
                async with db.transaction():
                    await db.execute("SET LOCAL lock_timeout = '5s'")
                    await db.execute("SELECT pg_advisory_xact_lock($1)", ADVISORY_LOCK)
                    heads = [i["head"] for i in part]
                    if rollback:
                        rows = await db.fetch(
                            f"SELECT {ROW_FIELDS} FROM public.entries WHERE {LOOKUP_SQL} "
                            "AND id > $2 AND hanzi = '' ORDER BY id FOR UPDATE", heads, baseline)
                        doomed = []
                        for item in part:
                            for row in rows:
                                if row["ru"] == item["head"] and row["raw_dsl"] == item["raw"]:
                                    if row_is_unchanged(row, item):
                                        doomed.append(row["id"])
                                        done.append((item["key"], row["id"], "rolled_back"))
                                    else:
                                        counts["edited_not_deleted"] += 1
                        if doomed:
                            deleted = await db.fetch("DELETE FROM public.entries WHERE id = ANY($1::int[]) RETURNING id", doomed)
                            if len(deleted) != len(doomed):
                                raise SafetyError("Delete verification failed; database transaction rolled back")
                        counts["deleted"] += len(doomed)
                    else:
                        present = await existing_pairs(db, heads)
                        created = []
                        for item in part:
                            if (item["head"], item["raw"]) in present:
                                counts["already_present"] += 1
                                done.append((item["key"], None, "already_present"))
                                continue
                            new_id = await db.fetchval(INSERT_SQL, item["head"], item["examples"], item["raw"], item["article"])
                            created.append((item, new_id))
                        if created:
                            written = {r["id"]: r for r in await db.fetch(
                                f"SELECT {ROW_FIELDS} FROM public.entries WHERE id = ANY($1::int[])",
                                [new_id for _, new_id in created])}
                            if len(written) != len(created) or any(
                                    not row_is_unchanged(written[new_id], item) for item, new_id in created):
                                raise SafetyError("Post-write verification failed; database transaction rolled back")
                        for item, new_id in created:
                            done.append((item["key"], new_id, "applied"))
                        counts["inserted"] += len(created)
                heads_by_key = {i["key"]: i["head"] for i in part}
                journal.executemany("INSERT OR REPLACE INTO rows VALUES (?,?,?,?)",
                                    [(key, heads_by_key[key], entry_id, state) for key, entry_id, state in done])
                journal.commit()
                print(encode({"progress": dict(counts)}), flush=True)
            if file_hash(plan_path) != plan_hash:
                raise SafetyError("Plan changed during the operation; keep the journal and investigate")
            return dict(counts)
    finally:
        if db is not None:
            await db.close()
        if journal is not None:
            journal.close()
        plan.close()


def inspect(path, kind):
    if kind == "plan":
        connection = read_database(path, "insert_plan")
        result = {"counts": meta(connection, "counts"), "database": meta(connection, "target")["database"],
                  "sha256": file_hash(path)}
        result["canary_heads_in_plan"] = [r["head"] for r in connection.execute(
            "SELECT head FROM items WHERE head IN ('проверить','купить','написать','прочитать',"
            "'сделать','сказать','увидеть','узнать') ORDER BY head")]
    else:
        connection = sqlite3.connect(assert_regular(path).resolve().as_uri() + "?mode=ro", uri=True)
        result = {"states": dict(connection.execute("SELECT state, count(*) FROM rows GROUP BY state").fetchall())}
    connection.close()
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="No database: freeze candidates from the DSL into a small file")
    export.add_argument("--source-dir", required=True)
    export.add_argument("--output", required=True)
    plan = commands.add_parser("plan", help="Read-only dry run; changes nothing in PostgreSQL")
    plan.add_argument("--source-dir", help="Directory with the four DSL files")
    plan.add_argument("--items", help="File made by `export` (alternative to --source-dir)")
    plan.add_argument("--output", required=True)
    plan.add_argument("--dsn-env", help="Name of an env var holding the PostgreSQL URL; otherwise DB_* vars")
    for verb in ("apply", "rollback"):
        command = commands.add_parser(verb, help="Insert missing articles" if verb == "apply"
                                      else "Delete only unchanged rows this tool inserted")
        command.add_argument("--plan", required=True)
        command.add_argument("--journal", required=True)
        command.add_argument("--confirm-database", required=True)
        command.add_argument("--dsn-env")
        command.add_argument("--batch-size", type=int, default=200)
        command.add_argument("--only", help="Comma-separated headwords (use first as a canary)")
    show = commands.add_parser("inspect", help="Print counts of a plan or journal; no database connection")
    show.add_argument("path")
    show.add_argument("--kind", choices=("plan", "journal"), required=True)
    args = parser.parse_args()
    if hasattr(args, "batch_size") and not 1 <= args.batch_size <= 2000:
        parser.error("batch-size must be between 1 and 2000")
    try:
        if args.command == "export":
            result = export_items(args.source_dir, args.output)
        elif args.command == "plan":
            result = asyncio.run(make_plan(args.source_dir, args.output, args.dsn_env, items_path=args.items))
        elif args.command in {"apply", "rollback"}:
            only = {h.strip() for h in args.only.split(",") if h.strip()} if args.only else None
            result = asyncio.run(mutate(args.plan, args.journal, args.confirm_database, args.dsn_env,
                                        args.batch_size, args.command == "rollback", only))
        else:
            result = inspect(args.path, args.kind)
        print(encode({"status": "ok", "result": result}))
    except SafetyError as exc:
        print("STOP: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
    except Exception as exc:
        # Database exceptions can embed connection strings. Never echo them.
        print("STOP: operation failed (" + type(exc).__name__ + "). No credential values printed.", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
