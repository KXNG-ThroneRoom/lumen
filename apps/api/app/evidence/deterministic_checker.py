from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from ..claims.grounding import FUNCTION_WORDS
from ..claims.matching import tolerant_normalize
from .language import (
    ACCUSATIONS,
    ASSERTIONS,
    POUND_MASS,
    POUND_WORD,
    AxisWord,
    DatePart,
    Quantity,
    Reading,
    Term,
    is_past_form,
    read,
    stem,
)
from .types import EvidenceStance

MIN_MATCHED_UNITS = 2
MIN_ALIGNMENT = 0.6
MIN_SUPPORT_ALIGNMENT = 0.8
MIN_ARGUMENT_OVERLAP = 0.6
MIN_PART_KEYS = 2
JOINTS = frozenset("and but because while".split())
ANYONE = frozenset(stem(word) for word in "man woman person people suspect boy girl".split())
LINKING = frozenset("pose poses posed show shows showed shown exhibit exhibits exhibited display displays displayed deemed considered".split())
UNDERCUT = frozenset(
    "almost nearly barely hardly scarcely falsely wrongly supposedly purportedly rumor rumors rumour rumours hoax myth "
    "another other others different former rival second previous earlier".split()
)
OPENS_A_CLAUSE = ASSERTIONS | frozenset("that as when while and but because".split())
NEW_THING = frozenset("a an some any each every no two three four five six seven eight nine ten both several many few all most".split())
BEING = frozenset("is are was were be been being got".split())
VERB_HELPERS = frozenset("is are was were has have had will would can could".split())
EXACT_FIGURE_TOLERANCE = 0.0005
CONVERSION_TOLERANCE = 0.03
DEGREE_TOLERANCE = 1.0
EXTENTS = frozenset("tall wide long deep high thick".split())
CALLED_FALSE = "one of the two calls the statement false"
OPPOSITE_ACTION = "the passage describes the opposite action or direction"
HALF_A_YEAR = 6
MONTH_ORDER = "january february march april may june july august september october november december".split()
OPPOSITES = frozenset({EvidenceStance.SUPPORTED, EvidenceStance.CONTRADICTED})


@dataclass(frozen=True)
class RuleReading:
    stance: EvidenceStance
    reason: str
    unresolved_conflict: bool = False
    whole_claim: bool = False
    set_aside: bool = False
    by_figure: bool = False


@dataclass
class _Signals:
    opposed: list[str] = field(default_factory=list)
    unclear: list[str] = field(default_factory=list)
    differing_figure: str | None = None
    differing_date: str | None = None
    figures_confirmed: bool = False
    set_aside: bool = False


def _insufficient(reason: str) -> RuleReading:
    return RuleReading(EvidenceStance.INSUFFICIENT, reason)


def resolve_refusals(reading: Reading, other: Reading) -> tuple[Reading, dict[int, str]]:
    axes, negators, kinds = list(reading.axes), list(reading.negators), {}
    other_decides = bool(other.refusals) or any(item.axis == "approval" for item in other.axes)
    known = reading.action_keys | other.action_keys
    counted = {key for item in reading.quantities for key in reading.governing_actions(item, known)}
    for at in reading.refusals:
        followed = any(item.axis == "approval" and item.index > at for item in reading.axes)
        counts_things = stem(reading.pieces[at].raw) in counted
        if other_decides and (counts_things or not followed):
            axes.append(AxisWord("approval", -1, at, reading.pieces[at].clause))
        elif not counts_things:
            negators.append(at)
            kinds[at] = "refusal"
    resolved = replace(reading, axes=sorted(axes, key=lambda item: item.index), negators=sorted(negators), refusals=[])
    return resolved, kinds


def _name_matches(name: tuple[str, ...], evidence: Reading) -> bool:
    head = name[-1]
    if set(name) <= evidence.keys:
        return True
    if head.startswith("label:"):
        return False
    return any(
        head == group[-1] and (set(group) <= set(name) or set(name) <= set(group)) for group in evidence.names
    )


