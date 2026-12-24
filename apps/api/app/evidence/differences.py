from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from .deterministic_checker import (
    EXACT_FIGURE_TOLERANCE,
    RuleReading,
    aligned_figures,
    dates_exclude,
    figure_result,
    resolve_refusals,
    same_kind,
)
from .language import DatePart, Quantity, Reading, Term, stem
from .types import DifferenceKind, EvidenceStance, OtherCount

Relation = Literal["same", "higher", "lower", "different"]
Harm = Literal["killed", "injured"]

UPDATE_WINDOW = timedelta(days=7)
KILLED = frozenset(stem(word) for word in "kill killed dead die died dying death deaths fatality fatalities slain murdered perished".split())
INJURED = frozenset(stem(word) for word in "injure injured injuring injury injuries wound wounded hurt".split())
VIOLENCE = KILLED | frozenset(stem(word) for word in "shot shoot stabbed gunned".split())
PEOPLE = frozenset(stem(word) for word in "people person persons others victim victims".split())
PERSONS = PEOPLE | frozenset(
    stem(word)
    for word in "man woman boy girl child teenager youth relative worker student soldier officer civilian passenger resident "
    "tourist protester journalist patient prisoner migrant".split()
)
PLACED_BY = frozenset("in at on from near across within inside outside of with to by into".split())
INCLUDED = frozenset("including include includes included among another additional further".split())
BOUND_PHRASES = (("at", "least"), ("at", "most"), ("up", "to"), *((word, "than") for word in ("more", "less", "fewer", "greater", "higher", "lower")))
BOUND_WORDS = frozenset("about around roughly approximately nearly almost some over above under below exceeding".split())
SHUTS_OUT_OTHERS = frozenset("only sole solely alone lone single one just survived survive survives alive unhurt unharmed uninjured safe safely".split())
LIMITS = frozenset("only just".split())
DIES = frozenset("died dies perished".split())
SEVERAL_IN_ONE = frozenset("people men women children family couple group crew team police".split())
ONE_LEADS = frozenset("a an the his her their another".split())
SINGULAR_LEADS = frozenset("a an his her".split())


@dataclass(frozen=True)
class Weighing:
    stance: EvidenceStance
    difference: DifferenceKind | None = None
    note: str | None = None
    other_counts: tuple[OtherCount, ...] = ()


@dataclass(frozen=True)
class _Compared:
    wanted: Quantity
    item: Quantity
    relation: Relation
    harm: Harm | None
    by_date: bool = False


def is_earlier_report(report_published: str | None, article_published: str | None) -> bool:
    if not report_published or not article_published:
        return False
    try:
        report, article = datetime.fromisoformat(report_published), datetime.fromisoformat(article_published)
    except ValueError:
        return False
    timed = report.tzinfo is not None and article.tzinfo is not None and "T" in report_published and "T" in article_published
    gap = article - report if timed else datetime.combine(article.date(), datetime.min.time()) - datetime.combine(report.date(), datetime.min.time())
    return timedelta(0) < gap <= UPDATE_WINDOW


def _is_a_range(reading: Reading, first: Quantity, second: Quantity) -> bool:
    pieces = reading.pieces
    return (
        first.index > 0
        and pieces[first.index - 1].lower == "between"
        and _last(reading, first) == second.index - 2
        and pieces[second.index - 1].lower == "and"
        and first.unit in {"count", second.unit}
        and first.head is None
        and first.low == first.high < second.low == second.high
    )


def _with_ranges(reading: Reading) -> Reading:
    joined: list[Quantity] = []
    acting = {term.index for term in reading.terms if term.action} | {axis.index for axis in reading.axes}
    for item in reading.quantities:
        first = joined[-1] if joined else None
        if first is None or not _is_a_range(reading, first, item):
            joined.append(item)
            continue
        start = first.index - 1
        led = any(at < start and reading.pieces[at].clause == first.clause for at in acting)
        shown = reading.text[reading.pieces[start].start : reading.pieces[item.index].start] + item.shown
        joined[-1] = replace(item, low=first.low, role=None, index=start, clause=first.clause if led else item.clause, shown=shown)
    return replace(reading, quantities=joined)


