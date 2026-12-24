from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .claims.types import ClaimKind, ExtractedClaim, ExtractionRun, VerifiabilityKind
from .coverage.types import IndependenceReport
from .evidence.types import (
    ClaimEvidenceSummary,
    EvidenceEdge,
    EvidenceRun,
    EvidenceStance,
    OtherCount,
    PriorFactCheckMatch,
    SkippedPassage,
    SourceProximity,
)

RULE_VERSION_V3 = "lumen.rules.v0.5"

BASE_POINT = 0.20
BASE_HALF_WIDTH = 0.12
PRIMARY_SUPPORT_BONUS = 0.25
FIRST_STREAM_BONUS = 0.18
EXTRA_STREAM_BONUS = 0.12
MAX_STREAM_BONUS = 0.36
CONTRADICTION_CAP = 0.50
CONTRADICTION_PENALTY = 0.12
CONTRADICTION_FLOOR = 0.10
CONTRADICTION_WIDENING = 0.08
MAX_WIDENING_STREAMS = 8
CONFLICT_CAP = 0.50
CONFLICT_WIDENING = 0.08
MAX_CONFLICT_WIDENING_STREAMS = 3
PART_DIFFERENCE_CAP = 0.50
PART_DIFFERENCE_WIDENING = 0.04
UNCONFIRMED_CAP = 0.60
UNCONFIRMED_WIDENING = 0.08
MAX_UNCONFIRMED_WIDENING_STREAMS = 3
ANONYMOUS_CAP = 0.45
ANONYMOUS_WIDENING = 0.06
MISSING_DENOMINATOR_CAP = 0.40
MISSING_CONTEXT_WIDENING = 0.06
DISAGREEMENT_CAP = 0.60
DISAGREEMENT_WIDENING = 0.12
INSUFFICIENT_EVIDENCE_CAP = 0.25
UNCHECKED_LOW, UNCHECKED_POINT, UNCHECKED_HIGH = 0.0, 0.20, 0.50

STRONG_THRESHOLD = 0.80
STRONG_MIN_STREAMS = 2
PROBABLE_THRESHOLD = 0.65
PLAUSIBLE_THRESHOLD = 0.45
UNRESOLVED_THRESHOLD = 0.26

MAX_RELATED_QUOTES = 5
MAX_PARTIAL_QUOTES = 5
MAX_COUNTS_NAMED = 3

ATTACH_COVERAGE = "Attach related coverage or primary documents to check this claim."

ChipDimension = Literal[
    "primary_evidence",
    "independent_streams",
    "anonymity",
    "attribution",
    "contradiction",
    "missing_denominator",
    "checker_agreement",
    "verifiability",
]
ChipState = Literal["present", "absent", "flagged", "disagreed", "not_applicable"]
ScoredStatus = Literal[
    "unchecked",
    "unknown",
    "other_count",
    "partly_supported",
    "unresolved",
    "partly_contradicted",
    "contradicted",
    "contested",
    "plausible",
    "probable",
    "strongly_corroborated",
    "not_checkable",
]

_NOT_CHECKABLE = {
    VerifiabilityKind.NOT_CHECKABLE_OPINION: (
        "Opinion or value judgment; evidence cannot settle it",
        "This is an opinion or value judgment, so no factual confidence is given.",
        "Evidence cannot settle an opinion. A factual claim behind it could be checked separately.",
    ),
    VerifiabilityKind.NOT_CHECKABLE_FUTURE: (
        "About the future; not checkable yet",
        "This is about something that has not happened yet, so no factual confidence is given.",
        "It can be checked once the event has happened or its date has passed.",
    ),
    VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE: (
        "No evidence could show this right or wrong",
        "No evidence could support or contradict this as worded, so no factual confidence is given.",
        "A more specific version of the claim, with something that can be observed, could be checked.",
    ),
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceStateChip(_Strict):
    rule_id: str
    dimension: ChipDimension
    state: ChipState
    label: str
    effect: str


class ConfidenceBand(_Strict):
    low: float = Field(ge=0, le=1)
    high: float = Field(ge=0, le=1)
    point: float = Field(ge=0, le=1)
    width: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "ConfidenceBand":
        if not self.low <= self.point <= self.high:
            raise ValueError("a confidence band needs low <= point <= high")
        if abs(self.width - (self.high - self.low)) > 1e-9:
            raise ValueError("a confidence band's width must equal high - low")
        return self


class ScoredClaim(_Strict):
    claim_id: str
    text: str
    quote: str
    quote_start: int
    quote_end: int
    kind: ClaimKind
    verifiability: VerifiabilityKind
    asserted_by: str
    attributed: bool
    status: ScoredStatus
    confidence_band: ConfidenceBand
    evidence_state_vector: list[EvidenceStateChip] = Field(min_length=1)
    confidence_reasons: list[str] = Field(min_length=1)
    applied_caps: list[str]
    what_would_change_this: list[str] = Field(min_length=1)
    supporting_independent_streams: int = Field(ge=0)
    contradicting_independent_streams: int = Field(ge=0)
    undisputed_supporting_streams: int = Field(default=0, ge=0)
    disputed_supporting_streams: int = Field(default=0, ge=0)
    conflicting_independent_streams: int = Field(default=0, ge=0)
    partial_independent_streams: int = Field(default=0, ge=0)
    unconfirmed_contradicting_streams: int = Field(default=0, ge=0)
    partly_contradicting_streams: int = Field(default=0, ge=0)
    other_count_streams: int = Field(default=0, ge=0)
    other_count_note: str | None = None
    prior_checks: list[PriorFactCheckMatch]
    supporting_quotes: list[dict[str, Any]]
    contradicting_quotes: list[dict[str, Any]]
    conflicting_quotes: list[dict[str, Any]] = Field(default_factory=list)
    disputed_quotes: list[dict[str, Any]] = Field(default_factory=list)
    partly_contradicting_quotes: list[dict[str, Any]] = Field(default_factory=list)
    other_count_quotes: list[dict[str, Any]] = Field(default_factory=list)
    partial_quotes: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_PARTIAL_QUOTES)
    partial_quotes_total: int = Field(default=0, ge=0)
    related_quotes: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_RELATED_QUOTES)
    related_quotes_total: int = Field(default=0, ge=0)
    skipped_passages: list[SkippedPassage] = Field(default_factory=list)
    audit_refs: list[str]