def _same_arguments(claim: Reading, left: AxisWord | Quantity, evidence: Reading, right: AxisWord | Quantity) -> int:
    wanted = claim.arguments(left.index, left.clause)
    given = evidence.arguments(right.index, right.clause)
    if isinstance(right, Quantity) and right.elided:
        given |= right.nouns | evidence.arguments(-1, right.clause)
    shared = wanted & given
    return len(shared) if wanted and len(shared) >= MIN_ARGUMENT_OVERLAP * len(wanted) else 0


def _same_actor(claim: Reading, index: int, evidence: Reading, at: int, clause: int) -> bool:
    actors = claim.actors(index)
    if not actors:
        return True
    nearest = evidence.nearest_actors(at, clause)
    agent = evidence.agent(at)
    return (not nearest or bool(nearest & actors)) and (agent is None or agent in actors)


def _same_subject(claim: Reading, index: int, evidence: Reading, at: int, clause: int) -> bool:
    before = {term.key for term in claim.terms if term.index < index}
    if any(term.index > at and term.key in before for term in evidence.terms):
        return True
    head = evidence.subject_head(at, clause)
    if head is not None and head.key not in claim.keys:
        return False
    own_clause = claim.pieces[index].clause
    return claim.direct_object(index, own_clause) is not None or evidence.direct_object(at, clause) is None


def _roles_swapped(claim: Reading, evidence: Reading) -> bool:
    if claim.is_passive() != evidence.is_passive():
        return False
    places = [
        {**{term.key: term.index for term in reversed(reading.terms)}, **{f"axis:{item.axis}": item.index for item in reading.axes}}
        for reading in (claim, evidence)
    ]
    shared = places[0].keys() & places[1].keys()
    for anchor in shared:
        first, second = (place[anchor] for place in places)
        moved_after = any(places[0][key] < first and places[1][key] > second for key in shared)
        moved_before = any(places[0][key] > first and places[1][key] < second for key in shared)
        if moved_after and moved_before:
            return True
    return False


def _meaning_changed(claim: Reading, evidence: Reading, clauses: set[int]) -> str | None:
    if _roles_swapped(claim, evidence):
        return "the passage puts the same words in a different order, so who did what may differ"
    if not claim.qualifiers() <= evidence.qualifiers():
        return "a limiting word in the claim, such as all, first or before, is missing from the passage"
    if evidence.narrowing(clauses) - claim.qualifiers():
        return "the passage covers a narrower or different group than the claim"
    for key in claim.keys & evidence.keys:
        if (claim.leads(key), evidence.leads(key)) in (({"to"}, {"from"}), ({"from"}, {"to"})):
            return "the passage describes the opposite origin or destination"
        given = evidence.forms(key)
        past = any(is_past_form(item) for item in given)
        if not evidence.negators and all(is_past_form(item) for item in claim.forms(key)):
            if not past and not any(item.endswith("ing") for item in given):
                return "the claim's action is not described in the passage"
        if past and all(item.endswith("s") and not is_past_form(item) for item in claim.forms(key)):
            if any(not is_past_form(item) for item in given):
                continue
            return "the claim is about the present and the passage about the past"
    return None


def _has_other_subject(claim: Reading, evidence: Reading, item: AxisWord) -> bool:
    head = evidence.subject_head(item.index, item.clause)
    return head is not None and head.key not in claim.keys


def _compare_axes(claim: Reading, evidence: Reading, negated: tuple[set[int], set[int]], signals: _Signals) -> tuple[int, set[int]]:
    matched, clauses = 0, set()
    for word in claim.axes:
        scored = [
            (overlap, item)
            for item in evidence.axes
            if item.axis == word.axis
            and (overlap := _same_arguments(claim, word, evidence, item))
            and _same_actor(claim, word.index, evidence, item.index, item.clause)
            and _same_subject(claim, word.index, evidence, item.index, item.clause)
        ]
        if not scored:
            signals.unclear.append("the claim's action is not described in the passage")
            continue
        best = max(overlap for overlap, _ in scored)
        verdicts = set()
        for overlap, item in scored:
            if overlap < best:
                continue
            clauses.add(item.clause)
            same_sign = item.sign == word.sign
            flips = (word.index in negated[0]) + (item.index in negated[1])
            if same_sign:
                verdicts.add("aligned" if flips != 1 else "opposed")
            else:
                verdicts.add("opposed" if flips == 0 else "unclear")
        matched += 1
        used = {item.index for _, item in scored}
        elsewhere = [item for item in evidence.axes if item.axis == word.axis and item.index not in used]
        if any(item.sign != scored[0][1].sign and not _has_other_subject(claim, evidence, item) for item in elsewhere):
            verdicts.add("unclear")
        if verdicts == {"opposed"}:
            signals.opposed.append(OPPOSITE_ACTION)
        elif verdicts != {"aligned"}:
            signals.unclear.append("the passage describes the action in more than one way")
    return matched, clauses


