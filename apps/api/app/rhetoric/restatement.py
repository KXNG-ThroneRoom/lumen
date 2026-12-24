from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS, SourceVocabulary, unsupported_names
from ..evidence.language import Quantity, Reading, read, stem

_NEGATION = re.compile(
    r"\b(?:not|no|never|none|nobody|nothing|neither|nor|without|cannot|hardly|barely|scarcely|denie[sd]|deny|denying|"
    r"(?:fail(?:s|ed|ing)?|refus(?:e|es|ed|ing)|declin(?:e|es|ed|ing)|unable)\s+to)\b|n['’ʼ]t\b",
    re.I,
)
_LARGE_NUMBERS = re.compile(
    r"\b(?:dozens?|hundreds?|thousands?|millions?|billions?|trillions?|half|halves|halved|doubled?|doubles|tripled?|triples|"
    r"twice|thirds?|quarters?|majority|most)\b",
    re.I,
)
_DIGITS = re.compile(r"\d+")
_CONDITION = re.compile(
    r"\b(?:if|unless|pending|provided\s+that|subject\s+to|contingent|conditional|depend(?:s|ed|ent|ing)?\s+(?:on|upon)|"
    r"propos(?:e|es|ed|ing|als?)|planned|planning|plans?\s+to)\b",
    re.I,
)
_POSSIBILITY = re.compile(
    r"\b(?:would|could|might|(?-i:may)|should|possibl[ey]|perhaps|maybe|likely|unlikely|potential(?:ly)?|expected|whether)\b",
    re.I,
)
_ALLEGATION = re.compile(
    r"\b(?:alleg(?:e|es|ed|edly|ing|ations?)|reportedly|suspected|purported(?:ly)?|supposed(?:ly)?|apparent(?:ly)?|accused|"
    r"unconfirmed|unproven|rumou?red)\b",
    re.I,
)
_FUTURE = re.compile(r"\b(?:will|shall|won['’ʼ]t|going\s+to)\b|['’ʼ]ll\b", re.I)
_OPPOSITES: dict[str, tuple[tuple[str, int], ...]] = {
    word: ((axis, sign),)
    for axis, sides in {
        "direction": (
            "skyrocket skyrocketed skyrockets skyrocketing balloon ballooned balloons ballooning spike spiked spikes boost boosted boosts",
            "plummet plummeted plummets plummeting tumble tumbled tumbles nosedive nosedived gut gutted guts gutting axe axed axes",
        ),
        "amount": ("more", "less fewer"),
        "vertical": ("up", "down"),
        "timing": ("before earlier", "after later"),
        "height": ("above high highest", "below low lowest"),
        "quality": (
            "better best improve improved improves improving strengthen strengthened strengthens",
            "worse worst worsen worsened worsens worsening weaken weakened weakens",
        ),
        "trade": ("buy buys buying bought", "sell sells selling sold"),
        "staffing": ("hire hired hires hiring", "fire fired fires firing"),
        "presence": ("join joined joins arrive arrived arrives", "leave leaves left depart departed departs"),
        "scope": ("include included includes including", "exclude excluded excludes excluding"),
        "accuracy": ("true", "false untrue"),
        "agreement": ("agree agreed agrees", "disagree disagreed disagrees"),
    }.items()
    for sign, words in zip((1, -1), sides, strict=True)
    for word in words.split()
}
_SCOPE_WORDS = frozenset(
    "again against all almost because both could despite each either every everyone everything few fewer first last least "
    "less many may might more most must nearly never nobody none one once only same second several some still third until "
    "without".split()
)
_LIGHT_VERBS = frozenset("make makes made making bring brings brought".split())
_NUMBER_WORDS = frozenset(
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety "
    "hundred thousand million billion trillion percent per cent percentage point points dollar dollars pound pounds euro euros".split()
)
NEUTRAL_VOCABULARY = frozenset(
    "action affect change comment decision describe event group happen involve issue make matter measure member occur people "
    "person place plan policy proposal say situation speak state statement take tell".split()
)
_NEUTRAL_STEMS = frozenset(stem(word) for word in NEUTRAL_VOCABULARY)
_SUBSTITUTES = {
    stem(plain): frozenset(stem(word) for word in strong.split())
    for plain, strong in {
        "criticize": "slam blast denounce condemn attack lambast rip savage",
        "criticise": "slam blast denounce condemn attack lambast rip savage",
        "harm": "destroy ruin devastate wreck crush annihilate",
        "damage": "destroy ruin devastate wreck crush annihilate",
    }.items()
}


@lru_cache(maxsize=4096)
def _sides(word: str) -> tuple[tuple[str, int], ...]:
    if word in _OPPOSITES:
        return _OPPOSITES[word]
    if word in FUNCTION_WORDS:
        return ()
    reading = read(word)
    if reading.refusals and not _NEGATION.fullmatch(word):
        return (("approval", -1),)
    return tuple((item.axis, item.sign) for item in reading.axes)


def _collapsed(items: Iterable[object]) -> list[object]:
    kept: list[object] = []
    for item in items:
        if not kept or kept[-1] != item:
            kept.append(item)
    return kept


def _is_subsequence(items: list[object], source: list[object]) -> bool:
    remaining = iter(source)
    return all(item in remaining for item in items)


def _figures(reading: Reading) -> list[tuple[str, str]]:
    found = [(reading.pieces[item.index].start, item.figure) for item in reading.quantities]
    found.extend((reading.pieces[item.index].start, (item.unit, item.value)) for item in reading.dates)
    found.extend((match.start(), ("word", match.group().casefold())) for match in _LARGE_NUMBERS.finditer(reading.text))
    return [figure for _, figure in sorted(found)]