def _harm_of(keys: frozenset[str]) -> Harm | None:
    killed, injured = bool(keys & KILLED), bool(keys & INJURED)
    if killed == injured:
        return None
    return "killed" if killed else "injured"


def _follows_a_preposition(reading: Reading, item: Quantity) -> bool:
    at = item.index - 1
    while at >= 0 and reading.pieces[at].lower in BOUND_WORDS:
        at -= 1
    if at >= 1 and (reading.pieces[at - 1].lower, reading.pieces[at].lower) in BOUND_PHRASES:
        at -= 2
    return at >= 0 and reading.pieces[at].lower in PLACED_BY


def _harm(reading: Reading, item: Quantity) -> Harm | None:
    if item.unit != "count":
        return None
    if not item.elided and (named := _harm_of(frozenset({item.head or ""}))):
        return named
    if item.head is not None and not item.nouns & (PERSONS | KILLED | INJURED) and _follows_a_preposition(reading, item):
        return None
    acts = reading.governing_actions(item, reading.action_keys | KILLED | INJURED)
    if acts & (KILLED | INJURED):
        return _harm_of(acts)
    if item.head is not None and item.head not in PEOPLE and not item.nouns & (KILLED | INJURED):
        return None
    inside = frozenset(term.key for term in reading.terms if term.clause == item.clause)
    if inside & (KILLED | INJURED):
        return _harm_of(inside)
    after = next((piece.lower for piece in reading.pieces[_last(reading, item) + 1 :][:1]), "")
    unnamed = item.head in PEOPLE or after in {"others", "more"}
    return _harm_of(reading.keys) if unnamed and not acts else None


def _last(reading: Reading, item: Quantity) -> int:
    end = reading.pieces[item.index].start + len(item.shown)
    return max(at for at, piece in enumerate(reading.pieces) if at == item.index or piece.end <= end)


def _is_a_subset(reading: Reading, item: Quantity) -> bool:
    before = [piece.lower for piece in reading.pieces[max(0, item.index - 3) : item.index]]
    after = [piece.lower for piece in reading.pieces[_last(reading, item) + 1 :][:2]]
    return bool(INCLUDED & set(before)) or after[:2] in (["of", "them"], ["of", "whom"]) or after[:1] == ["more"]


def _one_of_a_group(reading: Reading) -> int | None:
    words = [piece.lower for piece in reading.pieces]
    return next(
        (at for at in range(len(words) - 1) if words[at : at + 2] == ["one", "of"] and (at == 0 or words[at - 1] not in SHUTS_OUT_OTHERS)),
        None,
    )


def _within_a_group(reading: Reading, item: Quantity) -> bool:
    group = _one_of_a_group(reading)
    return group is not None and group < item.index < group + 4


def _heads_match(first: Quantity, second: Quantity) -> bool:
    generic = PEOPLE | KILLED | INJURED | {None}
    return first.head == second.head or (first.head in generic and second.head in generic)


def _counts_the_same(claim: Reading, wanted: Quantity, passage: Reading, item: Quantity) -> bool:
    if wanted.unit.startswith("pair:") or item.unit.startswith("pair:"):
        return False
    if _within_a_group(claim, wanted) or _within_a_group(passage, item):
        return False
    if _is_a_subset(claim, wanted) != _is_a_subset(passage, item):
        return False
    harms = _harm(claim, wanted), _harm(passage, item)
    if any(harms):
        return harms[0] == harms[1] and _heads_match(wanted, item)
    if not same_kind(wanted, item) or (wanted.rate, wanted.role) != (item.rate, item.role):
        return False
    known = claim.action_keys | passage.action_keys
    acts = claim.governing_actions(wanted, known)
    return bool(acts) and acts == passage.governing_actions(item, known)


def _value(low: float, high: float) -> float:
    if math.isinf(high):
        return low
    return high if math.isinf(low) else (low + high) / 2