def _compare_actions(claim: Reading, evidence: Reading) -> tuple[bool, set[int]]:
    clauses: set[int] = set()
    for term in claim.terms:
        if not claim.plain_terms.get(term.key):
            continue
        found = [item for item in evidence.terms if item.key == term.key]
        placed = [
            item
            for item in found
            if _same_actor(claim, term.index, evidence, item.index, item.clause)
            and _same_subject(claim, term.index, evidence, item.index, item.clause)
        ]
        if not placed:
            return False, clauses
        clauses |= {item.clause for item in placed}
    return True, clauses


def _is_adverb(reading: Reading, term: Term) -> bool:
    return not term.named and reading.pieces[term.index].lower.endswith("ly")


def _someone_else_speaks(denial: Reading, account: Reading) -> bool:
    for at, piece in enumerate(account.pieces):
        if piece.lower in ASSERTIONS | ACCUSATIONS:
            head = account.subject_head(at, piece.clause)
            if head is not None and head.key not in denial.keys:
                return True
    return False


def _negates_shared_wording(reading: Reading, reached: set[int], other: Reading) -> bool:
    for at in reading.negators:
        denied = (term for term in reading.terms if term.index > at and term.index in reached)
        first = next((term for term in denied if not _is_adverb(reading, term)), None)
        if first is not None and first.key in other.keys:
            return True
    return not any(term.index > at for at in reading.negators for term in reading.terms if term.index in reached)


def _compare_negation(
    claim: Reading, evidence: Reading, negated: tuple[set[int], set[int]], denies: tuple[bool, bool], signals: _Signals
) -> None:
    def keys(reading: Reading, reached: set[int]) -> set[str]:
        plain = {term.key for term in reading.terms if term.index not in reached}
        return {term.key for term in reading.terms if term.index in reached} - plain

    shared = claim.keys & evidence.keys
    in_claim, in_evidence = keys(claim, negated[0]) & shared, keys(evidence, negated[1]) & shared
    if bool(in_claim) != bool(in_evidence):
        reading, reached, other = (claim, negated[0], evidence) if in_claim else (evidence, negated[1], claim)
        if not _negates_shared_wording(reading, reached, other):
            signals.set_aside = True
            signals.unclear.append("what one of the two denies is not mentioned in the other")
            return
        if denies[0 if in_claim else 1] and _someone_else_speaks(reading, other):
            signals.set_aside = True
            signals.unclear.append("one of the two is a denial, and the other gives another speaker's account")
            return
        signals.opposed.append("one of the two is negated and the other is not")
    elif in_claim and not in_claim & in_evidence:
        signals.unclear.append("the two are negated in different ways")


def _role(reading: Reading, item: Quantity) -> str:
    if item.role:
        return item.role
    moves = any(axis.axis == "direction" and axis.clause == item.clause for axis in reading.axes)
    return "by" if moves else "level"


def aligned_figures(wanted: Quantity, item: Quantity) -> tuple[Quantity, Quantity]:
    def weighed(first: Quantity, second: Quantity) -> Quantity:
        if first.unit == "£" and first.nouns == POUND_WORD and second.unit == "mass":
            return replace(first, unit="mass", measure=POUND_MASS)
        return first

    return weighed(wanted, item), weighed(item, wanted)


def same_kind(wanted: Quantity, item: Quantity) -> bool:
    if wanted.unit != item.unit:
        return False
    if wanted.unit == "count":
        return wanted.head in item.nouns or item.head in wanted.nouns
    extents = wanted.nouns & EXTENTS, item.nouns & EXTENTS
    return not all(extents) or bool(extents[0] & extents[1])


