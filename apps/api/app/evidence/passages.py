from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from ..claims.matching import sentence_spans
from .language import Reading, read

MAX_QUOTE_WORDS = 50
MAX_PASSAGE_CHARS = 2000
PASSAGES_PER_CLAIM = 3
MIN_PASSAGE_SCORE = 2
NAME_WEIGHT = 2


@dataclass(frozen=True)
class Passage:
    text: str
    start: int
    end: int

    @cached_property
    def reading(self) -> Reading:
        return read(self.text)


def split_passages(text: str) -> list[Passage]:
    return [Passage(text[start:end], start, end) for start, end in sentence_spans(text) if end - start <= MAX_PASSAGE_CHARS]


def _score(claim: Reading, passage: Reading) -> int:
    shared = claim.keys & passage.keys
    if not shared:
        return 0
    named = shared & claim.name_keys
    axes = {item.axis for item in claim.axes} & {item.axis for item in passage.axes}
    figures = {(item.unit, item.low) for item in claim.quantities} & {(item.unit, item.low) for item in passage.quantities}
    return NAME_WEIGHT * len(named) + len(shared - named) + len(axes) + len(figures)


def closest_passages(claim: Reading, passages: list[Passage], limit: int = PASSAGES_PER_CLAIM) -> list[Passage]:
    scored = [(score, item) for item in passages if (score := _score(claim, item.reading)) >= MIN_PASSAGE_SCORE]
    scored.sort(key=lambda entry: (-entry[0], entry[1].start))
    return [item for _, item in scored[:limit]]
