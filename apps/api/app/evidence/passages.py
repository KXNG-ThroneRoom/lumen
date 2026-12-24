from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

from ..claims.grounding import FUNCTION_WORDS
from ..claims.matching import sentence_spans
from .language import Reading, read
from .types import RejectionReason

MAX_QUOTE_WORDS = 60
MAX_QUOTE_CHARS = 360
MIN_QUOTE_WORDS = 2
MIN_QUOTE_CHARS = 12
MAX_PASSAGE_CHARS = 2000
PASSAGES_PER_CLAIM = 3
PASSAGES_WHEN_FEW_ARE_CLOSE = 16
MIN_PASSAGE_SCORE = 2
NAME_WEIGHT = 2

_UNSPACED = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
_QUOTE_WORD = re.compile(rf"[{_UNSPACED}]|[^\W_{_UNSPACED}]+(?:['’ʼ][^\W_{_UNSPACED}]+)*")


@dataclass(frozen=True)
class Passage:
    text: str
    start: int
    end: int

    @cached_property
    def reading(self) -> Reading:
        return read(self.text)


def _is_filler(word: str) -> bool:
    lower = word.casefold().replace("’", "'").replace("ʼ", "'")
    return lower.endswith("n't") or lower.split("'")[0] in FUNCTION_WORDS


def quote_size_problem(text: str, max_words: int = MAX_QUOTE_WORDS) -> RejectionReason | None:
    if len(text.split()) > max_words or len(text) > MAX_QUOTE_CHARS:
        return "quote_too_long"
    words = _QUOTE_WORD.findall(text)
    enough = len(words) >= MIN_QUOTE_WORDS or len("".join(text.split())) >= MIN_QUOTE_CHARS
    return None if enough and not all(map(_is_filler, words)) else "quote_too_short"


def split_passages(text: str) -> list[Passage]:
    return [Passage(text[start:end], start, end) for start, end in sentence_spans(text) if end - start <= MAX_PASSAGE_CHARS]


def _score(claim: Reading, passage: Reading) -> int:
    shared = claim.keys & passage.keys
    if not shared:
        return 0
    named = shared & claim.name_keys
    axes = {item.axis for item in claim.axes} & {item.axis for item in passage.axes}
    figures = {(item.unit, item.base[0]) for item in claim.quantities} & {(item.unit, item.base[0]) for item in passage.quantities}
    measures = {item.unit for item in claim.quantities if item.measure} & {item.unit for item in passage.quantities if item.measure}
    return NAME_WEIGHT * len(named) + len(shared - named) + len(axes) + len(figures) + len(measures)


def relevant_passages(claim: Reading, passages: list[Passage], least: int = MIN_PASSAGE_SCORE) -> list[Passage]:
    scored = [(score, item) for item in passages if (score := _score(claim, item.reading)) >= least]
    scored.sort(key=lambda entry: (-entry[0], entry[1].start))
    return [item for _, item in scored]


def closest_passages(claim: Reading, passages: list[Passage], limit: int = PASSAGES_PER_CLAIM) -> list[Passage]:
    return relevant_passages(claim, passages)[:limit]


def passages_to_offer(claim: Reading, passages: list[Passage]) -> list[Passage]:
    close = closest_passages(claim, passages)
    if len(close) == PASSAGES_PER_CLAIM:
        return close
    return relevant_passages(claim, passages, least=1)[:PASSAGES_WHEN_FEW_ARE_CLOSE]
