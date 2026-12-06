#!/usr/bin/env python3
"""Build the word list used by ``dictapp.segmenter`` from the DSL dictionaries.

The result is ``src/dictapp/resources/segment_vocab.tsv.gz`` (``word<TAB>count``).
It is a static data file: building it reads only the local DSL files and never
touches the database or the server.

Why this is needed
------------------
The dictionary has millions of headwords, most of them phrases such as
"喝一杯" or "说汉语".  Cutting a sentence with plain longest-match would glue
these phrases into single "words".  Instead we estimate how often each
candidate word is really used:

1. Candidate words are dictionary headwords whose own pinyin is written as a
   single word (``diànyǐngyuàn``), all two-character headwords, and four
   character idioms.  Phrases written with spaces (``kàn diànyǐng``) are not
   candidates, which is how the dictionary itself marks "this is two words".
2. Usage counts come from the Chinese example sentences inside the DSL files
   (headwords themselves are not counted).
3. A few rounds of Viterbi re-estimation make the counts exclusive, so that a
   word is not credited for occurrences that belong to a longer word.

Run it again after the DSL sources change:

    python scripts/build_segment_vocab.py --data-dir data
"""

from __future__ import annotations

import argparse
import collections
import gzip
import math
import re
import sys
import time
from multiprocessing import Pool
from pathlib import Path

from pypinyin.phrases_dict import phrases_dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dictapp.segmenter import (  # noqa: E402
    MAX_WORD_LENGTH,
    cut_run,
    edge_penalty,
)

HEADWORD_FILES = ("dabkrs_1.dsl", "dabkrs_2.dsl", "dabkrs_3.dsl")
CORPUS_FILES = HEADWORD_FILES + ("dabruks.dsl",)
CJK_RUN = re.compile(r"[㐀-䶿一-鿿]+")
CJK_WORD = re.compile(r"^[㐀-䶿一-鿿]+$")
MIN_COUNT_LONG = 3


def read_headwords(data_dir: Path) -> dict[str, str]:
    """Headword -> its own pinyin line, for Chinese headwords only."""
    pinyin: dict[str, str] = {}
    for name in HEADWORD_FILES:
        with open(data_dir / name, encoding="utf-16") as handle:
            head, wait = None, False
            for line in handle:
                if not line.strip() or line[0] == "#":
                    continue
                if line[0] not in " \t":
                    text = line.strip()
                    head = text if CJK_WORD.match(text) else None
                    wait = head is not None
                    continue
                if wait:
                    wait = False
                    value = line.strip()
                    if "[" not in value:
                        pinyin.setdefault(head, value)
    return pinyin


def candidate(word: str, pinyin_line: str) -> bool:
    length = len(word)
    if length <= 2:
        return True
    groups = len(pinyin_line.split())
    if groups == 1 and length <= MAX_WORD_LENGTH:
        return True
    return length == 4 and (word in phrases_dict or groups <= 2)


def read_runs(data_dir: Path) -> collections.Counter:
    """Chinese runs from example text (not from headword lines)."""
    runs: collections.Counter = collections.Counter()
    for name in CORPUS_FILES:
        with open(data_dir / name, encoding="utf-16") as handle:
            for line in handle:
                if not line.strip() or line[0] == "#" or line[0] not in " \t":
                    continue
                runs.update(match.group() for match in CJK_RUN.finditer(line))
    return runs


def initial_counts(runs, vocab: set[str]) -> collections.Counter:
    counts: collections.Counter = collections.Counter()
    for run, weight in runs.items():
        size = len(run)
        for char in run:
            counts[char] += weight
        for length in range(2, MAX_WORD_LENGTH + 1):
            for index in range(size - length + 1):
                gram = run[index:index + length]
                if gram in vocab:
                    counts[gram] += weight
    return counts


def build_model(counts: dict[str, int]):
    total = sum(counts.values())
    table = {word: math.log(value / total) + edge_penalty(word)
             for word, value in counts.items() if value > 0}
    return table, math.log(0.1 / total)


_STATE: dict = {}


def _work(chunk):
    table, floor, vocab = _STATE["model"]
    counter: collections.Counter = collections.Counter()
    for run, weight in chunk:
        for word in cut_run(run, table, floor, vocab):
            counter[word] += weight
    return counter


def reestimate(runs, counts, vocab, workers: int):
    _STATE["model"] = (*build_model(counts), vocab)
    items = list(runs.items())
    size = len(items) // (workers * 8) + 1
    chunks = [items[i:i + size] for i in range(0, len(items), size)]
    with Pool(workers) as pool:
        parts = pool.map(_work, chunks)
    result: collections.Counter = collections.Counter()
    for part in parts:
        result.update(part)
    return result


def allowed(word: str, count: int) -> bool:
    if len(word) <= 2:
        return True
    return word in phrases_dict or count >= MIN_COUNT_LONG


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--out", type=Path,
                        default=ROOT / "src/dictapp/resources/segment_vocab.tsv.gz")
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    started = time.time()

    def log(message: str) -> None:
        print(f"[{time.time() - started:6.1f}s] {message}", flush=True)

    pinyin = read_headwords(args.data_dir)
    vocab = {word for word, line in pinyin.items() if candidate(word, line)}
    vocab.update(word for word in phrases_dict
                 if 2 <= len(word) <= 4 and word in pinyin)
    log(f"headwords with pinyin: {len(pinyin):,}; candidate words: {len(vocab):,}")

    runs = read_runs(args.data_dir)
    log(f"distinct Chinese runs in examples: {len(runs):,}")
    counts = initial_counts(runs, vocab)
    for round_number in range(1, args.iterations + 1):
        counts = reestimate(runs, counts, vocab, args.workers)
        log(f"re-estimation round {round_number}: {len(counts):,} words seen")

    rows = {word: count for word, count in counts.items()
            if allowed(word, count) and (len(word) == 1 or word in vocab)}
    # Two-character dictionary words never seen in examples stay available so
    # that rare but real words are not cut into single characters.
    for word in vocab:
        if len(word) == 2 and word not in rows:
            rows[word] = 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows.items(), key=lambda item: (-item[1], item[0]))
    with gzip.open(args.out, "wt", encoding="utf-8", compresslevel=9) as handle:
        for word, count in ordered:
            handle.write(f"{word}\t{count}\n")
    size_kb = args.out.stat().st_size / 1024
    log(f"wrote {len(ordered):,} words to {args.out} ({size_kb:,.0f} KiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