def _relation(wanted: Quantity, item: Quantity) -> Relation:
    left, right = aligned_figures(wanted, item)
    if figure_result(left, right) == "different":
        return "different"
    (low, high), (found_low, found_high) = (left.base, right.base) if left.measure != right.measure else ((left.low, left.high), (right.low, right.high))
    slack = EXACT_FIGURE_TOLERANCE * max(abs(value) for value in (low, high, found_low, found_high) if not math.isinf(value))
    if math.isinf(low) or math.isinf(found_low) or not (math.isinf(high) or math.isinf(found_high)):
        return "same"
    if math.isinf(high) and found_low < low - slack and found_high <= low + slack:
        return "different"
    value, found = _value(low, high), _value(found_low, found_high)
    if abs(value - found) <= slack:
        return "same"
    return "higher" if found > value else "lower"


def _best(claim: Reading, wanted: Quantity, passage: Reading) -> _Compared | None:
    harm = _harm(claim, wanted)
    found = [
        _Compared(wanted, item, _relation(wanted, item), harm)
        for item in passage.quantities
        if _counts_the_same(claim, wanted, passage, item)
    ]
    order = ("same", "higher", "lower", "different")
    return min(found, key=lambda entry: order.index(entry.relation), default=None)


def _allow_earlier_counts(claim: Reading, passage: Reading, found: list[_Compared]) -> list[_Compared]:
    def is_lower(entry: _Compared) -> bool:
        return entry.harm is not None and entry.relation == "different" and entry.item.high < entry.wanted.low

    deaths = [entry for entry in found if entry.harm == "killed"]
    passage_counts_deaths = any(_harm(passage, item) == "killed" for item in passage.quantities)
    whole_count_is_lower = bool(deaths) and all(is_lower(entry) or entry.relation == "lower" for entry in deaths)
    allowed = {"killed": True, "injured": whole_count_is_lower or not passage_counts_deaths}
    return [
        replace(entry, relation="lower", by_date=True) if is_lower(entry) and allowed[str(entry.harm)] else entry
        for entry in found
    ]


def _compare(claim: Reading, passage: Reading, earlier: bool) -> list[_Compared]:
    found = [entry for wanted in claim.quantities if (entry := _best(claim, wanted, passage)) is not None]
    dated = any(item.unit == "year" for item in (*claim.dates, *passage.dates))
    return _allow_earlier_counts(claim, passage, found) if earlier and not dated else found


def gives_an_updated_toll(claim: Reading, passages: Iterable[Reading]) -> bool:
    deaths = [item for item in claim.quantities if _harm(claim, item) == "killed"]
    for passage in passages if deaths else ():
        compared = [entry for wanted in deaths if (entry := _best(claim, wanted, passage)) is not None]
        if any(entry.relation in ("same", "higher") or (entry.relation == "different" and entry.item.low > entry.wanted.high) for entry in compared):
            return True
    return False


def _keys(reading: Reading, terms: list[Term]) -> set[str]:
    return {_harm_of(frozenset({term.key})) or term.key for term in terms}


def _denied_keys(reading: Reading, kinds: dict[int, str]) -> set[str]:
    reached = reading.negated(kinds)
    plain = _keys(reading, [term for term in reading.terms if term.index not in reached])
    denied = _keys(reading, [term for term in reading.terms if term.index in reached]) - plain
    return denied | {f"axis:{item.axis}" for item in reading.axes if item.index in reached}


def _all_keys(reading: Reading) -> set[str]:
    return _keys(reading, reading.terms) | {f"axis:{item.axis}" for item in reading.axes}


def _dates_differ(claim: list[DatePart], passage: list[DatePart]) -> bool:
    for unit in {item.unit for item in claim}:
        wanted = {item.value for item in claim if item.unit == unit}
        given = {item.value for item in passage if item.unit == unit}
        if given and not wanted & given and (unit == "weekday" or dates_exclude(claim, passage, unit)):
            return True
    return False


def _counts_several_people(reading: Reading) -> bool:
    return any(item.unit == "count" and item.low >= 2 and bool(item.nouns & (PERSONS | KILLED | INJURED)) for item in reading.quantities)


