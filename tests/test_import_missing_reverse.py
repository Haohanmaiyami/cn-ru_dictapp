"""Offline regressions for scripts/import_missing_reverse.py. No DB/network.

The full-source and presentation checks run only when their optional inputs
(data/dabruks.dsl, FULL_SOURCE_CHECK=1, project dependencies) are available.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
import import_missing_reverse as tool
from dictionary_sources import SOURCE_FILENAMES

REDIRECT = "[m1][c][i]тж.[/i][/c] провериться, [c][i]сов. см.[/i][/c] [ref]проверять[/ref][/m]"
FULL = "[m1][c]проверить[/c][/m][m1]1) 检查 jiǎnchá, 审查 shěnchá[/m]"
BUY = "[m1][c][i]сов. см.[/i][/c] [ref]покупать[/ref][/m]"


def make_sources(directory: Path, reverse: str):
    texts = ["词\n cí\n [m1]слово[/m]\n", "", "", reverse]
    for name, text in zip(SOURCE_FILENAMES, texts):
        (directory / name).write_text('#NAME "test version"\n' + text, encoding="utf-16")


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Path(self.temp.name)
        make_sources(self.data, f"проверить\n {REDIRECT}\nпроверять\n {FULL}\n"
                                f"купить\n {BUY}\nкупить\n {BUY}\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_only_articles_without_chinese_are_selected_and_deduplicated(self):
        items, counts = tool.build_candidates(self.data)
        self.assertEqual([i["head"] for i in items], ["проверить", "купить"])
        self.assertEqual(counts["without_chinese"], 3)
        self.assertEqual(counts["duplicate_in_source"], 1)

    def test_article_keeps_explicit_russian_source_and_reference(self):
        items, _ = tool.build_candidates(self.data)
        article = json.loads(items[0]["article"])
        self.assertEqual(article["source"], {"dictionary": "bruks", "language": "ru", "headword": "проверить"})
        self.assertEqual(article["senses"][0]["references"], [{"target": "проверять", "label": "проверять"}])
        self.assertEqual(items[0]["raw"], REDIRECT)

    def test_unsupported_article_is_counted_not_inserted(self):
        with patch.object(tool, "parse_reverse_article", return_value=None):
            items, counts = tool.build_candidates(self.data)
        self.assertEqual(items, [])
        self.assertEqual(counts["unsupported_format"], 3)

    def test_chinese_inside_braces_still_counts_as_no_chinese_like_old_importer(self):
        self.assertTrue(tool._CJK_RE.search(tool.clean_dsl_text("汉字")))
        self.assertFalse(tool._CJK_RE.search(tool.clean_dsl_text("{汉字} слово")))


class ReferenceLabelTests(unittest.TestCase):
    """The app links the first occurrence of a label; it must be the intended word."""

    def naive_first_match(self, text, reference):
        label = reference.get("label") or reference["target"]
        start = text.find(label)
        return start, start + len(label)

    def test_label_is_extended_when_target_hides_inside_an_earlier_word(self):
        text = "тж. сделаться, сов. см. делать"
        article = {"version": 2, "blocks": [{"text": text, "references": [
            {"target": "делать", "label": "делать"}]}]}
        self.assertEqual(tool.disambiguate_references(article), 1)
        reference = article["blocks"][0]["references"][0]
        start, end = self.naive_first_match(text, reference)
        self.assertEqual(text[start:end], reference["label"])
        self.assertTrue(text[start:end].endswith("делать"))
        self.assertTrue(tool._bounded(text, end - len("делать"), end))
        self.assertEqual(reference["target"], "делать")

    def test_correct_references_are_left_untouched(self):
        text = "сов. см. проверять"
        article = {"version": 2, "blocks": [{"text": text, "references": [
            {"target": "проверять", "label": "проверять"}]}]}
        self.assertEqual(tool.disambiguate_references(article), 0)
        self.assertEqual(article["blocks"][0]["references"][0]["label"], "проверять")

    def test_second_reference_is_searched_after_the_first(self):
        text = "см. говорить, можно сказать, см. говорить"
        article = {"version": 2, "blocks": [{"text": text, "references": [
            {"target": "говорить", "label": "говорить"},
            {"target": "говорить", "label": "говорить"}]}]}
        tool.disambiguate_references(article)
        position = 0
        for reference in article["blocks"][0]["references"]:
            label = reference["label"]
            start = text.find(label, position)
            self.assertGreaterEqual(start, 0)
            position = start + len(label)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        make_sources(self.data, f"проверить\n {REDIRECT}\nкупить\n {BUY}\n")

    def tearDown(self):
        self.temp.cleanup()

    def test_exported_file_gives_the_same_items_as_the_dictionary(self):
        direct, _ = tool.build_candidates(self.data)
        out = self.root / "items.sqlite"
        tool.export_items(self.data, out)
        loaded, counts, sources = tool.load_items(None, out)
        self.assertEqual(sorted(i["key"] for i in loaded), sorted(i["key"] for i in direct))
        self.assertEqual(counts["exported"], 2)
        self.assertEqual(len(sources), 4)

    def test_exactly_one_input_is_required(self):
        with self.assertRaises(tool.SafetyError):
            tool.load_items(None, None)
        with self.assertRaises(tool.SafetyError):
            tool.load_items(self.data, self.root / "x")

    def test_tampered_export_is_rejected(self):
        import sqlite3
        out = self.root / "items.sqlite"
        tool.export_items(self.data, out)
        connection = sqlite3.connect(out)
        connection.execute("UPDATE items SET raw = raw || ' [m1]x[/m]' WHERE head = 'купить'")
        connection.commit()
        connection.close()
        with self.assertRaises(tool.SafetyError):
            tool.load_items(None, out)

    def test_existing_output_is_never_overwritten(self):
        out = self.root / "items.sqlite"
        tool.export_items(self.data, out)
        with self.assertRaises(FileExistsError):
            tool.export_items(self.data, out)


class FakeDB:
    """In-memory stand-in for the asyncpg calls the tool makes (logic, not SQL)."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.next_id = max([r["id"] for r in self.rows], default=0) + 1

    @contextlib.asynccontextmanager
    async def transaction(self, **_):
        snapshot = [dict(r) for r in self.rows]
        try:
            yield
        except BaseException:
            self.rows = snapshot
            raise

    async def close(self):
        pass

    async def execute(self, sql, *args):
        pass

    async def fetchval(self, sql, *args):
        if sql.startswith("INSERT"):
            head, examples, raw, article = args
            row = {"id": self.next_id, "hanzi": "", "pinyin": None, "ru": head, "pos": None,
                   "examples": examples, "raw_dsl": raw, "article": article}
            self.next_id += 1
            self.rows.append(row)
            return row["id"]
        if "max(id)" in sql:
            return max([r["id"] for r in self.rows], default=0)
        return 123

    async def fetch(self, sql, *args):
        if sql.startswith("SELECT ru, raw_dsl"):
            heads = {h.lower()[:80] for h in args[0]}
            return [{"ru": r["ru"], "raw_dsl": r["raw_dsl"]} for r in self.rows if r["ru"].lower()[:80] in heads]
        if "FOR UPDATE" in sql:
            heads, baseline = {h.lower()[:80] for h in args[0]}, args[1]
            return [dict(r) for r in self.rows if r["ru"].lower()[:80] in heads and r["id"] > baseline and r["hanzi"] == ""]
        if sql.startswith("DELETE"):
            doomed = set(args[0])
            gone = [{"id": r["id"]} for r in self.rows if r["id"] in doomed]
            self.rows = [r for r in self.rows if r["id"] not in doomed]
            return gone
        if sql.startswith("SELECT") and "id = ANY" in sql:
            return [dict(r) for r in self.rows if r["id"] in set(args[0])]
        raise AssertionError("unexpected SQL: " + sql)


