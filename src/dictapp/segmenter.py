"""Cut Chinese text into words for the tappable word cards.

The cut is a unigram model over a word list with usage counts
(``resources/segment_vocab.tsv.gz``, built by ``scripts/build_segment_vocab.py``).
The best path is found with Viterbi.  Nothing here touches the database: the
word list is a static file loaded once per process.

``Segmenter.segment`` always returns tokens whose texts add up to exactly the
input string, so a client can rebuild the original text and map a tap onto a
token without caring about code-point versus UTF-16 offsets.
"""

from __future__ import annotations

import gzip
import math
import re
from collections.abc import Container, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pypinyin import Style, pinyin as _pinyin

VOCAB_PATH = Path(__file__).with_name("resources") / "segment_vocab.tsv.gz"

MAX_WORD_LENGTH = 5
MAX_TEXT_LENGTH = 1000

# Particles that usually belong to a neighbouring word.  A token that starts or
# ends with one is allowed, but it has to be clearly frequent to win.
EDGE_END = frozenset("的了吗吧呢着过")
EDGE_START = frozenset("的了吗吧呢着")
EDGE_PENALTY = -3.0

# Score offsets for words that have no usage count.
_UNSEEN_CHAR = -2.0
_UNSEEN_PAIR = -1.0
_FLOOR_SHARE = 0.1

_CJK_RUN = re.compile(r"[㐀-䶿一-鿿]+")


@dataclass(frozen=True)
class Token:
    text: str
    is_word: bool
    pinyin: tuple[str, ...] = ()


def edge_penalty(word: str) -> float:
    if len(word) >= 2 and (word[-1] in EDGE_END or word[0] in EDGE_START):
        return EDGE_PENALTY
    return 0.0


def cut_run(run: str, table: Mapping[str, float], floor: float,
            pairs: Container[str]) -> list[str]:
    """Best cut of one run of Chinese characters.

    ``table`` maps a word to its log probability, ``floor`` is the log
    probability of a word that was never seen and ``pairs`` holds two
    character dictionary words that have no count.
    """
    size = len(run)
    best = [-1e18] * (size + 1)
    back = [0] * (size + 1)
    best[0] = 0.0
    for start in range(size):
        base = best[start]
        for length in range(1, min(MAX_WORD_LENGTH, size - start) + 1):
            word = run[start:start + length]
            score = table.get(word)
            if score is None:
                if length == 1:
                    score = floor + _UNSEEN_CHAR
                elif length == 2 and word in pairs:
                    score = floor + _UNSEEN_PAIR
                else:
                    continue
            if base + score > best[start + length]:
                best[start + length] = base + score
                back[start + length] = start
    words: list[str] = []
    end = size
    while end > 0:
        start = back[end]
        words.append(run[start:end])
        end = start
    return words[::-1]


def _readings(run: str) -> list[str]:
    """One pinyin syllable per character, using the context of the run."""
    result = [item[0] for item in _pinyin(run, style=Style.TONE)]
    if len(result) == len(run):
        return result
    return [_pinyin(char, style=Style.TONE)[0][0] for char in run]


class Segmenter:
    def __init__(self, counts: Mapping[str, int]):
        total = sum(counts.values()) or 1
        self._table = {
            word: math.log(count / total) + edge_penalty(word)
            for word, count in counts.items() if count > 0
        }
        self._pairs = frozenset(
            word for word, count in counts.items()
            if count == 0 and len(word) == 2
        )
        self._floor = math.log(_FLOOR_SHARE / total)

    @classmethod
    def load(cls, path: Path = VOCAB_PATH) -> "Segmenter":
        counts: dict[str, int] = {}
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            for line in handle:
                word, _, count = line.rstrip("\n").partition("\t")
                if word:
                    counts[word] = int(count or 0)
        return cls(counts)

    def segment(self, text: str) -> list[Token]:
        tokens: list[Token] = []
        position = 0
        for match in _CJK_RUN.finditer(text):
            if match.start() > position:
                tokens.append(Token(text[position:match.start()], False))
            run = match.group()
            readings = _readings(run)
            offset = 0
            for word in cut_run(run, self._table, self._floor, self._pairs):
                size = len(word)
                tokens.append(Token(word, True,
                                    tuple(readings[offset:offset + size])))
                offset += size
            position = match.end()
        if position < len(text):
            tokens.append(Token(text[position:], False))
        return tokens


@lru_cache(maxsize=1)
def get_segmenter() -> Segmenter:
    return Segmenter.load()