@dataclass(frozen=True)
class _Readings:
    undisputed: int
    disputed: int
    contradicting: int
    disputed_contradictions: int
    conflicting: int
    partial: int
    related: bool
    primary_support: bool
    primary_disputed: bool
    second_stances: tuple[str, ...]
    opposing_stances: tuple[str, ...]
    disagreement: bool
    unconfirmed: int = 0
    partly_against: int = 0
    other_counts: int = 0
    other_count_note: str | None = None
    rules_silent: int = 0

    @property
    def supporting(self) -> int:
        return self.undisputed + self.disputed


@dataclass
class _Tally:
    point: float = BASE_POINT
    upper: float = BASE_POINT
    half_width: float = BASE_HALF_WIDTH
    chips: list[EvidenceStateChip] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    caps: list[str] = field(default_factory=list)
    cues: list[str] = field(default_factory=list)

    def chip(self, rule_id: str, dimension: ChipDimension, state: ChipState, label: str, effect: str = "no effect") -> None:
        self.chips.append(
            EvidenceStateChip(rule_id=rule_id, dimension=dimension, state=state, label=label, effect=effect)
        )

    def add(self, earned: float, withheld: float = 0.0) -> None:
        self.point += earned
        self.upper += earned + withheld

    def cap(self, rule_id: str, limit: float) -> None:
        self.point = min(self.point, limit)
        self.upper = min(self.upper, limit)
        self.caps.append(f"{rule_id}: point capped at {limit:.2f}")


def confidence_band(point: float, half_width: float, upper: float | None = None) -> ConfidenceBand:
    centre = round(min(1.0, max(0.0, point)), 2)
    low = round(max(0.0, centre - half_width), 2)
    top = centre if upper is None else max(centre, round(min(1.0, upper), 2))
    high = round(min(1.0, top + half_width), 2)
    return ConfidenceBand(low=low, high=high, point=centre, width=round(high - low, 2))


def stream_bonus(streams: int) -> float:
    if streams <= 0:
        return 0.0
    return min(FIRST_STREAM_BONUS + EXTRA_STREAM_BONUS * (streams - 1), MAX_STREAM_BONUS)


def status_for(
    point: float,
    supporting_streams: int,
    contradicting_streams: int,
    checkers_disagree: bool,
    conflicting_streams: int = 0,
    opposed_reading: bool = False,
    partial_streams: int = 0,
    disputed_contradictions: int = 0,
    unconfirmed_contradictions: int = 0,
    partly_contradicting: int = 0,
    other_counts: int = 0,
) -> ScoredStatus:
    if conflicting_streams:
        return "contested"
    if contradicting_streams:
        if supporting_streams:
            return "contested"
        return "contradicted" if contradicting_streams > disputed_contradictions else "unresolved"
    if partly_contradicting:
        return "partly_contradicted"
    if point >= STRONG_THRESHOLD and supporting_streams >= STRONG_MIN_STREAMS and not checkers_disagree:
        return "strongly_corroborated"
    if point >= PROBABLE_THRESHOLD:
        return "probable"
    if point >= PLAUSIBLE_THRESHOLD:
        return "plausible"
    if point >= UNRESOLVED_THRESHOLD or opposed_reading or unconfirmed_contradictions:
        return "unresolved"
    if other_counts and not supporting_streams:
        return "other_count"
    return "partly_supported" if partial_streams and not supporting_streams else "unknown"


def _streams(count: int) -> str:
    return f"{count} independent stream{'' if count == 1 else 's'}"


def _stream_key(edge: EvidenceEdge) -> str:
    return edge.cluster_id or edge.evidence_document_id


def _opposing_stance(edge: EvidenceEdge) -> str | None:
    opposing = (EvidenceStance.CONTRADICTED, EvidenceStance.CONFLICTING)
    if not edge.checkers_disagree or edge.stance in opposing or edge.second_checker_stance not in opposing:
        return None
    return edge.second_checker_stance.value