def _says_only_one(reading: Reading) -> bool:
    words = [piece.lower for piece in reading.pieces]
    return any(first in LIMITS and second == "one" for first, second in zip(words, words[1:], strict=False))


def has_visible_opposition(first: Reading, second: Reading) -> bool:
    if _counts_several_people(first) and _says_only_one(second) and _acts_in_common(first, second):
        return True
    claim, claim_kinds = resolve_refusals(first, second)
    passage, passage_kinds = resolve_refusals(second, first)
    if bool(claim.denials) != bool(passage.denials):
        return True
    denied = _denied_keys(claim, claim_kinds) & _all_keys(passage), _denied_keys(passage, passage_kinds) & _all_keys(claim)
    if bool(denied[0]) != bool(denied[1]):
        return True
    signs = [{(item.axis, item.sign) for item in reading.axes} for reading in (claim, passage)]
    if any((axis, -sign) in signs[1] and (axis, sign) not in signs[1] for axis, sign in signs[0]):
        return True
    return _dates_differ(claim.dates, passage.dates)


def _acts_in_common(claim: Reading, passage: Reading) -> set[str]:
    acts = {term.key for term in claim.terms if not term.named and term.key in claim.action_keys | VIOLENCE | INJURED}
    acts |= (VIOLENCE if acts & VIOLENCE else set()) | (INJURED if acts & INJURED else set())
    return acts & {term.key for term in passage.terms if not term.named}


def _one_person_dies(reading: Reading, at: int) -> bool:
    if reading.pieces[at].lower not in DIES or at < 1:
        return False
    subject = reading.pieces[at - 1].lower
    named = any(term.index == at - 1 and term.named for term in reading.terms)
    led = at >= 2 and reading.pieces[at - 2].lower in ONE_LEADS
    return (named or led) and not subject.endswith("s") and subject not in SEVERAL_IN_ONE


def _speaks_of_one(reading: Reading, at: int) -> bool:
    before = [piece.lower for piece in reading.pieces[max(0, at - 3) : at]]
    if "were" in before or "are" in before:
        return False
    if "was" in before or ("been" in before and {"had", "has"} & set(before)):
        return True
    if _one_person_dies(reading, at):
        return True
    following = reading.pieces[at + 1 : at + 2]
    named = {term.index for term in reading.terms if term.named}
    return any(piece.lower in SINGULAR_LEADS for piece in following) or at + 1 in named


def names_one_of_several(claim: Reading, passage: Reading) -> bool:
    group = _one_of_a_group(passage)
    words = {piece.lower for at, piece in enumerate(passage.pieces) if at != group}
    if not _counts_several_people(claim) or words & SHUTS_OUT_OTHERS:
        return False
    if any(
        item.unit == "count" and not _within_a_group(passage, item) and item.nouns & (PERSONS | KILLED | INJURED)
        for item in passage.quantities
    ):
        return False
    acts = _acts_in_common(claim, passage)
    if group is not None and acts:
        return True
    return any(term.key in acts and not term.named and _speaks_of_one(passage, term.index) for term in passage.terms)


def figure_words(reading: Reading, item: Quantity) -> str:
    before = tuple(piece.lower for piece in reading.pieces[max(0, item.index - 2) : item.index])
    size = 2 if before in BOUND_PHRASES else 1 if before[-1:] and before[-1] in BOUND_WORDS else 0
    shown = item.shown[:1].lower() + item.shown[1:]
    return " ".join([*before[len(before) - size :], shown])


def _named_figure(reading: Reading, item: Quantity, harm: Harm | None) -> str:
    words = figure_words(reading, item)
    if harm:
        return f"{words} {harm}"
    after = reading.pieces[_last(reading, item) + 1 :][:1]
    return f"{words} {after[0].raw}" if item.unit == "count" and after and stem(after[0].raw) == item.head else words