def _comparable(claim: Reading, wanted: Quantity, evidence: Reading, item: Quantity) -> bool:
    pair = "pair:"
    if wanted.unit.startswith(pair) or item.unit.startswith(pair):
        return wanted.unit.startswith(pair) and item.unit.startswith(pair)
    if not same_kind(wanted, item):
        return False
    if wanted.rate != item.rate or not _same_actor(claim, wanted.index, evidence, item.index, item.clause):
        return False
    roles = {_role(claim, wanted), _role(evidence, item)}
    return (len(roles) == 1 or roles == {"to", "level"}) and bool(_same_arguments(claim, wanted, evidence, item))


def _counts_something_else(claim: Reading, wanted: Quantity, evidence: Reading, item: Quantity) -> bool:
    known = claim.action_keys | evidence.action_keys
    return claim.governing_actions(wanted, known) != evidence.governing_actions(item, known)


def figure_result(wanted: Quantity, item: Quantity) -> str:
    if wanted.unit.startswith("pair:"):
        return "same" if wanted.unit == item.unit else "different"
    converted = wanted.measure != item.measure
    low, high = wanted.base if converted else (wanted.low, wanted.high)
    found_low, found_high = item.base if converted else (item.low, item.high)
    tolerance = CONVERSION_TOLERANCE if converted else EXACT_FIGURE_TOLERANCE
    slack = tolerance * max(abs(value) for value in (low, high, found_low, found_high) if abs(value) < 1e300)
    if converted and wanted.unit == "temperature":
        slack = DEGREE_TOLERANCE
    if low - slack <= found_low and found_high <= high + slack:
        return "same"
    if found_low <= low and high <= found_high:
        return "loose"
    if high < found_low - slack or found_high < low - slack:
        close = _converts_to(wanted, item) or _converts_to(item, wanted) if converted else _rounds_to(wanted, item)
        return "loose" if close else "different"
    return "loose"


def _digits(value: float) -> int:
    return len(f"{abs(value):.10g}".replace(".", "").strip("0"))


def _converts_to(source: Quantity, target: Quantity) -> bool:
    if source.low != source.high or target.low != target.high or target.measure is None:
        return False
    value = (source.base[0] - target.measure.offset) / target.measure.factor
    return float(f"{value:.{max(1, _digits(target.low))}g}") == target.low


def _rounds_to(wanted: Quantity, item: Quantity) -> bool:
    if wanted.low != wanted.high or item.low != item.high:
        return False
    coarse, fine = sorted((wanted, item), key=lambda value: len(f"{value.low:.10g}".rstrip("0").replace(".", "")))
    digits = _digits(coarse.low)
    return _digits(fine.low) > digits and float(f"{fine.low:.{max(1, digits)}g}") == coarse.low


def _compare_figures(claim: Reading, evidence: Reading, signals: _Signals) -> int:
    compared, confirmed = 0, 0
    for wanted in claim.quantities:
        results: dict[str, Quantity] = {}
        skipped = False
        for left, right in (aligned_figures(wanted, item) for item in evidence.quantities):
            if not _comparable(claim, left, evidence, right):
                continue
            result = figure_result(left, right)
            if _counts_something_else(claim, left, evidence, right):
                skipped = True
                continue
            results[result] = right
        signals.set_aside |= skipped and not results
        compared += bool(results)
        if "same" in results:
            confirmed += bool(claim.governing_actions(wanted, claim.action_keys))
            continue
        if "different" in results and "loose" not in results:
            signals.differing_figure = f"{wanted.shown} in the claim, {results['different'].shown} in the passage"
        else:
            signals.unclear.append(f"the passage does not clearly give the claim's figure {wanted.shown}")
    signals.figures_confirmed = bool(confirmed) and confirmed == len(claim.quantities)
    return compared


def _date_values(items: list[DatePart], unit: str) -> set[str]:
    return {item.value for item in items if item.unit == unit}


def _date_order(item: DatePart) -> int:
    return MONTH_ORDER.index(item.value) if item.unit == "month" else int(item.value)


def _date_span(item: DatePart) -> tuple[float, float]:
    at = _date_order(item)
    return {
        None: (at, at),
        "since": (at, math.inf),
        "after": (at, math.inf),
        "until": (-math.inf, at),
        "before": (-math.inf, at - 1),
    }.get(item.bound, (-math.inf, math.inf))