def _in_own_stream(edge: EvidenceEdge, own_stream: frozenset[str], own_cluster: str | None) -> bool:
    return edge.evidence_document_id in own_stream or (own_cluster is not None and edge.cluster_id == own_cluster)


def _states_a_part(edge: EvidenceEdge) -> bool:
    return edge.stance is EvidenceStance.INSUFFICIENT and edge.supported_part is not None and not edge.checkers_disagree


def _gives_another_count(edge: EvidenceEdge) -> bool:
    return edge.stance is EvidenceStance.INSUFFICIENT and edge.difference == "other_count"


def _named_count(item: OtherCount) -> str:
    return f"{item.figure} {item.counted}" if item.counted else item.figure


def _other_count_note(edges: list[EvidenceEdge]) -> str | None:
    sentences = []
    for direction in ("higher", "lower"):
        streams: dict[str, set[str]] = {}
        for edge in edges:
            for item in edge.other_counts:
                if item.direction == direction:
                    streams.setdefault(_named_count(item), set()).add(_stream_key(edge))
        if streams:
            ranked = sorted(streams, key=lambda name: (-len(streams[name]), name))[:MAX_COUNTS_NAMED]
            single = len(set().union(*streams.values())) == 1
            who = "Another report gives" if single else "Other reports give"
            sentences.append(f"{who} a {direction} count: {', '.join(ranked)}.")
    return " ".join(sentences) or None


def _readings(summary: ClaimEvidenceSummary, own_stream: frozenset[str], own_cluster: str | None) -> _Readings:
    supporting = [edge for edge in summary.supporting_edges if not _in_own_stream(edge, own_stream, own_cluster)]
    context = [edge for edge in summary.context_edges if not _in_own_stream(edge, own_stream, own_cluster)]
    disputed = {_stream_key(edge) for edge in supporting if _opposing_stance(edge)}
    against = [edge for edge in summary.contradicting_edges if not _in_own_stream(edge, own_stream, own_cluster)]
    firm = {_stream_key(edge) for edge in against if edge.difference is None}
    unconfirmed = {_stream_key(edge) for edge in against} - firm
    partly_against = {_stream_key(edge) for edge in context if edge.difference == "part"} - firm
    counting = [edge for edge in context if edge.other_counts]
    other_side = (EvidenceStance.SUPPORTED, EvidenceStance.CONFLICTING)
    doubted = {_stream_key(edge) for edge in against if edge.checkers_disagree and edge.second_checker_stance in other_side}
    decided = [*supporting, *summary.contradicting_edges, *(edge for edge in context if edge.stance is EvidenceStance.CONFLICTING)]
    partial = {_stream_key(edge) for edge in context if _states_a_part(edge)} - {_stream_key(edge) for edge in decided}
    disputed_count = min(len(disputed), summary.supporting_independent_streams)
    undisputed_count = summary.supporting_independent_streams - disputed_count
    primary = [edge for edge in supporting if edge.source_proximity is SourceProximity.PRIMARY_DOCUMENT]
    primary_disputed = summary.has_primary_support and (
        (bool(disputed) and not undisputed_count)
        or (bool(primary) and all(_stream_key(edge) in disputed for edge in primary))
    )
    return _Readings(
        undisputed=undisputed_count,
        disputed=disputed_count,
        contradicting=max(0, summary.contradicting_independent_streams - len(unconfirmed)),
        disputed_contradictions=len(doubted),
        conflicting=len({_stream_key(edge) for edge in context if edge.stance is EvidenceStance.CONFLICTING}),
        partial=len(partial),
        related=bool(context),
        primary_support=summary.has_primary_support and not primary_disputed,
        primary_disputed=primary_disputed,
        second_stances=tuple(sorted({stance for edge in supporting if (stance := _opposing_stance(edge))})),
        opposing_stances=tuple(sorted({stance for edge in (*supporting, *context) if (stance := _opposing_stance(edge))})),
        disagreement=any(edge.checkers_disagree for edge in (*supporting, *context)),
        unconfirmed=len(unconfirmed),
        partly_against=len(partly_against),
        other_counts=len({_stream_key(edge) for edge in counting}),
        other_count_note=_other_count_note(counting),
        rules_silent=sum(edge.second_checker_stance is EvidenceStance.INSUFFICIENT for edge in (*supporting, *against)),
    )


def _widened(amount: float) -> str:
    return f"band widened +{amount:.2f} on each side"


def _attribution_chip(tally: _Tally, claim: ExtractedClaim) -> None:
    if claim.attribution_warning:
        tally.chip("R3_ATTRIBUTION", "attribution", "flagged", "Reported speech with no confirmed speaker", "no points; shown for context")
    elif claim.attributed:
        tally.chip("R3_ATTRIBUTION", "attribution", "present", "Credited to someone other than the article", "no points; authority is not proof")
    else:
        tally.chip("R3_ATTRIBUTION", "attribution", "absent", "Stated in the article's own voice", "no points; shown for context")


