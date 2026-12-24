from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from functools import cached_property
from hashlib import blake2b, sha256

from .types import MAX_EXCERPT_CHARS, MatchKind

SHINGLE_WORDS = 5
EXACT_JACCARD = 0.92
NEAR_DUP_JACCARD = 0.45
CONTAINMENT_THRESHOLD = 0.65
MIN_OVERLAP_WORDS = 18
NARRATION_THRESHOLD = 0.40
MIN_SHARED_NARRATION = 30
MINHASH_PERMUTATIONS = 128

_MERSENNE = (1 << 61) - 1
_INVISIBLE = "\u00ad\u200b\u200c\u200d\u2060\ufeff"
_WORD = re.compile(rf"\w+(?:['’ʼ{_INVISIBLE}]+\w+)*")
_QUOTED = re.compile(
    r"„[^“”\n]*(?:[“”]|$)|[“«\"][^“”«»\"\n]*(?:[”»\"]|$)|(?<!\w)[‘'](?:[^‘’'\n]|(?<=\w)[’'](?=\w))*[’'](?!\w)",
    re.M,
)
_JOINERS = re.compile(rf"['’ʼ{_INVISIBLE}]")


def _seeded(index: int, part: str) -> int:
    digest = sha256(f"lumen.minhash.v1:{part}:{index}".encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") % (_MERSENNE - 1) + 1


_GROUPED_NUMBER = re.compile(r"(?<![\d,])\d{1,3}(?:,\d{2,3})*,\d{3}(?![\d,])")
_INITIALS = re.compile(r"\b(?:[A-Z]\.){2,}")
_POSSESSIVE = re.compile(r"(?<=\w)['’ʼ]s\b", re.I)
_PERMUTATIONS = tuple((_seeded(i, "a"), _seeded(i, "b")) for i in range(MINHASH_PERMUTATIONS))


@dataclass(frozen=True)
class Word:
    value: str
    start: int
    end: int


@dataclass(frozen=True)
class Overlap:
    shingle_jaccard: float
    containment_ratio: float
    shared_excerpt: str
    match_kind: MatchKind


def join_digit_groups(text: str) -> str:
    return _GROUPED_NUMBER.sub(lambda match: match.group().replace(",", ""), text)


def plain_names(text: str) -> str:
    joined = _INITIALS.sub(lambda match: match.group().replace(".", "") + " ", text)
    return _POSSESSIVE.sub("", joined)


def split_words(text: str) -> list[Word]:
    return [
        Word(_JOINERS.sub("", unicodedata.normalize("NFKC", match.group())).casefold(), match.start(), match.end())
        for match in _WORD.finditer(text)
    ]


def shingle_list(values: list[str]) -> list[str]:
    if not values:
        return []
    count = max(1, len(values) - SHINGLE_WORDS + 1)
    return [" ".join(values[i : i + SHINGLE_WORDS]) for i in range(count)]


def jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    union = len(left | right)
    return len(left & right) / union if union else 0.0


def containment(left: frozenset[str], right: frozenset[str]) -> float:
    smaller = min(len(left), len(right))
    return len(left & right) / smaller if smaller else 0.0


def minhash_signature(shingles: frozenset[str]) -> tuple[int, ...]:
    hashes = [int.from_bytes(blake2b(item.encode("utf-8"), digest_size=8).digest(), "big") for item in shingles]
    if not hashes:
        return ()
    return tuple(min((a * value + b) % _MERSENNE for value in hashes) for a, b in _PERMUTATIONS)


def estimate_jaccard(left: tuple[int, ...], right: tuple[int, ...]) -> float:
    if not left or not right:
        return 0.0
    return sum(a == b for a, b in zip(left, right, strict=True)) / len(left)


class _RunIndex:
    def __init__(self, values: list[str]) -> None:
        self.next: list[dict[str, int]] = [{}]
        self.link = [-1]
        self.length = [0]
        last = 0
        for value in values:
            current = self._state({}, -1, self.length[last] + 1)
            state = last
            while state != -1 and value not in self.next[state]:
                self.next[state][value] = current
                state = self.link[state]
            if state == -1:
                self.link[current] = 0
            else:
                target = self.next[state][value]
                if self.length[state] + 1 == self.length[target]:
                    self.link[current] = target
                else:
                    clone = self._state(dict(self.next[target]), self.link[target], self.length[state] + 1)
                    while state != -1 and self.next[state].get(value) == target:
                        self.next[state][value] = clone
                        state = self.link[state]
                    self.link[target] = clone
                    self.link[current] = clone
            last = current

    def _state(self, edges: dict[str, int], link: int, length: int) -> int:
        self.next.append(edges)
        self.link.append(link)
        self.length.append(length)
        return len(self.next) - 1

    def longest_in(self, values: list[str]) -> tuple[int, int]:
        state = length = best = best_end = 0
        for position, value in enumerate(values):
            while state and value not in self.next[state]:
                state = self.link[state]
                length = self.length[state]
            if value in self.next[state]:
                state = self.next[state][value]
                length += 1
            if length > best:
                best, best_end = length, position + 1
        return best_end - best, best


class Fingerprint:
    def __init__(self, text: str) -> None:
        self.text = text
        self.words = split_words(text)
        self.values = [word.value for word in self.words]
        self.ordered = shingle_list(self.values)
        self.shingles = frozenset(self.ordered)

    @cached_property
    def narration(self) -> list[tuple[int, int]]:
        starts = [word.start for word in self.words]
        ranges = []
        first = 0
        for match in _QUOTED.finditer(self.text):
            ranges.append((first, bisect_left(starts, match.start())))
            first = bisect_left(starts, match.end())
        return [*ranges, (first, len(starts))]

    def narration_runs(self, size: int) -> list[tuple[int, str]]:
        return [
            (at, " ".join(self.values[at : at + size]))
            for first, last in self.narration
            for at in range(first, last - size + 1)
        ]

    @cached_property
    def runs(self) -> _RunIndex:
        return _RunIndex(self.values)


def _covered_words(shorter: Fingerprint, shared: frozenset[str]) -> int:
    covered = reach = 0
    for position, shingle in enumerate(shorter.ordered):
        if shingle in shared:
            end = min(position + SHINGLE_WORDS, len(shorter.words))
            covered += end - max(position, reach)
            reach = end
    return covered


def longest_shared_run(source: Fingerprint, target: Fingerprint) -> tuple[int, int]:
    return target.runs.longest_in(source.values)


def _shared_narration(source: Fingerprint, target: Fingerprint) -> tuple[int, int] | None:
    left, right = (frozenset(run for _, run in item.narration_runs(SHINGLE_WORDS)) for item in (source, target))
    if len(left & right) < MIN_SHARED_NARRATION or containment(left, right) < NARRATION_THRESHOLD:
        return None
    theirs = {run for _, run in target.narration_runs(MIN_OVERLAP_WORDS)}
    best = (0, 0)
    start = previous = -2
    for at, run in source.narration_runs(MIN_OVERLAP_WORDS):
        if run not in theirs:
            continue
        if at != previous + 1:
            start = at
        previous = at
        best = max(best, (at - start + MIN_OVERLAP_WORDS, -start))
    return (-best[1], best[0]) if best[0] else None


def _excerpt(source: Fingerprint, start: int, length: int, shortest: int) -> str:
    allowed = max(1, min(length, shortest // 2))
    first = source.words[start].start
    end = source.words[start].end
    for word in source.words[start : start + allowed]:
        if word.end - first > MAX_EXCERPT_CHARS:
            break
        end = word.end
    return source.text[first:end][:MAX_EXCERPT_CHARS]


def compare(source: Fingerprint, target: Fingerprint) -> Overlap | None:
    shared = source.shingles & target.shingles
    if not shared:
        return None
    similarity = jaccard(source.shingles, target.shingles)
    contained = containment(source.shingles, target.shingles)
    shorter = min(source, target, key=lambda item: len(item.words))
    enough = _covered_words(shorter, shared) >= MIN_OVERLAP_WORDS
    start, length = longest_shared_run(source, target)

    kind: MatchKind
    if source.values == target.values or (enough and similarity >= EXACT_JACCARD):
        kind = "exact_copy"
    elif enough and similarity >= NEAR_DUP_JACCARD:
        kind = "near_duplicate"
    elif enough and contained >= CONTAINMENT_THRESHOLD:
        kind = "trimmed_reprint"
    elif length >= MIN_OVERLAP_WORDS and (narration := _shared_narration(source, target)):
        kind = "shared_narration"
        start, length = narration
    elif length >= MIN_OVERLAP_WORDS:
        kind = "shared_passage"
    else:
        return None
    return Overlap(
        shingle_jaccard=round(similarity, 4),
        containment_ratio=round(contained, 4),
        shared_excerpt=_excerpt(source, start, length, len(shorter.words)),
        match_kind=kind,
    )