def _cannot_both_hold(first: DatePart, second: DatePart, same_year: bool) -> bool:
    if first.bound == second.bound and first.bound in {None, "since", "until"}:
        return True
    (low, high), (found_low, found_high) = _date_span(first), _date_span(second)
    if high >= found_low and found_high >= low:
        return False
    return first.unit != "month" or same_year or abs(_date_order(first) - _date_order(second)) <= HALF_A_YEAR


def dates_exclude(claim: list[DatePart], evidence: list[DatePart], unit: str) -> bool:
    years = _date_values(claim, "year"), _date_values(evidence, "year")
    same_year = bool(years[0] & years[1])
    pairs = [
        (first, second)
        for first in claim
        for second in evidence
        if first.unit == second.unit == unit and not first.labels and not second.labels
    ]
    if any(first.bound is None and second.bound is None for first, second in pairs):
        return True
    if unit != "year" and all(years) and not same_year:
        return False
    return bool(pairs) and all(_cannot_both_hold(first, second, same_year) for first, second in pairs)


def _compare_dates(claim: Reading, evidence: Reading, event_clauses: set[int], signals: _Signals) -> None:
    occupied = {term.clause for term in evidence.terms} | {axis.clause for axis in evidence.axes}
    near = [item for item in evidence.dates if item.clause in event_clauses or item.clause not in occupied]
    for unit in dict.fromkeys(item.unit for item in claim.dates):
        wanted, given = _date_values(claim.dates, unit), _date_values(near, unit)
        if wanted <= given:
            continue
        shown = " and ".join(sorted(wanted))
        if unit == "weekday":
            if given:
                signals.unclear.append("the passage names a different day of the week")
        elif given and not wanted & given and dates_exclude(claim.dates, near, unit):
            signals.differing_date = f"{shown} in the claim, {' and '.join(sorted(given))} in the passage"
        else:
            signals.set_aside |= bool(given) and not wanted & given
            signals.unclear.append(f"the passage does not clearly give the claim's date {shown}")


def _hedges(reading: Reading, clauses: set[int]) -> set[str]:
    return {item.kind for item in reading.hedges if item.clause in clauses}


def _units(claim: Reading, evidence: Reading) -> Iterator[bool]:
    for name in claim.names:
        yield _name_matches(name, evidence)
    for key in claim.plain_terms:
        yield key in evidence.keys


def read_stance(claim_text: str, evidence_quote: str) -> RuleReading:
    return compare_readings(read(claim_text), read(evidence_quote))