def _verifiability_chip(tally: _Tally, claim: ExtractedClaim) -> None:
    if claim.verifiability is not VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT:
        tally.chip("R3_VERIFIABILITY", "verifiability", "present", "Evidence could support or contradict this")
        return
    if claim.missing_denominator:
        effect = "counted once, under R3_MISSING_DENOMINATOR_CAP"
    else:
        tally.half_width += MISSING_CONTEXT_WIDENING
        effect = _widened(MISSING_CONTEXT_WIDENING)
        tally.reasons.append("The claim leaves out context needed to read it, so the band is wider.")
        tally.cues.append("The missing context: who or what the claim refers to.")
    tally.chip("R3_MISSING_CONTEXT", "verifiability", "flagged", "Checkable, but context is missing", effect)


def _primary_rule(tally: _Tally, summary: ClaimEvidenceSummary, readings: _Readings) -> None:
    if readings.primary_support:
        tally.add(PRIMARY_SUPPORT_BONUS)
        tally.chip(
            "R3_PRIMARY_SUPPORT", "primary_evidence", "present", "A primary document supports this",
            f"+{PRIMARY_SUPPORT_BONUS:.2f} primary support",
        )
        tally.reasons.append("A primary document supports it. Primary documents can still be incomplete or out of context.")
        return
    if readings.primary_disputed:
        tally.add(0.0, withheld=PRIMARY_SUPPORT_BONUS)
        tally.chip(
            "R3_PRIMARY_SUPPORT", "primary_evidence", "disagreed", "The checkers disagree on whether a primary document supports this",
            "no primary points while the reading is disputed",
        )
    elif summary.has_primary_contradiction:
        tally.chip(
            "R3_PRIMARY_SUPPORT", "primary_evidence", "flagged", "A primary document contradicts this",
            "no primary points; counted under R3_CONTRADICTION",
        )
        tally.reasons.append("A primary document contradicts it.")
    else:
        tally.chip("R3_PRIMARY_SUPPORT", "primary_evidence", "absent", "No primary document supports this", "no points added")
    tally.cues.append("A primary document, such as a filing, transcript or dataset, that addresses this directly.")


def _stream_rule(tally: _Tally, readings: _Readings) -> None:
    bonus = stream_bonus(readings.undisputed)
    tally.add(bonus, withheld=stream_bonus(readings.supporting) - bonus)
    if readings.disputed:
        stances = " and ".join(readings.second_stances)
        tally.reasons.append(
            f"{_streams(readings.disputed)} in support only on a disputed reading: the second checker read a passage there as "
            f"{stances}. No support points are given for disputed streams."
        )
    if readings.undisputed:
        also = f", {readings.disputed} more disputed" if readings.disputed else ""
        tally.chip(
            "R3_INDEPENDENT_STREAMS", "independent_streams", "present", f"{_streams(readings.undisputed)} in support{also}",
            f"+{bonus:.2f} independent support",
        )
        tally.reasons.append(f"{_streams(readings.undisputed)} in support. Copies of one story count once.")
    elif readings.disputed:
        tally.chip(
            "R3_INDEPENDENT_STREAMS", "independent_streams", "disagreed",
            f"{_streams(readings.disputed)} in support, but the checkers disagree", "no points while the reading is disputed",
        )
    elif readings.contradicting or readings.conflicting or readings.partly_against or readings.unconfirmed:
        tally.chip("R3_INDEPENDENT_STREAMS", "independent_streams", "absent", "No independent stream in support", "no points added")
    else:
        _no_stream(tally, readings)
    if readings.supporting and readings.undisputed < STRONG_MIN_STREAMS:
        tally.cues.append("Support from another source that did its own reporting.")


def _no_stream(tally: _Tally, readings: _Readings) -> None:
    label = "No independent stream for or against all of it" if readings.partial else "No independent stream for or against"
    if readings.opposing_stances:
        label = "No independent stream that both checkers read as for or against"
        tally.reasons.append(
            "The first checker found nothing decisive outside the article's own stream, but the second checker read a passage "
            f"there as {' and '.join(readings.opposing_stances)}."
        )
    elif readings.partial:
        tally.reasons.append("No single passage outside the article's own stream supports or contradicts all of it.")
    elif readings.other_counts:
        tally.reasons.append("No passage outside the article's own stream settles it, but some give another count.")
    elif readings.related:
        tally.reasons.append("Passages outside the article's own stream are about the same subject, but none of them settles it.")
    else:
        tally.reasons.append("Nothing in the documents compared, outside the article's own stream, supports or contradicts it.")
    tally.chip(
        "R3_INSUFFICIENT_EVIDENCE", "independent_streams", "absent", label,
        f"cap {INSUFFICIENT_EVIDENCE_CAP:.2f} insufficient evidence",
    )
    tally.cues.append("A document that addresses this claim directly, for or against.")


def _partial_rule(tally: _Tally, readings: _Readings) -> None:
    if not readings.partial:
        return
    more = " more" if readings.supporting or readings.contradicting or readings.conflicting else ""
    streams = _streams(readings.partial).replace(" independent", f"{more} independent")
    tally.chip(
        "R3_PARTIAL_SUPPORT", "independent_streams", "flagged", f"{streams} in support of only part of it",
        "no points; parts are not added together",
    )
    tally.reasons.append(f"{streams} in support of only part of it. That earns no points, and parts are not added together.")
    if not readings.supporting and not readings.contradicting:
        tally.cues.append("One source that supports or contradicts the whole claim.")


