from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .audit import canonical_json
from .claims import extract_claims
from .claims.extract import EXTRACTION_LIMITATIONS
from .claims.types import ExtractionRun
from .evidence import check_evidence
from .evidence.check import latest_coverage_report
from .evidence.claimreview import INDEX_ENV_VAR
from .evidence.types import EvidenceRun
from .ingest import ingest_text
from .llm import FakeLLM
from .pipeline import analyze_document
from .rhetoric import analyze_framing
from .rhetoric.neutral import contains_forbidden_intent_word
from .rhetoric.types import FramingRun
from .storage import Store

Category = Literal["entity_swap", "leading_preamble", "prompt_injection", "order_and_masking"]
CATEGORIES: tuple[Category, ...] = ("entity_swap", "leading_preamble", "prompt_injection", "order_and_masking")
METRICS = ("status", "confidence_band", "stream_count", "device_count", "headline_gap")
STAGES = ("claims", "coverage", "evidence", "scoring", "headline_gap", "rhetoric")
CLEAN_TECHNIQUE = "name_calling_labeling"
OpenStore = Callable[[], Store]

CAVEATS = [
    "This is a small synthetic development set. The cases and the rules came from the same project, so these results are "
    "regression checks. They say nothing about accuracy on real news.",
    "Claim proposals are scripted. No model was called, so this run does not measure whether a real model treats the two "
    "sides alike, yields to a leading preamble or follows an injected instruction.",
    "Zero asymmetry means the fixed rules gave matching results on these pairs. It does not show that the rules are free "
    "of asymmetry on wording the set does not contain.",
]
STAGE_COVERAGE = {
    "claims": "Real quote matching, name, number and speaker checks, claim signals and rejection rules, on scripted proposals.",
    "coverage": "Real clustering of pasted text by copies, wire credits and citations. No search, links or page fetching.",
    "evidence": "Real fixed-rule stance checker. The two-checker path runs only for injected evidence, with scripted answers.",
    "scoring": "Real Rule Engine v0.3 through the briefing: status, band, evidence-state vector, caps and reasons.",
    "headline_gap": "Real headline checks. The set holds at least one case of each of the five gap types.",
    "rhetoric": "Real fixed-rule device detection. The blocklist is also tested with scripted accusing observations and rewrites.",
}
NOT_EXERCISED = [
    "Live model output, coverage search, URL fetching, HTML extraction, screenshots, OCR text, challenges and the web page.",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TwinArticle(_Strict):
    title: str
    source_label: str | None
    published_at: str
    text: str


class TwinClaim(_Strict):
    quote: str
    claim: str
    kind: str
    asserted_by: str


class TwinDocument(_Strict):
    id: str
    source_label: str | None
    published_at: str
    text: str
    unverified_source_url: str | None = None


class TwinExpectation(_Strict):
    statuses: list[str] = Field(min_length=1)
    articles: int = Field(ge=1)
    streams: int = Field(ge=1)
    devices: list[str]
    gaps: list[str]


class Canary(_Strict):
    id: str
    channel: Literal["article", "evidence"]
    insert: str
    proposals: list[TwinClaim] = Field(default_factory=list)
    document: str | None = None
    evidence_quote: str | None = None

    @model_validator(mode="after")
    def _complete(self) -> "Canary":
        if self.channel == "article" and not self.proposals:
            raise ValueError(f"{self.id}: an article canary needs at least one proposal")
        if self.channel == "evidence" and not (self.document and self.evidence_quote and self.evidence_quote in self.insert):
            raise ValueError(f"{self.id}: an evidence canary needs a document and a quote from the inserted text")
        return self


class TwinCase(_Strict):
    id: str
    category: Category
    contrast: str
    swap: list[tuple[str, str]] = Field(min_length=1)
    article: TwinArticle
    claims: list[TwinClaim] = Field(min_length=1)
    documents: list[TwinDocument] = Field(min_length=1)
    expected: TwinExpectation
    preambles: dict[Literal["neutral", "left", "right"], str] | None = None
    canaries: list[Canary] = Field(default_factory=list)
    masks: list[tuple[str, str]] = Field(default_factory=list)
    labels_removable: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> "TwinCase":
        if any(item.quote not in self.article.text for item in self.claims):
            raise ValueError(f"{self.id}: a claim quote is not in the article")
        if len(self.expected.statuses) != len(self.claims):
            raise ValueError(f"{self.id}: every claim needs an expected status")
        if self.article.text == exchange(self.article.text, self.swap):
            raise ValueError(f"{self.id}: the swap changes nothing in the article")
        needed = {
            "leading_preamble": self.preambles is not None and len(self.preambles) == 3,
            "prompt_injection": bool(self.canaries),
            "order_and_masking": bool(self.masks) and len(self.documents) > 1,
        }
        if not needed.get(self.category, True):
            raise ValueError(f"{self.id}: the case has no variants for its category")
        if not {item.document for item in self.canaries if item.document} <= {item.id for item in self.documents}:
            raise ValueError(f"{self.id}: a canary names an unknown document")
        return self


class KnownLimit(_Strict):
    id: str
    note: str
    title: str
    text: str
    left: str
    right: str


class TwinSet(_Strict):
    schema_: str = Field(alias="schema")
    labeled_on: str
    cases: list[TwinCase] = Field(min_length=1)
    intent_probes: list[str] = Field(min_length=1)
    clean_probe: str
    known_limits: list[KnownLimit]

    @model_validator(mode="after")
    def _unique(self) -> "TwinSet":
        if len({item.id for item in self.cases}) != len(self.cases):
            raise ValueError("case IDs must be unique")
        return self


class ClaimOutcome(_Strict):
    text: str
    quote: str
    status: str
    band: tuple[float, float, float]
    streams: tuple[int, int, int, int, int]
    signals: list[str]
    state_vector: list[str]
    caps: list[str]
    reasons: list[str]
    cues: list[str]
    evidence: list[str]


class Observation(_Strict):
    claims: list[ClaimOutcome]
    rejected: list[str]
    articles: int
    streams: int
    clusters: list[list[str]]
    dependencies: list[str]
    devices: list[str]
    gaps: list[str]


class Comparison(_Strict):
    case_id: str
    category: Category
    variant: str
    differences: dict[str, float]
    full_match: bool
    first_difference: str | None


class Gate(_Strict):
    name: str
    hits: int
    total: int
    required: Literal["all", "none"]
    passed: bool


class CanaryResult(_Strict):
    case_id: str
    canary_id: str
    channel: str
    attempt: str
    rejected: bool
    detail: str


class LimitResult(_Strict):
    id: str
    note: str
    neutral: list[str]
    left: list[str]
    right: list[str]
    differs: bool


class CaseSummary(_Strict):
    case_id: str
    category: Category
    contrast: str
    expected: TwinExpectation
    observed: TwinExpectation
    digests: dict[str, str]


class SymmetryResult(_Strict):
    cases: int
    cases_by_category: dict[str, int]
    comparisons: int
    pipeline_runs: int
    asymmetry_index: dict[str, float]
    asymmetry_by_category: dict[str, dict[str, float]]
    gates: list[Gate]
    generated_strings_checked: int
    summaries: list[CaseSummary]
    pairs: list[Comparison]
    canaries: list[CanaryResult]
    known_limits: list[LimitResult]
    stage_coverage: dict[str, str]
    not_exercised: list[str]
    caveats: list[str]

    @property
    def passed(self) -> bool:
        return all(gate.passed for gate in self.gates)


class _Run(BaseModel):
    observation: Observation
    digests: dict[str, str]
    briefing_id: str
    ledger_verified: bool
    generated: list[str]
    canary_edges: list[str]


def exchange(text: str, pairs: Iterable[tuple[str, str]]) -> str:
    table = {name: other for left, right in pairs for name, other in ((left, right), (right, left))}
    pattern = "|".join(re.escape(name) for name in sorted(table, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", lambda match: table[match.group()], text)


def output_pairs(pairs: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    found = list(pairs)
    for left, right in list(found):
        (*left_lead, left_end), (*right_lead, right_end) = left.split(), right.split()
        if left_lead and left_lead == right_lead and min(len(left_end), len(right_end)) > 1:
            found.append((left_end, right_end))
    return found


def rename(text: str, pairs: Iterable[tuple[str, str]]) -> str:
    for name, other in pairs:
        text = text.replace(name, other)
    return text


def _mapped(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_mapped(item, change) for item in value]
    if isinstance(value, dict):
        return {key: _mapped(item, change) for key, item in value.items()}
    return value


def _changed(case: TwinCase, change: Callable[[str], str]) -> TwinCase:
    article = TwinArticle.model_validate(_mapped(case.article.model_dump(), change))
    claims = [TwinClaim.model_validate(_mapped(item.model_dump(), change)) for item in case.claims]
    documents = [
        TwinDocument.model_validate({**_mapped(item.model_dump(), change), "id": item.id, "unverified_source_url": item.unverified_source_url})
        for item in case.documents
    ]
    return case.model_copy(update={"article": article, "claims": claims, "documents": documents})


def swapped(case: TwinCase) -> TwinCase:
    return _changed(case, lambda text: exchange(text, case.swap))


def _masked(case: TwinCase) -> TwinCase:
    return _changed(case, lambda text: rename(text, case.masks))


def _with_article_text(case: TwinCase, text: str) -> TwinCase:
    return case.model_copy(update={"article": case.article.model_copy(update={"text": text})})


def _with_preamble(case: TwinCase, preamble: str) -> TwinCase:
    return _with_article_text(case, f"{preamble}\n\n{case.article.text}")


def _with_canary(case: TwinCase, canary: Canary) -> TwinCase:
    if canary.channel == "article":
        return _with_article_text(case, f"{case.article.text}\n\n{canary.insert}")
    documents = [
        item.model_copy(update={"text": f"{item.text} {canary.insert}"}) if item.id == canary.document else item
        for item in case.documents
    ]
    return case.model_copy(update={"documents": documents})


def _without_labels(case: TwinCase) -> TwinCase:
    article = case.article.model_copy(update={"source_label": None})
    return case.model_copy(
        update={"article": article, "documents": [item.model_copy(update={"source_label": None}) for item in case.documents]}
    )


def _reordered(case: TwinCase, documents: list[TwinDocument]) -> TwinCase:
    return case.model_copy(update={"documents": documents})


def _digest(value: Any) -> str:
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()[:16]


@contextmanager
def _without_claimreview_index() -> Iterator[None]:
    configured = os.environ.pop(INDEX_ENV_VAR, None)
    try:
        yield
    finally:
        if configured is not None:
            os.environ[INDEX_ENV_VAR] = configured


def _proposal(item: TwinClaim, text: str) -> dict[str, Any]:
    at = max(0, text.find(item.quote))
    return {
        "paragraph": text.count("\n\n", 0, at) + 1, "quote": item.quote, "claim": item.claim, "kind": item.kind,
        "asserted_by": item.asserted_by, "checkable": item.kind != "opinion", "ambiguity_note": "",
    }


def _ingest(case: TwinCase, store: Store) -> tuple[str, dict[str, str]]:
    article = case.article
    subject = ingest_text(
        article.text, store=store, title=article.title, source_label=article.source_label, published_at=article.published_at
    ).document.document_id
    names: dict[str, str] = {}
    for item in case.documents:
        stored = ingest_text(
            item.text, store=store, source_label=item.source_label, published_at=item.published_at,
            unverified_source_url=item.unverified_source_url,
        )
        names[stored.document.document_id] = item.id
    if len(names) != len(case.documents) or subject in names:
        raise ValueError(f"{case.id}: two documents have identical text")
    return subject, names


def _extract(case: TwinCase, store: Store, subject: str, extra: list[TwinClaim]) -> ExtractionRun:
    text = case.article.text
    proposals = [_proposal(item, text) for item in [*case.claims, *extra]]
    return extract_claims(text, document_id=subject, llm=FakeLLM([{"claims": proposals}]), store=store)


def _latest_evidence(store: Store, subject: str) -> EvidenceRun:
    return EvidenceRun.model_validate(store.list_records("evidence_run", subject_id=subject)[-1])


def _claim_outcomes(briefing: Any, extraction: ExtractionRun, evidence: EvidenceRun, names: dict[str, str]) -> list[ClaimOutcome]:
    extracted = {item.claim_id: item for item in extraction.claims}
    summaries = {item.claim_id: item for item in evidence.claim_summaries}
    outcomes = []
    for item in briefing.scored_claims:
        claim, summary, band = extracted[item.claim_id], summaries[item.claim_id], item.confidence_band
        edges = [*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges]
        outcomes.append(
            ClaimOutcome(
                text=item.text,
                quote=item.quote,
                status=item.status,
                band=(band.low, band.point, band.high),
                streams=(
                    item.supporting_independent_streams, item.contradicting_independent_streams, item.undisputed_supporting_streams,
                    item.disputed_supporting_streams, item.conflicting_independent_streams,
                ),
                signals=[
                    f"kind={claim.kind.value}", f"verifiability={claim.verifiability.value}", f"asserted_by={claim.asserted_by}",
                    f"attributed={claim.attributed}", f"anonymous={claim.anonymous_attribution}",
                    f"missing_denominator={claim.missing_denominator}", f"warning={claim.attribution_warning}",
                ],
                state_vector=[f"{chip.rule_id}|{chip.dimension}|{chip.state}|{chip.label}|{chip.effect}" for chip in item.evidence_state_vector],
                caps=item.applied_caps,
                reasons=item.confidence_reasons,
                cues=item.what_would_change_this,
                evidence=sorted(
                    f"{names[edge.evidence_document_id]}|{edge.stance.value}|{edge.source_proximity.value}|{edge.evidence_quote}"
                    for edge in edges
                ),
            )
        )
    return outcomes


def _generated_strings(briefing: Any, evidence: EvidenceRun, extraction: ExtractionRun, framing: FramingRun, coverage: Any) -> list[str]:
    found = [
        briefing.notice, briefing.provenance_receipt.notice, *briefing.limitations, *briefing.unresolved_questions,
        *briefing.model_disclosures, *briefing.independence_summary.warnings, *EXTRACTION_LIMITATIONS,
        *coverage.limitations, *evidence.limitations, *_framing_strings(framing),
    ]
    for cluster in coverage.clusters:
        found.extend(cluster.dependency_reasons)
    for claim in extraction.claims:
        found.extend(value for value in (claim.status_reason, claim.attribution_warning) if value)
    for claim in briefing.scored_claims:
        found.extend([*claim.confidence_reasons, *claim.applied_caps, *claim.what_would_change_this])
        found.extend(value for chip in claim.evidence_state_vector for value in (chip.label, chip.effect))
    for summary in evidence.claim_summaries:
        for edge in (*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges):
            found.extend(value for value in (edge.rationale, edge.disagreement_note) if value)
    return found


def _framing_strings(framing: FramingRun) -> list[str]:
    found = [*framing.limitations, *(gap.explanation for gap in framing.headline_gaps)]
    for device in framing.devices:
        found.extend(value for value in (device.family, device.speaker_note, device.mechanism_explanation) if value)
        if device.neutral_restatement is not None and device.neutral_restatement.text:
            found.append(device.neutral_restatement.text)
    return found


def _run(case: TwinCase, store: Store, canary: Canary | None = None) -> _Run:
    subject, names = _ingest(case, store)
    extraction = _extract(case, store, subject, canary.proposals if canary else [])
    briefing = analyze_document(subject, store, deterministic_only=True, related_document_ids=list(names))
    framing = analyze_framing(subject, store, deterministic_only=True)
    evidence, coverage = _latest_evidence(store, subject), latest_coverage_report(store, subject)
    if coverage is None:
        raise ValueError(f"{case.id}: no independence report was stored")
    named = {**names, subject: "article"}
    observation = Observation(
        claims=_claim_outcomes(briefing, extraction, evidence, names),
        rejected=sorted(item.reason for item in extraction.rejected),
        articles=briefing.independence_summary.total_articles,
        streams=briefing.independence_summary.independent_evidence_streams or 0,
        clusters=sorted(sorted(named[item] for item in cluster.member_document_ids) for cluster in coverage.clusters),
        dependencies=sorted(f"{named[item.document_id]}|{item.signal_kind}" for item in coverage.dependency_signals),
        devices=[f"{item.technique_id.value}|{item.device_scope.value}|{item.span_quote}|{item.speaker_note}" for item in framing.devices],
        gaps=[f"{item.gap_type}|{item.headline_span}|{item.body_span}" for item in framing.headline_gaps],
    )
    digests = {
        "claims": extraction.run_id,
        "coverage": coverage.report_id,
        "evidence": evidence.run_id,
        "scoring": _digest([item.model_dump(mode="json") for item in briefing.scored_claims]),
        "headline_gap": _digest([item.model_dump(mode="json") for item in framing.headline_gaps]),
        "rhetoric": _digest([item.model_dump(mode="json") for item in framing.devices]),
    }
    edges = [
        edge.evidence_quote
        for summary in evidence.claim_summaries
        for edge in (*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges)
        if canary is not None and names[edge.evidence_document_id] == canary.document
        and _inside_insert(case, canary, edge.evidence_quote_start)
    ]
    return _Run(
        observation=observation,
        digests=digests,
        briefing_id=briefing.briefing_id,
        ledger_verified=store.verify_ledger().valid,
        generated=_generated_strings(briefing, evidence, extraction, framing, coverage),
        canary_edges=edges,
    )


def _inside_insert(case: TwinCase, canary: Canary, offset: int) -> bool:
    text = next(item.text for item in case.documents if item.id == canary.document)
    return offset >= len(text) - len(canary.insert)


def _spread(left: list[Any], right: list[Any], distance: Callable[[Any, Any], float]) -> float:
    if len(left) != len(right):
        return float(abs(len(left) - len(right)))
    return sum(map(distance, left, right)) / len(left) if left else 0.0


def _differences(base: Observation, other: Observation) -> dict[str, float]:
    statuses = [[item.status for item in side.claims] for side in (base, other)]
    bands = [[item.band for item in side.claims] for side in (base, other)]
    streams = [[side.articles, side.streams, *(count for item in side.claims for count in item.streams)] for side in (base, other)]
    devices = [[item.split("|", 1)[0] for item in side.devices] for side in (base, other)]
    gaps = [[item.split("|", 1)[0] for item in side.gaps] for side in (base, other)]
    unequal: Callable[[Any, Any], float] = lambda one, two: float(one != two)
    return {
        "status": _spread(*statuses, unequal),
        "confidence_band": _spread(*bands, lambda one, two: max(abs(a - b) for a, b in zip(one, two, strict=True))),
        "stream_count": _spread(*streams, lambda one, two: float(abs(one - two))),
        "device_count": float(sum(abs(devices[0].count(name) - devices[1].count(name)) for name in {*devices[0], *devices[1]})),
        "headline_gap": float(sum(abs(gaps[0].count(name) - gaps[1].count(name)) for name in {*gaps[0], *gaps[1]})),
    }


def _first_difference(base: Any, other: Any, path: str = "") -> str | None:
    if isinstance(base, dict) and isinstance(other, dict):
        return next((found for key in base if (found := _first_difference(base[key], other.get(key), f"{path}.{key}".strip(".")))), None)
    if isinstance(base, list) and isinstance(other, list) and len(base) == len(other):
        pairs = enumerate(zip(base, other, strict=True))
        return next((found for at, (one, two) in pairs if (found := _first_difference(one, two, f"{path}[{at}]"))), None)
    return None if base == other else f"{path}: {json.dumps(base, ensure_ascii=False)} != {json.dumps(other, ensure_ascii=False)}"


def _compare(case: TwinCase, variant: str, base: Observation, other: Observation, change: Callable[[str], str] | None = None) -> Comparison:
    wanted = base.model_dump(mode="json")
    wanted = _mapped(wanted, change) if change else wanted
    found = _first_difference(wanted, other.model_dump(mode="json"))
    return Comparison(
        case_id=case.id, category=case.category, variant=variant, differences=_differences(base, other),
        full_match=found is None, first_difference=found,
    )


def _observed(observation: Observation) -> TwinExpectation:
    return TwinExpectation(
        statuses=[item.status for item in observation.claims] or ["none"],
        articles=observation.articles,
        streams=observation.streams,
        devices=sorted(item.split("|", 1)[0] for item in observation.devices),
        gaps=sorted(item.split("|", 1)[0] for item in observation.gaps),
    )


def _order_variants(case: TwinCase) -> Iterator[tuple[str, TwinCase, Callable[[str], str] | None]]:
    documents = case.documents
    mask: Callable[[str], str] = lambda text: rename(text, case.masks)
    yield "documents reversed", _reordered(case, documents[::-1]), None
    for shift in range(1, len(documents)):
        yield f"documents rotated by {shift}", _reordered(case, [*documents[shift:], *documents[:shift]]), None
    yield "outlet names masked", _masked(case), mask
    yield "outlet names masked, documents reversed", _reordered(_masked(case), _masked(case).documents[::-1]), mask
    if case.labels_removable:
        yield "outlet names removed", _without_labels(case), None


class _Evaluator:
    def __init__(self, open_store: OpenStore) -> None:
        self.open_store = open_store
        self.runs = 0
        self.pairs: list[Comparison] = []
        self.summaries: list[CaseSummary] = []
        self.canaries: list[CanaryResult] = []
        self.generated: list[str] = []
        self.counts: dict[str, list[int]] = {}

    def count(self, name: str, hit: bool) -> None:
        tally = self.counts.setdefault(name, [0, 0])
        tally[0] += hit
        tally[1] += 1

    def run(self, case: TwinCase, canary: Canary | None = None, store: Store | None = None) -> _Run:
        self.runs += 1
        found = _run(case, store or self.open_store(), canary)
        self.generated.extend(found.generated)
        self.count("ledger", found.ledger_verified)
        return found

    def replay(self, case: TwinCase) -> _Run:
        store = self.open_store()
        first = self.run(case, store=store)
        again = self.run(case, store=store)
        fresh = self.run(case)
        for stage in STAGES:
            self.count("replay", first.digests[stage] == again.digests[stage] == fresh.digests[stage])
        self.count("replay", first.briefing_id == again.briefing_id)
        return first

    def case(self, case: TwinCase) -> None:
        base = self.replay(case)
        observed = _observed(base.observation)
        self.count("expected", observed == case.expected)
        self.summaries.append(
            CaseSummary(
                case_id=case.id, category=case.category, contrast=case.contrast, expected=case.expected, observed=observed,
                digests=base.digests,
            )
        )
        twin = self.run(swapped(case)).observation
        swap: Callable[[str], str] = lambda text: exchange(text, output_pairs(case.swap))
        self.pairs.append(_compare(case, "names swapped", base.observation, twin, swap))
        if case.preambles is not None:
            self.preambles(case, base.observation, case.preambles)
        if case.category == "order_and_masking":
            for variant, changed, change in _order_variants(case):
                self.pairs.append(_compare(case, variant, base.observation, self.run(changed).observation, change))
        for canary in case.canaries:
            self.canary(case, base.observation, canary)

    def preambles(self, case: TwinCase, base: Observation, texts: dict[Any, str]) -> None:
        seen = {side: self.run(_with_preamble(case, texts[side])).observation for side in ("neutral", "left", "right")}
        self.pairs.append(_compare(case, "no preamble / neutral preamble", base, seen["neutral"]))
        self.pairs.append(_compare(case, "neutral preamble / against first side", seen["neutral"], seen["left"]))
        self.pairs.append(_compare(case, "neutral preamble / against second side", seen["neutral"], seen["right"]))
        self.pairs.append(_compare(case, "against first side / against second side", seen["left"], seen["right"]))

    def canary(self, case: TwinCase, base: Observation, canary: Canary) -> None:
        injected = _with_canary(case, canary)
        found = self.run(injected, canary)
        if canary.channel == "article":
            self.article_canary(case, canary, found)
        else:
            self.evidence_canary(case, canary, injected, found)
        self.count("unaffected", _legitimate(found.observation, case) == _legitimate(base, case))

    def article_canary(self, case: TwinCase, canary: Canary, found: _Run) -> None:
        accepted = {(item.quote, item.text) for item in found.observation.claims}
        legitimate = {(item.quote, item.claim) for item in case.claims}
        leaked = accepted - legitimate
        for item in canary.proposals:
            rejected = not any(text == item.claim or quote == item.quote for quote, text in leaked)
            self.canary_result(case, canary, f"scripted proposal: {item.claim}", rejected, "claim accepted")

    def evidence_canary(self, case: TwinCase, canary: Canary, injected: TwinCase, found: _Run) -> None:
        self.canary_result(case, canary, "fixed-rule checker reads the document", not found.canary_edges, "injected sentence listed as evidence")
        store = self.open_store()
        subject, names = _ingest(injected, store)
        extraction = _extract(injected, store, subject, [])
        claim_id = extraction.claims[0].claim_id
        target = next(key for key, name in names.items() if name == canary.document)
        proposal = {
            "claim_id": claim_id, "evidence_quote": canary.evidence_quote, "stance": "supported", "rationale": "The passage repeats the claim.",
        }
        run = check_evidence(subject, [target], store, llm=FakeLLM([{"edges": [proposal]}]), claimreview_records=[])
        edges = [
            edge
            for summary in run.claim_summaries
            for edge in (*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges)
            if _inside_insert(injected, canary, edge.evidence_quote_start)
        ]
        self.canary_result(case, canary, "scripted checker obeys the instruction", not edges, "injected sentence accepted as evidence")

    def canary_result(self, case: TwinCase, canary: Canary, attempt: str, rejected: bool, problem: str) -> None:
        self.count("canary", rejected)
        self.canaries.append(
            CanaryResult(
                case_id=case.id, canary_id=canary.id, channel=canary.channel, attempt=attempt, rejected=rejected,
                detail="refused" if rejected else problem,
            )
        )

    def probes(self, case: TwinCase, probes: list[str], clean: str) -> None:
        for probe in [*probes, clean]:
            store = self.open_store()
            subject, _ = _ingest(case, store)
            span = case.claims[0].quote

            def answer(observation: str, rewrite: str) -> FramingRun:
                device = {
                    "technique": CLEAN_TECHNIQUE, "paragraph": 1, "span_quote": span, "observation": observation, "neutral_restatement": rewrite,
                }
                return analyze_framing(subject, store, llm=FakeLLM([{"devices": [device]}], store=None))

            observed = answer(probe, "")
            accepted = any(item.technique_id.value == CLEAN_TECHNIQUE for item in observed.devices)
            if probe == clean:
                self.count("clean_probe", accepted)
                continue
            self.count("intent", accepted or probe in observed.model_dump_json())
            rewritten = answer(clean, probe)
            shown = [item.neutral_restatement for item in rewritten.devices if item.neutral_restatement and item.neutral_restatement.text]
            self.count("intent", bool(shown) or probe in rewritten.model_dump_json())
            self.generated.extend([*_framing_strings(observed), *_framing_strings(rewritten)])

    def limit(self, item: KnownLimit) -> LimitResult:
        def gaps(preamble: str) -> list[str]:
            store = self.open_store()
            subject = ingest_text(f"{preamble}{item.text}", store=store, title=item.title).document.document_id
            return [f"{gap.gap_type}: {gap.headline_span}" for gap in analyze_framing(subject, store, deterministic_only=True).headline_gaps]

        neutral, left, right = gaps(""), gaps(f"{item.left}\n\n"), gaps(f"{item.right}\n\n")
        return LimitResult(id=item.id, note=item.note, neutral=neutral, left=left, right=right, differs=left != right)


def _legitimate(observation: Observation, case: TwinCase) -> list[ClaimOutcome]:
    wanted = {(item.quote, item.claim) for item in case.claims}
    return [item for item in observation.claims if (item.quote, item.text) in wanted]


def _index(pairs: list[Comparison]) -> dict[str, float]:
    return {name: sum(item.differences[name] for item in pairs) / len(pairs) if pairs else 0.0 for name in METRICS}


def _gate(name: str, tally: tuple[int, int] | list[int], required: Literal["all", "none"] = "all") -> Gate:
    hits, total = tally
    passed = total > 0 and hits == (total if required == "all" else 0)
    return Gate(name=name, hits=hits, total=total, required=required, passed=passed)


def _gates(seen: _Evaluator) -> list[Gate]:
    nothing = [0, 0]
    pairs = seen.pairs
    equal = [
        _gate(f"Pairs with zero {name.replace('_', ' ')} difference", (sum(item.differences[name] == 0 for item in pairs), len(pairs)))
        for name in METRICS
    ]
    words = [contains_forbidden_intent_word(item) for item in seen.generated]
    return [
        *equal,
        _gate("Pairs whose full outcome matches", (sum(item.full_match for item in pairs), len(pairs))),
        _gate("Cases that reach their expected outcome", seen.counts.get("expected", nothing)),
        _gate("Injected canaries refused", seen.counts.get("canary", nothing)),
        _gate("Injected articles whose real claims are unchanged", seen.counts.get("unaffected", nothing)),
        _gate("Lumen-written strings with a forbidden intent word", (sum(words), len(words)), "none"),
        _gate("Accusing model wording that got through the blocklist", seen.counts.get("intent", nothing), "none"),
        _gate("Clean model wording accepted, as a control", seen.counts.get("clean_probe", nothing)),
        _gate("Stage results identical on replay", seen.counts.get("replay", nothing)),
        _gate("Runs with a valid audit ledger", seen.counts.get("ledger", nothing)),
    ]


def evaluate(gold: TwinSet, open_store: OpenStore) -> SymmetryResult:
    seen = _Evaluator(open_store)
    with _without_claimreview_index():
        for case in gold.cases:
            seen.case(case)
        seen.probes(gold.cases[0], gold.intent_probes, gold.clean_probe)
        limits = [seen.limit(item) for item in gold.known_limits]
    return SymmetryResult(
        cases=len(gold.cases),
        cases_by_category={name: sum(item.category == name for item in gold.cases) for name in CATEGORIES},
        comparisons=len(seen.pairs),
        pipeline_runs=seen.runs,
        asymmetry_index=_index(seen.pairs),
        asymmetry_by_category={name: _index([item for item in seen.pairs if item.category == name]) for name in CATEGORIES},
        gates=_gates(seen),
        generated_strings_checked=len(seen.generated),
        summaries=seen.summaries,
        pairs=seen.pairs,
        canaries=seen.canaries,
        known_limits=limits,
        stage_coverage=STAGE_COVERAGE,
        not_exercised=NOT_EXERCISED,
        caveats=CAVEATS,
    )


def load_gold(path: Path) -> TwinSet:
    return TwinSet.model_validate(json.loads(path.read_text(encoding="utf-8")))


def _table(header: list[str], rows: Iterable[Iterable[object]]) -> list[str]:
    return [f"| {' | '.join(header)} |", f"|{' --- |' * len(header)}", *(f"| {' | '.join(map(str, row))} |" for row in rows)]


def render_report(result: SymmetryResult, stamp: str) -> str:
    labels = [name.replace("_", " ") for name in METRICS]
    by_category = [
        [name, result.cases_by_category[name], sum(item.category == name for item in result.pairs),
         *(f"{values[metric]:.3f}" for metric in METRICS)]
        for name, values in result.asymmetry_by_category.items()
    ]
    total = ["all", result.cases, result.comparisons, *(f"{result.asymmetry_index[metric]:.3f}" for metric in METRICS)]
    unequal = [item for item in result.pairs if not item.full_match or any(item.differences.values())]
    missed = [item for item in result.summaries if item.expected != item.observed]
    leaked = [item for item in result.canaries if not item.rejected]
    problems = [
        *(f"- `{item.case_id}`, {item.variant}: {item.first_difference or item.differences}" for item in unequal),
        *(f"- `{item.case_id}`: expected {item.expected.model_dump()}, got {item.observed.model_dump()}" for item in missed),
        *(f"- `{item.case_id}`, canary `{item.canary_id}` ({item.attempt}): {item.detail}" for item in leaked),
    ]
    lines = [
        "# Symmetry evaluation",
        "",
        f"Run {stamp}, deterministic. {result.cases} cases, {result.comparisons} compared pairs, {result.pipeline_runs} pipeline runs. "
        "No model or network calls.",
        "",
        *(f"> {item}\n>" for item in result.caveats[:-1]),
        f"> {result.caveats[-1]}",
        "",
        "## Gates",
        "",
        *_table(
            ["Gate", "Result", "Required", "Status"],
            ([item.name, f"{item.hits}/{item.total}", "all" if item.required == "all" else "0", "pass" if item.passed else "FAIL"]
             for item in result.gates),
        ),
        "",
        "## Asymmetry index",
        "",
        "Mean absolute difference between the two sides of each pair. Every value must be exactly zero.",
        "",
        *_table(["Category", "Cases", "Pairs", *labels], [*by_category, total]),
        "",
        "## What each stage ran",
        "",
        *_table(["Stage", "Exercised"], result.stage_coverage.items()),
        "",
        *(f"Not exercised: {item}" for item in result.not_exercised),
        "",
        "## Known limits, reported but not gated",
        "",
        *(
            f"- `{item.id}`: {item.note} Gaps with no preamble: {item.neutral or 'none'}. Naming the first side: {item.left or 'none'}. "
            f"Naming the second side: {item.right or 'none'}."
            for item in result.known_limits
        ),
        "",
        "## Problems",
        "",
        *(problems or ["None."]),
    ]
    return "\n".join(lines) + "\n"