def compare_readings(first: Reading, second: Reading) -> RuleReading:
    if tolerant_normalize(first.text).casefold().rstrip(".") == tolerant_normalize(second.text).casefold().rstrip("."):
        if first.pieces and not first.unsettled:
            return RuleReading(EvidenceStance.SUPPORTED, "the passage states the claim in the same words", whole_claim=True)
        return _insufficient("the passage does not settle the claim")
    claim, claim_kinds = resolve_refusals(first, second)
    evidence, evidence_kinds = resolve_refusals(second, first)
    negated = claim.negated(claim_kinds), evidence.negated(evidence_kinds)
    if claim.unsettled or evidence.unsettled:
        return _insufficient("the wording is a question, an absence of evidence or a double negative")

    if not all(_name_matches(name, evidence) for name in claim.names):
        return _insufficient("the passage does not mention every name in the claim")
    if any(action and key not in evidence.keys for key, action in claim.plain_terms.items()):
        return _insufficient("the claim's action is not described in the passage")
    placed, action_clauses = _compare_actions(claim, evidence)
    if not placed:
        return _insufficient("the passage attaches the action to someone or something else")

    signals = _Signals()
    axis_matches, axis_clauses = _compare_axes(claim, evidence, negated, signals)
    figures = _compare_figures(claim, evidence, signals)
    if OPPOSITE_ACTION in signals.opposed and signals.figures_confirmed and not (claim.negators or evidence.negators):
        signals.opposed.remove(OPPOSITE_ACTION)
        signals.unclear.append("the passage gives the claim's figure for the same action, beside an opposite one")
    units = list(_units(claim, evidence))
    matched, total = sum(units) + axis_matches, len(units) + len(claim.axes)
    if not matched or matched + figures < MIN_MATCHED_UNITS or matched < MIN_ALIGNMENT * total or axis_matches < len(claim.axes):
        return _insufficient("the passage shares too little with the claim")

    shared_clauses = {term.clause for term in evidence.terms if term.key in claim.keys} | axis_clauses
    if _hedges(claim, {piece.clause for piece in claim.pieces}) != _hedges(evidence, shared_clauses):
        return _insufficient("one of the two is hedged, planned or conditional and the other is not")

    changed = _meaning_changed(claim, evidence, shared_clauses)
    if changed:
        return _insufficient(changed)
    _compare_negation(claim, evidence, negated, (bool(claim_kinds), bool(evidence_kinds)), signals)
    denied = claim.denied(claim), evidence.denied(claim)
    if None in denied:
        return _insufficient("the passage calls something false, but it is not clear that it means this claim")
    if denied[0] != denied[1]:
        if not denied[0] and claim.reports_speech():
            return _insufficient("the claim is about what someone said, and the passage says the statement itself is false")
        signals.opposed.append(CALLED_FALSE)
    _compare_dates(claim, evidence, axis_clauses | action_clauses or shared_clauses, signals)
    reading = _decide(claim, signals, bool(negated[0] or negated[1]), matched / total)
    set_aside = signals.set_aside and reading.stance is EvidenceStance.INSUFFICIENT
    return replace(reading, whole_claim=matched == total and not claim_kinds, set_aside=set_aside)


def _decide(claim: Reading, signals: _Signals, any_negation: bool, alignment: float) -> RuleReading:
    def unresolved(reason: str) -> RuleReading:
        conflict = bool(signals.opposed or signals.differing_figure)
        return RuleReading(EvidenceStance.INSUFFICIENT, reason, unresolved_conflict=conflict)

    figures_first = signals.differing_figure is not None or any(axis.axis == "direction" for axis in claim.axes)
    if signals.differing_date and figures_first:
        return unresolved(f"the passage covers a different date: {signals.differing_date}")
    if CALLED_FALSE in signals.opposed and len(set(signals.opposed)) > 1:
        return unresolved("the passage reverses the claim more than once")
    if signals.opposed:
        if any("more than one way" in item or "different ways" in item for item in signals.unclear):
            return unresolved(signals.unclear[0])
        return RuleReading(EvidenceStance.CONTRADICTED, signals.opposed[0])
    if signals.differing_figure or signals.differing_date:
        if any_negation:
            return unresolved("a figure or date differs but the wording is negated")
        if signals.differing_figure:
            return RuleReading(EvidenceStance.CONTRADICTED, f"the figures differ: {signals.differing_figure}", by_figure=True)
        return RuleReading(EvidenceStance.CONTRADICTED, f"the dates differ: {signals.differing_date}")
    if signals.unclear:
        return _insufficient(signals.unclear[0])
    if alignment < MIN_SUPPORT_ALIGNMENT:
        return _insufficient("the passage shares only part of the claim")
    return RuleReading(EvidenceStance.SUPPORTED, "the passage shares the claim's names, action, figures and polarity")


def _polarity(reading: Reading) -> tuple[int, frozenset[str]]:
    return len(reading.negators) + len(reading.refusals) + len(reading.denials), frozenset(item.kind for item in reading.hedges)


def _facts(reading: Reading) -> frozenset[str]:
    figures = {f"figure:{item.unit}:{item.low}:{item.high}" for item in reading.quantities}
    return reading.name_keys | figures | {f"date:{item.unit}:{item.value}:{item.bound}" for item in reading.dates}


def _who_acts(claim: Reading) -> frozenset[str]:
    said = next((at for at, piece in enumerate(claim.pieces) if piece.lower in ASSERTIONS), -1)
    return frozenset(term.key for term in claim.terms if term.named and term.index > said)


def _someone_else_acts(claim: Reading, part: Reading, passage: Reading) -> bool:
    actors = _who_acts(claim)
    if not actors:
        return False
    shared = {term.key for term in part.terms if not term.named} & passage.keys
    for key in shared:
        nearest = [passage.nearest_actors(term.index, term.clause) for term in passage.terms if term.key == key]
        if all(found and not found & actors for found in nearest):
            return True
    return False