class FlowTests(unittest.TestCase):
    """Plan/apply/rollback flow with an in-memory database."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        data = self.root / "data"
        data.mkdir()
        make_sources(data, f"проверить\n {REDIRECT}\nкупить\n {BUY}\n")
        self.items = self.root / "items.sqlite"
        tool.export_items(data, self.items)
        legacy = {"id": 7, "hanzi": "检查", "pinyin": "jiǎnchá", "ru": "проверять", "pos": None,
                  "examples": "x", "raw_dsl": FULL, "article": "{}"}
        self.db = FakeDB([legacy])
        self.fingerprint = {"database": "testdb", "endpoint_sha256": "e"}

        async def connect(_dsn_env):
            return self.db, "endpoint"

        async def noop(_db):
            return None

        async def fingerprint(_db, _endpoint):
            return dict(self.fingerprint)

        async def sequence_state(_db):
            return True, max(r["id"] for r in self.db.rows), "ok"

        self.patches = [patch.object(tool, "connect", connect), patch.object(tool, "require_schema", noop),
                        patch.object(tool, "fingerprint", fingerprint),
                        patch.object(tool, "sequence_state", sequence_state)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def plan(self):
        out = self.root / "plan.sqlite"
        counts = asyncio.run(tool.make_plan(None, out, items_path=self.items))
        return out, counts

    def run_mutation(self, plan, journal, **kwargs):
        return asyncio.run(tool.mutate(plan, journal, "testdb", **kwargs))

    def test_plan_apply_reapply_and_rollback(self):
        plan, counts = self.plan()
        self.assertEqual((counts["new"], counts.get("already_present", 0)), (2, 0))
        journal = self.root / "journal.sqlite"
        self.assertEqual(self.run_mutation(plan, journal, only={"проверить"})["inserted"], 1)
        self.assertEqual(self.run_mutation(plan, journal)["inserted"], 1)       # the rest; resumable
        again = self.run_mutation(plan, journal)
        self.assertEqual((again.get("inserted", 0), again["already_present"]), (0, 2))
        self.assertEqual(sorted(r["ru"] for r in self.db.rows), ["купить", "проверить", "проверять"])
        self.assertEqual(self.db.rows[0]["id"], 7)                                # legacy row untouched
        self.assertEqual(self.run_mutation(plan, journal, rollback=True)["deleted"], 2)
        self.assertEqual([r["id"] for r in self.db.rows], [7])

    def test_edited_row_survives_rollback_and_legacy_rows_are_never_deleted(self):
        plan, _ = self.plan()
        journal = self.root / "journal.sqlite"
        self.run_mutation(plan, journal)
        next(r for r in self.db.rows if r["ru"] == "купить")["pinyin"] = "edited"
        result = self.run_mutation(plan, journal, rollback=True)
        self.assertEqual((result["deleted"], result["edited_not_deleted"]), (1, 1))
        self.assertEqual(sorted(r["ru"] for r in self.db.rows), ["купить", "проверять"])

    def test_wrong_database_confirmation_is_refused(self):
        plan, _ = self.plan()
        with self.assertRaises(tool.SafetyError):
            asyncio.run(tool.mutate(plan, self.root / "j.sqlite", "other-db"))
        self.assertEqual(len(self.db.rows), 1)

    def test_changed_database_identity_is_refused(self):
        plan, _ = self.plan()
        self.fingerprint = {"database": "testdb", "endpoint_sha256": "different"}
        with self.assertRaises(tool.SafetyError):
            self.run_mutation(plan, self.root / "j.sqlite")
        self.assertEqual(len(self.db.rows), 1)

    def test_failed_verification_rolls_back_the_whole_batch(self):
        plan, _ = self.plan()
        with patch.object(tool, "row_is_unchanged", return_value=False):
            with self.assertRaises(tool.SafetyError):
                self.run_mutation(plan, self.root / "j.sqlite")
        self.assertEqual(len(self.db.rows), 1)

    def test_rows_already_in_database_are_not_planned_twice(self):
        self.db.rows.append({"id": 8, "hanzi": "", "pinyin": None, "ru": "проверить", "pos": None,
                             "examples": "", "raw_dsl": REDIRECT, "article": "{}"})
        _, counts = self.plan()
        self.assertEqual((counts["new"], counts["already_present"]), (1, 1))


class RowTests(unittest.TestCase):
    def item(self):
        return {"head": "проверить", "raw": REDIRECT, "examples": tool.legacy_html(REDIRECT),
                "article": json.dumps({"version": 1, "senses": []})}

    def row(self, **changes):
        item = self.item()
        row = {"hanzi": "", "pinyin": None, "pos": None, "ru": item["head"], "raw_dsl": item["raw"],
               "examples": item["examples"], "article": '{ "senses": [], "version": 1 }'}
        row.update(changes)
        return row

    def test_exact_row_is_unchanged_regardless_of_json_spacing(self):
        self.assertTrue(tool.row_is_unchanged(self.row(), self.item()))

    def test_any_edit_protects_row_from_rollback(self):
        for change in ({"pinyin": "x"}, {"pos": "v"}, {"hanzi": "检查"}, {"examples": "edited"},
                       {"raw_dsl": "other"}, {"article": '{"version": 2}'}):
            with self.subTest(change=change):
                self.assertFalse(tool.row_is_unchanged(self.row(**change), self.item()))

    def test_legacy_html_matches_first_importer_when_importable(self):
        try:
            import_dsl = importlib.import_module("import_dsl")
        except Exception as exc:  # project dependencies are not installed here
            self.skipTest(f"import_dsl unavailable: {type(exc).__name__}")
        for body in (REDIRECT, BUY, FULL, "[m1]a  b[/m]\n\n\n[m2]c[/m]"):
            self.assertEqual(tool.legacy_html(body), import_dsl.dsl_to_html(body))


class RealSourceTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("FULL_SOURCE_CHECK") == "1" and (ROOT / "data" / "dabruks.dsl").is_file(),
                         "set FULL_SOURCE_CHECK=1 with local data/ to run")
    def test_known_cross_references_are_selected_from_real_dictionary(self):
        items, counts = tool.build_candidates(ROOT / "data")
        heads = {i["head"] for i in items}
        for word in ("проверить", "купить", "написать", "прочитать", "сделать", "сказать", "увидеть", "узнать"):
            self.assertIn(word, heads)
        self.assertEqual(len({i["key"] for i in items}), len(items))
        self.assertGreater(len(items), 8000)
        self.assertLess(counts["unsupported_format"], 100)


class PresentationTests(unittest.TestCase):
    def test_api_and_ranking_treat_imported_row_as_russian_headword(self):
        try:
            from dictapp.models import Entry
            from dictapp.presentation import present_entry
            from dictapp.repo import russian_search_rank
        except Exception as exc:
            self.skipTest(f"project dependencies unavailable: {type(exc).__name__}")
        item = {"head": "проверить", "raw": REDIRECT, "examples": tool.legacy_html(REDIRECT)}
        from dictapp.reverse_article import parse_reverse_article
        entry = Entry(id=1, hanzi="", pinyin=None, ru="проверить", pos=None, examples=item["examples"],
                      raw_dsl=REDIRECT, article=parse_reverse_article("проверить", REDIRECT))
        shown = present_entry(entry)
        self.assertEqual((shown.headword, shown.headword_language), ("проверить", "ru"))
        self.assertEqual(shown.article.senses[0].references[0].target, "проверять")
        self.assertEqual(russian_search_rank(entry, "проверить")[1], 0)  # exact source headword first


if __name__ == "__main__":
    unittest.main()