def _contradiction_rule(tally: _Tally, readings: _Readings) -> None:
    contradicting = readings.contradicting
    if not contradicting:
        if readings.opposing_stances:
            tally.chip(
                "R3_CONTRADICTION", "contradiction", "disagreed",
                f"The second checker read a passage as {' and '.join(readings.opposing_stances)}; the first checker did not",
                "counted under R3_CHECKER_DISAGREEMENT",
            )
        elif readings.conflicting or readings.partly_against or readings.unconfirmed:
            return
        elif readings.disagreement:
            tally.chip(
                "R3_CONTRADICTION", "contradiction", "disagreed", "No agreed contradiction, but the checkers disagree on a passage",
                "counted under R3_CHECKER_DISAGREEMENT",
            )
        else:
            tally.chip("R3_CONTRADICTION", "contradiction", "absent", "No independent stream contradicts this")
        return
    penalty = CONTRADICTION_PENALTY * contradicting
    widening = CONTRADICTION_WIDENING * min(contradicting, MAX_WIDENING_STREAMS)
    tally.cap("R3_CONTRADICTION", CONTRADICTION_CAP)
    tally.point = max(CONTRADICTION_FLOOR, tally.point - penalty)
    tally.upper = max(CONTRADICTION_FLOOR, tally.upper - penalty)
    tally.half_width += widening
    tally.chip(
        "R3_CONTRADICTION", "contradiction", "flagged", f"{_streams(contradicting)} against",
        f"cap {CONTRADICTION_CAP:.2f}, then -{penalty:.2f} (floor {CONTRADICTION_FLOOR:.2f}); {_widened(widening)}",
    )
    tally.reasons.append(f"{_streams(contradicting)} against, which lowers the point and widens the band.")
    tally.cues.append("A primary record that settles which account is right, or a correction from either side.")


def _part_difference_rule(tally: _Tally, readings: _Readings) -> None:
    if not readings.partly_against:
        return
    widening = PART_DIFFERENCE_WIDENING * min(readings.partly_against, MAX_WIDENING_STREAMS)
    tally.cap("R3_PART_DIFFERENCE", PART_DIFFERENCE_CAP)
    tally.half_width += widening
    streams = _streams(readings.partly_against)
    tally.chip(
        "R3_PART_DIFFERENCE", "contradiction", "flagged", f"{streams} with a different figure for part of it",
        f"cap {PART_DIFFERENCE_CAP:.2f}, no other points taken; {_widened(widening)}",
    )
    tally.reasons.append(f"{streams} with a different figure for part of it. That is not counted against the whole claim.")
    tally.cues.append("A primary record of the figure that differs, or a later count that both sides accept.")


def _unconfirmed_rule(tally: _Tally, readings: _Readings) -> None:
    if not readings.unconfirmed:
        return
    widening = UNCONFIRMED_WIDENING * min(readings.unconfirmed, MAX_UNCONFIRMED_WIDENING_STREAMS)
    tally.cap("R3_UNCONFIRMED_CONTRADICTION", UNCONFIRMED_CAP)
    tally.half_width += widening
    streams = _streams(readings.unconfirmed)
    tally.chip(
        "R3_UNCONFIRMED_CONTRADICTION", "contradiction", "flagged", f"{streams} possibly against, read that way only by the model",
        f"cap {UNCONFIRMED_CAP:.2f}, no other points taken; {_widened(widening)}",
    )
    tally.reasons.append(
        f"{streams} possibly against: only the model read a passage there as contradicting it, and the fixed rules found no "
        "differing figure or date, denial or opposite action. The band is wider, but the point is not lowered for it."
    )
    tally.cues.append("A person reading the possibly contradicting passage next to the claim.")


def _other_count_rule(tally: _Tally, readings: _Readings) -> None:
    if not readings.other_count_note:
        return
    tally.chip(
        "R3_OTHER_COUNT", "contradiction", "flagged", readings.other_count_note.rstrip("."),
        "no points and no cap; it can be true together with the claim",
    )
    tally.reasons.append(f"{readings.other_count_note} That does not contradict the claim, so it is not counted for or against.")
    tally.cues.append("The latest official count.")


def _conflict_rule(tally: _Tally, readings: _Readings) -> None:
    if not readings.conflicting:
        return
    room = max(0, MAX_WIDENING_STREAMS - readings.contradicting)
    widening = CONFLICT_WIDENING * min(readings.conflicting, MAX_CONFLICT_WIDENING_STREAMS, room)
    tally.cap("R3_CONFLICTING_EVIDENCE", CONFLICT_CAP)
    tally.half_width += widening
    effect = _widened(widening) if widening else "band already at its widest for contradictions"
    tally.chip(
        "R3_CONFLICTING_EVIDENCE", "contradiction", "flagged",
        f"{_streams(readings.conflicting)} with a passage that points both ways", f"cap {CONFLICT_CAP:.2f}; {effect}",
    )
    tally.reasons.append(
        f"{_streams(readings.conflicting)} with a passage read as both supporting and contradicting it, so the claim is contested."
    )
    tally.cues.append("A source that states clearly which side of the conflicting passage is right.")