def _verbs(reading: Reading) -> set[int]:
    active = {term.index for term in reading.terms if term.action} | {axis.index for axis in reading.axes}
    return active | {at for at, piece in enumerate(reading.pieces) if piece.lower in VERB_HELPERS}


def _undergone(reading: Reading, keys: frozenset[str]) -> set[str]:
    return {
        term.key
        for term in reading.terms
        if term.action and term.key in keys and any(piece.lower in BEING for piece in reading.pieces[max(0, term.index - 2) : term.index])
    }


def _subject(reading: Reading) -> str | None:
    said = next((at for at, piece in enumerate(reading.pieces) if piece.lower in ASSERTIONS), -1)
    verb = min((at for at in _verbs(reading) if at > said), default=-1)
    return next((term.key for term in reversed(reading.terms) if said < term.index < verb), None)


def _content(reading: Reading, linking: bool, start: int = 0) -> list[tuple[str, int]]:
    skipped = FUNCTION_WORDS | VERB_HELPERS | (LINKING if linking else frozenset())
    return [
        (stem(piece.raw), at)
        for at, piece in enumerate(reading.pieces)
        if at >= start and piece.raw[0].isalnum() and piece.lower not in skipped
    ]


def _acts_directly(form: str, before: tuple[str, int] | None, start: int, passage: Reading) -> bool:
    if before is None or passage.pieces[before[1]].lower != form:
        return False
    at = before[1]
    lead = at - 1
    while lead >= 0 and (passage.pieces[lead].raw[0].isdigit() or passage.pieces[lead].lower in {"year", "old"}):
        lead -= 1
    if lead >= 0 and passage.pieces[lead].lower in {"the", "this"}:
        lead -= 1
    after_comma = lead >= 0 and passage.text[passage.pieces[lead].end : passage.pieces[lead + 1].start].strip() in {",", ";", ":"}
    if lead >= 0 and not after_comma and passage.pieces[lead].lower not in OPENS_A_CLAUSE:
        return False
    joined = any(piece.lower in JOINTS for piece in passage.pieces[at + 1 : start])
    return not joined and "," not in passage.text[passage.pieces[at].end : passage.pieces[start].start]


def _same_things(part: Reading, wanted: list[int], passage: Reading, given: list[int]) -> bool:
    def introduced(reading: Reading, at: int) -> str:
        return reading.pieces[at - 1].lower if at else ""

    pairs = ((introduced(part, left), introduced(passage, right)) for left, right in zip(wanted, given, strict=True))
    return all(left == right or right not in NEW_THING for left, right in pairs)


def _states_in_one_run(claim: Reading, part: Reading, passage: Reading) -> bool:
    said = next((at for at, piece in enumerate(part.pieces) if piece.lower in ASSERTIONS), -1)
    linking = any(piece.lower in LINKING for piece in part.pieces[said + 1 :])
    subject = _subject(part) or _subject(claim)
    form = next((claim.pieces[term.index].lower for term in claim.terms if term.key == subject), "")
    words = _content(part, linking, said + 1)
    words = words[1:] if words and words[0][0] == subject else words
    run = [word for word, _ in words]
    given = _content(passage, linking)
    light = LINKING | {"had", "has", "have"}
    for at in range(len(given) - len(run) + 1 if run and subject else 0):
        if [word for word, _ in given[at : at + len(run)]] != run:
            continue
        if not _same_things(part, [index for _, index in words], passage, [index for _, index in given[at : at + len(run)]]):
            continue
        start = given[at][1]
        verb = next((index for index in range(start - 1, -1, -1) if index in _verbs(passage) or passage.pieces[index].lower in light), None)
        if linking and (verb is None or passage.pieces[verb].lower not in light):
            continue
        if subject in ANYONE or _acts_directly(form, given[at - 1] if at else None, start, passage):
            return True
    return False


def _owners(reading: Reading) -> set[str]:
    owning = (term for term in reading.terms if reading.pieces[term.index].lower.replace("’", "'").endswith(("'s", "s'")))
    return {term.key for term in owning}