def _other_count(claim: Reading, passage: Reading, entry: _Compared) -> OtherCount:
    return OtherCount(
        direction="higher" if entry.relation == "higher" else "lower",
        figure=figure_words(passage, entry.item) if entry.harm else _named_figure(passage, entry.item, None),
        claim_figure=figure_words(claim, entry.wanted) if entry.harm else _named_figure(claim, entry.wanted, None),
        counted=entry.harm,
        earlier_report=entry.by_date,
    )


def _count_note(found: tuple[OtherCount, ...]) -> str:
    parts = []
    for item in found:
        counted = f" {item.counted}" if item.counted else ""
        reason = (
            "This report is older, and casualty counts are often updated." if item.earlier_report else "Both can be true."
        )
        parts.append(f"Gives a {item.direction} count: {item.figure}{counted}, beside {item.claim_figure} in the claim. {reason}")
    return " ".join(parts)


def _part_note(claim: Reading, passage: Reading, different: list[_Compared]) -> str:
    listed = "; ".join(
        f"{_named_figure(claim, entry.wanted, entry.harm)} in the claim, "
        f"{_named_figure(passage, entry.item, None) if entry.harm is None else figure_words(passage, entry.item)} here"
        for entry in different
    )
    return f"Differs on only part of the claim: {listed}."


UNCONFIRMED_NOTE = (
    "Only the model read this as contradicting the claim. The fixed rules found no differing figure or date, no denial and no "
    "opposite action in it, so it counts as possibly against."
)
ONE_OF_SEVERAL_NOTE = (
    "Speaks of one person where the claim counts more than one. That does not deny the others, so it does not settle the claim."
)


def _figures_at_issue(claim: Reading, found: list[_Compared]) -> int:
    matched = {entry.wanted.index for entry in found}
    harmed = {
        item.index
        for item in claim.quantities
        if _harm(claim, item) and (item.head is None or item.head in KILLED | INJURED or item.nouns & PERSONS)
    }
    acted = {
        item.index
        for item in claim.quantities
        if claim.governing_actions(item, claim.action_keys) and not _follows_a_preposition(claim, item)
    }
    return len(matched | (harmed or acted))


def weigh(
    claim: Reading, passage: Reading, stance: EvidenceStance, rules: RuleReading, *, earlier: bool = False, other_count: bool = False
) -> Weighing:
    claim, passage = _with_ranges(claim), _with_ranges(passage)
    found = _compare(claim, passage, earlier)
    different = [entry for entry in found if entry.relation == "different"]
    others = tuple(_other_count(claim, passage, entry) for entry in found if entry.relation in ("higher", "lower"))
    harmed = any(item.counted for item in others)
    counts = Weighing(EvidenceStance.INSUFFICIENT, "other_count", _count_note(others), others)
    opposed = has_visible_opposition(claim, passage)
    agrees = stance is EvidenceStance.SUPPORTED or (stance is EvidenceStance.INSUFFICIENT and rules.stance is EvidenceStance.SUPPORTED)

    if agrees and not other_count:
        return counts if harmed and not different and not opposed else Weighing(stance)
    if stance is EvidenceStance.INSUFFICIENT and not other_count:
        return Weighing(stance)
    if opposed or (rules.stance is EvidenceStance.CONTRADICTED and not rules.by_figure):
        return Weighing(stance)
    if different and len(different) < _figures_at_issue(claim, found):
        note = " ".join(filter(None, [_part_note(claim, passage, different), _count_note(others)]))
        return Weighing(EvidenceStance.CONTRADICTED, "part", note, others)
    if different:
        return Weighing(EvidenceStance.CONTRADICTED if other_count else stance)
    if others:
        return counts
    if stance is not EvidenceStance.CONTRADICTED or rules.unresolved_conflict or rules.stance is EvidenceStance.CONTRADICTED:
        return Weighing(stance)
    if names_one_of_several(claim, passage):
        return Weighing(EvidenceStance.INSUFFICIENT, "one_of_several", ONE_OF_SEVERAL_NOTE)
    if rules.stance is not EvidenceStance.INSUFFICIENT:
        return Weighing(stance)
    return Weighing(stance, "unconfirmed", UNCONFIRMED_NOTE)