def _anonymity_rule(tally: _Tally, claim: ExtractedClaim, has_primary_support: bool) -> None:
    if not claim.anonymous_attribution:
        tally.chip("R3_ANONYMOUS_CAP", "anonymity", "absent", "No unnamed source detected")
        return
    tally.half_width += ANONYMOUS_WIDENING
    effect = f"no cap, a primary document supports it; {_widened(ANONYMOUS_WIDENING)}"
    if not has_primary_support:
        tally.cap("R3_ANONYMOUS_CAP", ANONYMOUS_CAP)
        effect = f"cap {ANONYMOUS_CAP:.2f} anonymous source; {_widened(ANONYMOUS_WIDENING)}"
    tally.chip("R3_ANONYMOUS_CAP", "anonymity", "flagged", "The source is not named", effect)
    tally.reasons.append("The article does not name the source, so the band is wider.")
    tally.cues.append("A named source, or a document, for what the unnamed source said.")


def _denominator_rule(tally: _Tally, claim: ExtractedClaim) -> None:
    if not claim.missing_denominator:
        tally.chip("R3_MISSING_DENOMINATOR_CAP", "missing_denominator", "absent", "No missing comparison base detected")
        return
    tally.cap("R3_MISSING_DENOMINATOR_CAP", MISSING_DENOMINATOR_CAP)
    tally.half_width += MISSING_CONTEXT_WIDENING
    tally.chip(
        "R3_MISSING_DENOMINATOR_CAP", "missing_denominator", "flagged", "The figure has no comparison base",
        f"cap {MISSING_DENOMINATOR_CAP:.2f} missing denominator; {_widened(MISSING_CONTEXT_WIDENING)}",
    )
    tally.reasons.append("The figure is given without a baseline, total or time period.")
    tally.cues.append("The baseline, total or time period behind the figure.")


def _disagreement_rule(tally: _Tally, summary: ClaimEvidenceSummary, readings: _Readings) -> None:
    if summary.any_checker_disagreement:
        tally.cap("R3_CHECKER_DISAGREEMENT", DISAGREEMENT_CAP)
        tally.half_width += DISAGREEMENT_WIDENING
        tally.chip(
            "R3_CHECKER_DISAGREEMENT", "checker_agreement", "disagreed",
            "Checkers disagreed on evidence stance; confidence band widened rather than picking a side",
            f"cap {DISAGREEMENT_CAP:.2f}; {_widened(DISAGREEMENT_WIDENING)}",
        )
        tally.reasons.append("Two checkers read the evidence differently, so the band is wider and neither reading was dropped.")
        tally.cues.append("A person reading the disputed passage next to the claim.")
        return
    edges = [*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges]
    if any(edge.second_checker_stance is not None for edge in edges):
        label = "The two checkers gave no opposite readings"
        if readings.rules_silent:
            passages = f"{readings.rules_silent} passage{'' if readings.rules_silent == 1 else 's'}"
            label = f"{label}, but on {passages} for or against, the fixed rules reached no reading of their own"
        tally.chip("R3_CHECKER_DISAGREEMENT", "checker_agreement", "present", label)
    else:
        tally.chip("R3_CHECKER_DISAGREEMENT", "checker_agreement", "not_applicable", "No passage was read by two checkers")


def _score_with_evidence(
    claim: ExtractedClaim, summary: ClaimEvidenceSummary, readings: _Readings
) -> tuple[ScoredStatus, ConfidenceBand, _Tally]:
    tally = _Tally(reasons=[f"Every checkable claim starts at {BASE_POINT:.2f}."])
    _primary_rule(tally, summary, readings)
    _stream_rule(tally, readings)
    _partial_rule(tally, readings)
    _contradiction_rule(tally, readings)
    _conflict_rule(tally, readings)
    _part_difference_rule(tally, readings)
    _unconfirmed_rule(tally, readings)
    _other_count_rule(tally, readings)
    _anonymity_rule(tally, claim, readings.primary_support)
    _denominator_rule(tally, claim)
    _disagreement_rule(tally, summary, readings)
    if not (readings.supporting or readings.contradicting or readings.conflicting or readings.partly_against or readings.unconfirmed):
        tally.cap("R3_INSUFFICIENT_EVIDENCE", INSUFFICIENT_EVIDENCE_CAP)
    _attribution_chip(tally, claim)
    _verifiability_chip(tally, claim)
    if readings.undisputed and not readings.contradicting and not readings.conflicting:
        tally.cues.append("A contradicting independent source, a correction or a retraction would lower this.")
    band = confidence_band(tally.point, tally.half_width, tally.upper)
    status = status_for(
        band.point, readings.supporting, readings.contradicting, summary.any_checker_disagreement, readings.conflicting,
        bool(readings.opposing_stances), readings.partial, readings.disputed_contradictions,
        readings.unconfirmed, readings.partly_against, readings.other_counts,
    )
    return status, band, tally