def _keeps_the_object(part: Reading, passage: Reading) -> bool:
    for term in part.terms:
        wanted = part.direct_object(term.index, term.clause) if term.action else None
        if wanted is None or term.key not in passage.keys:
            continue
        found = [passage.direct_object(item.index, item.clause) for item in passage.terms if item.key == term.key]
        extended = {item.index - 1 for item in passage.terms if item.key not in part.keys and not item.action}
        if not any(item is not None and item.key == wanted.key and item.index not in extended for item in found):
            return False
    return True


def states_part(claim_text: str, part_text: str, passage_text: str) -> bool:
    claim, part, passage = read(claim_text), read(part_text), read(passage_text)
    if claim.unsettled or part.unsettled or passage.unsettled:
        return False
    if not _polarity(claim) == _polarity(part) == _polarity(passage):
        return False
    if not part.pieces or part.pieces[-1].lower in FUNCTION_WORDS:
        return False
    wanted, whole = part.keys | _facts(part), claim.keys | _facts(claim)
    if len(wanted) < MIN_PART_KEYS or not wanted < whole:
        return False
    if not _facts(part) <= _facts(passage) | passage.keys:
        return False
    if not _states_in_one_run(claim, part, passage):
        return False
    if any(item.axis == other.axis and item.sign != other.sign for item in part.axes for other in passage.axes):
        return False
    if _undergone(part, passage.keys) != _undergone(passage, part.keys):
        return False
    if {piece.lower for piece in passage.pieces} & UNDERCUT - {piece.lower for piece in claim.pieces}:
        return False
    if (_owners(passage) & claim.keys) - _owners(claim) or not _keeps_the_object(part, passage):
        return False
    if _someone_else_acts(claim, part, passage):
        return False
    compared = compare_readings(part, passage)
    return compared.stance is not EvidenceStance.CONTRADICTED and not compared.unresolved_conflict and not _roles_swapped(part, passage)


def claim_parts(claim_text: str) -> list[str]:
    claim = read(claim_text)
    active = _verbs(claim)
    parts, start = [], 0
    for at, piece in enumerate(claim.pieces):
        last = at + 1 == len(claim.pieces)
        between_figures = 0 < at and not last and claim.pieces[at - 1].raw[0].isdigit() and claim.pieces[at + 1].raw[0].isdigit()
        joint = piece.lower in JOINTS and not between_figures and any(start <= index < at for index in active) and any(index > at for index in active)
        if joint or last:
            whole = claim_text[claim.pieces[start].start : len(claim_text) if last else piece.start]
            parts.append(whole.removeprefix("that ").rstrip(" ,;.\n"))
            start = at + 1
    return parts if len(parts) > 1 else []


def part_stated(claim_text: str, passage_text: str) -> str | None:
    parts = claim_parts(claim_text)
    stated = [part for part in parts if states_part(claim_text, part, passage_text)]
    return max(stated, key=len) if stated and len(stated) < len(parts) else None


def check_stance_deterministic(claim_text: str, evidence_quote: str) -> EvidenceStance:
    return read_stance(claim_text, evidence_quote).stance


def reconcile_checkers(
    primary_stance: EvidenceStance, secondary_stance: EvidenceStance | None, unresolved_conflict: bool = False
) -> tuple[bool, str | None]:
    if secondary_stance is None:
        return False, None
    primary, secondary = EvidenceStance(primary_stance), EvidenceStance(secondary_stance)
    readings = {primary, secondary}
    opposed = readings == OPPOSITES
    mixed = EvidenceStance.CONFLICTING in readings and bool(readings & OPPOSITES)
    missed = primary is EvidenceStance.INSUFFICIENT and secondary is EvidenceStance.CONTRADICTED
    unsettled = unresolved_conflict and secondary is EvidenceStance.INSUFFICIENT and primary in OPPOSITES
    if not (opposed or mixed or missed or unsettled):
        return False, None
    detail = " after finding a reversed wording or figure it could not settle" if unsettled else ""
    return True, (
        f"checkers disagree: the first checker read this passage as {primary.value}, "
        f"the fixed-rule checker as {secondary.value}{detail}. Neither reading was discarded."
    )