def _role(item: Quantity) -> str | None:
    return None if item.role == "by" else item.role


def _figure_problem(original: Reading, rewrite: Reading) -> str | None:
    before, after = _figures(original), _figures(rewrite)
    digits, kept = _DIGITS.findall(original.text), _DIGITS.findall(rewrite.text)
    if set(kept) - set(digits) or set(before) != set(after):
        return "number_changed"
    if _collapsed(before) != _collapsed(after) or not _is_subsequence(_collapsed(kept), digits):
        return "number_order_changed"
    for left, right in zip(original.quantities, rewrite.quantities, strict=False):
        moved = left.nouns and right.nouns and not left.nouns & right.nouns
        if moved or _role(left) != _role(right) or left.rate != right.rate:
            return "number_changed"
    return None


def _name_order(reading: Reading, names: frozenset[str]) -> list[object]:
    keys = {term.index: term.key for term in reading.terms if term.named}
    found: list[object] = []
    for index, piece in enumerate(reading.pieces):
        if piece.kind != "word":
            continue
        label = f"label:{piece.lower}"
        key = keys.get(index) or (label if label in names and piece.lower != "a" else stem(piece.raw))
        if key in names:
            found.append(key)
    return _collapsed(found)


def _source_names(source: SourceVocabulary) -> frozenset[str]:
    ordinary = source.exact | FUNCTION_WORDS | GENERIC_OPENERS
    return frozenset(
        stem(word)
        for word in source.exact
        if word[0].isupper() and word.casefold() not in ordinary
    )


def _swaps_a_name(original: Reading, source: SourceVocabulary, rewrite: Reading) -> bool:
    before = {stem(piece.raw) for piece in original.pieces}
    after = {stem(piece.raw) for piece in rewrite.pieces}
    kept = {key.removeprefix("label:") for key in original.name_keys}
    added = {key.removeprefix("label:") for key in _source_names(source) | rewrite.name_keys} & after - before
    return bool(added) and not kept <= after


def _directions(reading: Reading) -> dict[str, list[object]]:
    counted = {item.index for item in reading.quantities}
    found: dict[str, list[object]] = {}
    for index, piece in enumerate(reading.pieces):
        after = reading.pieces[index + 1].lower if index + 2 in counted else ""
        if piece.kind != "word" or after == "than" or (piece.lower, after) == ("up", "to"):
            continue
        for axis, sign in _sides(piece.lower):
            found.setdefault(axis, []).append(sign)
    return {axis: _collapsed(signs) for axis, signs in found.items()}


def _identity(word: str) -> object:
    return _sides(word) or stem(word)


def _targets(reading: Reading, *patterns: re.Pattern[str]) -> list[object]:
    found: list[object] = []
    for end in sorted(match.end() for pattern in patterns for match in pattern.finditer(reading.text)):
        following = (
            piece.lower
            for piece in reading.pieces
            if piece.start >= end
            and piece.kind == "word"
            and piece.lower not in FUNCTION_WORDS
            and piece.lower not in _LIGHT_VERBS
            and not piece.lower.endswith("ly")
        )
        word = next(following, None)
        found.append(_identity(word) if word else None)
    return found


def _drops_framing(original: Reading, rewrite: Reading) -> bool:
    def count(reading: Reading, *patterns: re.Pattern[str]) -> int:
        return sum(len(pattern.findall(reading.text)) for pattern in patterns)

    for patterns in ((_CONDITION,), (_POSSIBILITY,), (_ALLEGATION,), (_POSSIBILITY, _FUTURE)):
        if count(rewrite, *patterns) < count(original, *patterns):
            return True
    stated = {_identity(piece.lower) for piece in rewrite.pieces if piece.kind == "word"}
    for patterns in ((_ALLEGATION,), (_POSSIBILITY, _FUTURE)):
        still_open = _targets(rewrite, *patterns)
        if any(item in stated and item not in still_open for item in _targets(original, *patterns) if item is not None):
            return True
    return False


def _unsupported_words(original: Reading, source: SourceVocabulary, rewrite: Reading) -> list[str]:
    own = {piece.lower for piece in original.pieces}
    own_stems = {stem(word) for word in own}
    known = own_stems | {stem(word) for word in source.exact} | _NEUTRAL_STEMS
    known.update(plain for plain, strong in _SUBSTITUTES.items() if strong & own_stems)
    missing: list[str] = []
    for piece in rewrite.pieces:
        word = piece.lower
        if piece.kind != "word" or word in own:
            continue
        if word in _SCOPE_WORDS:
            missing.append(word)
        elif word in FUNCTION_WORDS or word in _NUMBER_WORDS or word.endswith("n't") or _sides(word):
            continue
        elif stem(piece.raw) not in known and word.split("'")[0] not in FUNCTION_WORDS:
            missing.append(word)
    return missing


def meaning_problem(original_span: str, paragraph_text: str, rewrite_text: str) -> str | None:
    original, rewrite = read(original_span), read(rewrite_text)
    source = SourceVocabulary.from_text(f"{original_span}\n{paragraph_text}")
    figures = _figure_problem(original, rewrite)
    if figures is not None:
        return figures
    if unsupported_names(rewrite_text, source):
        return "unsupported_name"
    names = original.name_keys
    if not _is_subsequence(_name_order(rewrite, names), _name_order(original, names)):
        return "name_order_changed"
    if _swaps_a_name(original, source, rewrite):
        return "name_changed"
    if _targets(original, _NEGATION) != _targets(rewrite, _NEGATION):
        return "negation_changed"
    if _drops_framing(original, rewrite):
        return "condition_dropped"
    if _directions(original) != _directions(rewrite):
        return "direction_changed"
    if _unsupported_words(original, source, rewrite):
        return "unsupported_word"
    return None