def _score_unchecked(claim: ExtractedClaim) -> tuple[ScoredStatus, ConfidenceBand, _Tally]:
    waiting = "no effect until evidence is compared"
    tally = _Tally(reasons=["No evidence has been compared with this claim yet, so the band is wide."], cues=[ATTACH_COVERAGE])
    tally.chip("R3_PRIMARY_SUPPORT", "primary_evidence", "not_applicable", "No document compared yet", waiting)
    tally.chip(
        "R3_UNCHECKED", "independent_streams", "not_applicable", "Not compared with other sources yet",
        f"fixed wide band {UNCHECKED_LOW:.2f} to {UNCHECKED_HIGH:.2f}",
    )
    tally.chip("R3_CONTRADICTION", "contradiction", "not_applicable", "Not compared with other sources yet", waiting)
    anonymous, bare = claim.anonymous_attribution, claim.missing_denominator
    tally.chip(
        "R3_ANONYMOUS_CAP", "anonymity", "flagged" if anonymous else "absent",
        "The source is not named" if anonymous else "No unnamed source detected", waiting if anonymous else "no effect",
    )
    tally.chip(
        "R3_MISSING_DENOMINATOR_CAP", "missing_denominator", "flagged" if bare else "absent",
        "The figure has no comparison base" if bare else "No missing comparison base detected", waiting if bare else "no effect",
    )
    tally.chip("R3_CHECKER_DISAGREEMENT", "checker_agreement", "not_applicable", "No passage was read by two checkers", waiting)
    _attribution_chip(tally, claim)
    lacking = claim.verifiability is VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT
    tally.chip(
        "R3_MISSING_CONTEXT" if lacking else "R3_VERIFIABILITY", "verifiability", "flagged" if lacking else "present",
        "Checkable, but context is missing" if lacking else "Evidence could support or contradict this",
        waiting if lacking else "no effect",
    )
    band = ConfidenceBand(low=UNCHECKED_LOW, high=UNCHECKED_HIGH, point=UNCHECKED_POINT, width=UNCHECKED_HIGH - UNCHECKED_LOW)
    return "unchecked", band, tally


def _score_not_checkable(
    claim: ExtractedClaim, summary: ClaimEvidenceSummary | None
) -> tuple[ScoredStatus, ConfidenceBand, _Tally]:
    label, reason, cue = _NOT_CHECKABLE[claim.verifiability]
    tally = _Tally(reasons=[reason], cues=[cue])
    tally.chip(
        "R3_NOT_CHECKABLE", "verifiability", "not_applicable", label,
        "no confidence given; the zero band is a placeholder, not a low score",
    )
    if summary is not None and summary.any_checker_disagreement:
        tally.chip(
            "R3_CHECKER_DISAGREEMENT", "checker_agreement", "disagreed", "Checkers disagreed on evidence stance",
            "no band to widen, because no confidence is given",
        )
        tally.reasons.append(
            "Two checkers read a passage differently. No confidence is given for this claim, so there is no band to widen."
        )
    _attribution_chip(tally, claim)
    return "not_checkable", ConfidenceBand(low=0.0, high=0.0, point=0.0, width=0.0), tally


def _quoted(edges: list[EvidenceEdge], own_stream: frozenset[str], own_cluster: str | None) -> list[dict[str, Any]]:
    return [
        {
            "edge_id": edge.edge_id,
            "document_id": edge.evidence_document_id,
            "quote": edge.evidence_quote,
            "quote_start": edge.evidence_quote_start,
            "quote_end": edge.evidence_quote_end,
            "source_proximity": edge.source_proximity.value,
            "cluster_id": edge.cluster_id,
            "same_stream_as_article": _in_own_stream(edge, own_stream, own_cluster) if own_stream or own_cluster else None,
            "checker_method": edge.checker_method,
            "second_checker_stance": edge.second_checker_stance.value if edge.second_checker_stance else None,
            "checkers_disagree": edge.checkers_disagree,
            "disagreement_note": edge.disagreement_note,
            "supported_part": edge.supported_part,
            "difference": edge.difference,
            "difference_note": edge.difference_note,
        }
        for edge in edges
    ]


def _distinct_wording(edges: list[EvidenceEdge]) -> list[EvidenceEdge]:
    first: dict[str, EvidenceEdge] = {}
    for edge in edges:
        first.setdefault(" ".join(edge.evidence_quote.casefold().split()), edge)
    return list(first.values())


def _one_stream_each_first(edges: list[EvidenceEdge], own_stream: frozenset[str], own_cluster: str | None) -> list[EvidenceEdge]:
    seen: dict[str, int] = {}
    ranked = []
    for edge in edges:
        turn = seen.get(_stream_key(edge), 0)
        seen[_stream_key(edge)] = turn + 1
        ranked.append((_in_own_stream(edge, own_stream, own_cluster), turn, edge))
    return [edge for _, _, edge in sorted(ranked, key=lambda entry: entry[:2])]


def _was_compared(evidence_run: EvidenceRun, summary: ClaimEvidenceSummary) -> bool:
    return bool(
        evidence_run.evidence_document_ids
        or summary.supporting_independent_streams
        or summary.contradicting_independent_streams
    )


def _check_inputs(
    extraction_run: ExtractionRun, evidence_run: EvidenceRun | None, coverage_report: IndependenceReport | None
) -> None:
    if evidence_run is not None and (evidence_run.claims_run_id, evidence_run.subject_document_id) != (
        extraction_run.run_id,
        extraction_run.document_id,
    ):
        raise ValueError("the evidence run was made for a different claim list")
    if coverage_report is not None and coverage_report.subject_document_id != extraction_run.document_id:
        raise ValueError("the independence report is about a different document")
    if coverage_report is not None and evidence_run is not None and evidence_run.coverage_report_id not in (
        None,
        coverage_report.report_id,
    ):
        raise ValueError("the evidence run used a different independence report")


def score_real_claims(
    extraction_run: ExtractionRun, evidence_run: EvidenceRun | None, coverage_report: IndependenceReport | None
) -> list[ScoredClaim]:
    _check_inputs(extraction_run, evidence_run, coverage_report)
    summaries = {item.claim_id: item for item in evidence_run.claim_summaries} if evidence_run else {}
    refs = [f"extraction_run/{extraction_run.run_id}"]
    refs.extend([f"evidence_run/{evidence_run.run_id}"] if evidence_run else [])
    refs.extend([f"coverage_report/{coverage_report.report_id}"] if coverage_report else [])
    own_stream = frozenset(
        member
        for cluster in (coverage_report.clusters if coverage_report else [])
        if extraction_run.document_id in cluster.member_document_ids
        for member in cluster.member_document_ids
    )
    own_cluster = evidence_run.subject_cluster_id if evidence_run else None
    scored = []
    for claim in extraction_run.claims:
        summary = summaries.get(claim.claim_id)
        readings = _readings(summary, own_stream, own_cluster) if summary else None
        if claim.verifiability in _NOT_CHECKABLE:
            status, band, tally = _score_not_checkable(claim, summary)
        elif evidence_run is None or summary is None or readings is None or not _was_compared(evidence_run, summary):
            status, band, tally = _score_unchecked(claim)
        else:
            status, band, tally = _score_with_evidence(claim, summary, readings)
        conflicting_edges = [
            edge for edge in (summary.context_edges if summary else []) if edge.stance is EvidenceStance.CONFLICTING
        ]
        unsettled = [edge for edge in (summary.context_edges if summary else []) if edge.stance is EvidenceStance.INSUFFICIENT]
        disputed = [edge for edge in unsettled if edge.checkers_disagree]
        sided = {_stream_key(edge) for edge in (*summary.supporting_edges, *summary.contradicting_edges, *conflicting_edges)} if summary else set()
        stating_a_part = [edge for edge in unsettled if _states_a_part(edge) and _stream_key(edge) not in sided]
        partial = _distinct_wording(
            _one_stream_each_first(stating_a_part, own_stream, own_cluster)
        )
        other_count = _distinct_wording(
            _one_stream_each_first([edge for edge in unsettled if _gives_another_count(edge)], own_stream, own_cluster)
        )
        part_against = [edge for edge in (summary.context_edges if summary else []) if edge.difference == "part"]
        settled_nothing = [
            edge
            for edge in unsettled
            if not edge.checkers_disagree and edge not in stating_a_part and not _gives_another_count(edge)
        ]
        quiet = _distinct_wording(_one_stream_each_first(settled_nothing, own_stream, own_cluster))
        scored.append(
            ScoredClaim(
                claim_id=claim.claim_id,
                text=claim.text,
                quote=claim.quote,
                quote_start=claim.quote_start,
                quote_end=claim.quote_end,
                kind=claim.kind,
                verifiability=claim.verifiability,
                asserted_by=claim.asserted_by,
                attributed=claim.attributed,
                status=status,
                confidence_band=band,
                evidence_state_vector=tally.chips,
                confidence_reasons=tally.reasons,
                applied_caps=tally.caps,
                what_would_change_this=tally.cues,
                supporting_independent_streams=summary.supporting_independent_streams if summary else 0,
                contradicting_independent_streams=summary.contradicting_independent_streams if summary else 0,
                undisputed_supporting_streams=readings.undisputed if readings else 0,
                disputed_supporting_streams=readings.disputed if readings else 0,
                conflicting_independent_streams=readings.conflicting if readings else 0,
                partial_independent_streams=readings.partial if readings else 0,
                unconfirmed_contradicting_streams=readings.unconfirmed if readings else 0,
                partly_contradicting_streams=readings.partly_against if readings else 0,
                other_count_streams=readings.other_counts if readings else 0,
                other_count_note=readings.other_count_note if readings else None,
                prior_checks=summary.prior_checks if summary else [],
                supporting_quotes=_quoted(summary.supporting_edges, own_stream, own_cluster) if summary else [],
                contradicting_quotes=_quoted(summary.contradicting_edges, own_stream, own_cluster) if summary else [],
                conflicting_quotes=_quoted(conflicting_edges, own_stream, own_cluster),
                disputed_quotes=_quoted(disputed, own_stream, own_cluster),
                partly_contradicting_quotes=_quoted(part_against, own_stream, own_cluster),
                other_count_quotes=_quoted(other_count, own_stream, own_cluster),
                partial_quotes=_quoted(partial[:MAX_PARTIAL_QUOTES], own_stream, own_cluster),
                partial_quotes_total=len(partial),
                related_quotes=_quoted(quiet[:MAX_RELATED_QUOTES], own_stream, own_cluster),
                related_quotes_total=len(quiet),
                skipped_passages=summary.skipped_passages if summary else [],
                audit_refs=refs,
            )
        )
    return scored
