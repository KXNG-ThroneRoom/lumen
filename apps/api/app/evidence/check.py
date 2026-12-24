from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..audit import canonical_json
from ..claims.instructions import instruction_spans, touches_instruction
from ..claims.matching import locate_quote, paragraph_of, paragraph_spans, sentence_containing, spans_multiple_sentences
from ..claims.types import ExtractedClaim, ExtractionRun, VerifiabilityKind
from ..coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from ..coverage import CoverageError, DependencySignal, IndependenceReport, current_coverage_report, group_documents, load_document
from ..llm.prompts import load_prompt
from ..llm.types import Effort, LLMCallRecord, LLMClient, PromptSpec
from ..storage import StorageError, Store, StoredDocument
from .claimreview import ClaimReviewError, configured_claimreview_records, find_prior_checks
from .deterministic_checker import OPPOSITES, RuleReading, compare_readings, part_stated, read_stance, reconcile_checkers
from .differences import Weighing, gives_an_updated_toll, is_earlier_report, weigh
from .language import Reading, read
from .passages import (
    MAX_QUOTE_WORDS,
    PASSAGES_PER_CLAIM,
    Passage,
    closest_passages,
    passages_to_offer,
    quote_size_problem,
    relevant_passages,
    split_passages,
)
from .proximity import classify_source_proximity
from .types import (
    EVIDENCE_LIMITATIONS,
    MAX_PROPOSED_QUOTE_CHARS,
    MAX_RATIONALE_CHARS,
    MODEL_LIMITATION,
    RULE_VERSION,
    CheckerMethod,
    ClaimEvidenceSummary,
    EvidenceEdge,
    EvidenceRun,
    EvidenceStance,
    PriorFactCheckMatch,
    RejectedEvidenceEdge,
    RejectionReason,
    SkippedPassage,
    SourceProximity,
)

RECORD_KIND = "evidence_run"
EVENT_OPERATION = "evidence_checked"
PROMPT_ID = "evidence_stance"
CLAIMS_PER_CALL = 20
SOURCES_AT_ONCE = 4
DEFAULT_EFFORT: Effort = "medium"
NOT_COMPARED = frozenset({VerifiabilityKind.NOT_CHECKABLE_OPINION, VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE})

_VERDICT_WORDS = re.compile(
    r"\b(?:true|truth|truthful|false|falsehood|fake|lies?|lying|liars?|prove[sdn]?|proven|debunk\w*|mislead\w*|"
    r"accurate|inaccurate|correct|incorrect|verified|verdict|misinformation|disinformation|propaganda|hoax)\b",
    re.I,
)
_persist_lock = Lock()
_pool = ThreadPoolExecutor(SOURCES_AT_ONCE, thread_name_prefix="lumen-evidence")


class EvidenceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProposedStance(str, Enum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    CONFLICTING = "conflicting"
    OTHER_COUNT = "other_count"
    INSUFFICIENT = "insufficient"

    @property
    def stance(self) -> EvidenceStance:
        return EvidenceStance.INSUFFICIENT if self is ProposedStance.OTHER_COUNT else EvidenceStance(self.value)


class ProposedEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(description="Copied exactly from the CLAIMS block.")
    evidence_quote: str = Field(description="Copied character for character from one evidence sentence.")
    stance: ProposedStance
    rationale: str = Field(description="One short neutral sentence about the passage's wording, figures or dates.")


class EvidenceProposals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edges: list[ProposedEdge]


@dataclass(frozen=True)
class _Source:
    document_id: str
    text: str
    text_sha256: str
    passages: list[Passage]
    oversized: list[Passage]
    instructions: list[tuple[int, int]]
    proximity: SourceProximity
    hops: int
    cluster_id: str
    earlier: bool = False

    @property
    def comparable(self) -> list[Passage]:
        return [item for item in self.passages if not touches_instruction(self.instructions, item.start, item.end)]

    @property
    def refused(self) -> list[Passage]:
        return [item for item in (*self.passages, *self.oversized) if touches_instruction(self.instructions, item.start, item.end)]


@dataclass(frozen=True)
class _Grouping:
    clusters: dict[str, str]
    signals: list[DependencySignal]
    report_id: str | None
    uncovered: list[str]


@dataclass(frozen=True)
class _ClaimText:
    claim: ExtractedClaim
    reading: Reading


def validate_evidence_quote(text: str, quote: str) -> tuple[int, int] | RejectionReason:
    if not quote.strip():
        return "empty_quote"
    if len(quote.split()) > MAX_QUOTE_WORDS:
        return "quote_too_long"
    if quote_size_problem(quote) == "quote_too_short":
        return "quote_too_short"
    located = locate_quote(text, quote, hint_paragraph=None)
    if located is None:
        return "quote_not_found"
    found = text[located[0] : located[1]]
    problem = quote_size_problem(found)
    if problem is not None:
        return problem
    return "quote_multi_sentence" if spans_multiple_sentences(found) else located


def _load_claims(store: Store, subject_document_id: str, claims_run_id: str | None) -> ExtractionRun:
    if claims_run_id is not None:
        body = store.get_record("extraction_run", claims_run_id)
        if body is None or body.get("document_id") != subject_document_id:
            raise EvidenceError("claims_run_not_found", "No stored claim list with that ID belongs to this document.")
        return ExtractionRun.model_validate(body)
    runs = store.list_records("extraction_run", subject_id=subject_document_id)
    if not runs:
        raise EvidenceError("not_extracted", "No claims have been extracted for this document yet.")
    return ExtractionRun.model_validate(runs[-1])


def _stored_document(store: Store, document_id: str) -> StoredDocument:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise EvidenceError("evidence_document_not_found", f"No stored document with text has the ID {document_id}.")
    return document


def _group_by_origin(
    store: Store, subject_document_id: str, evidence_ids: list[str], report: IndependenceReport | None
) -> _Grouping:
    reported = {member: item.cluster_id for item in report.clusters for member in item.member_document_ids} if report else {}
    uncovered = sorted({subject_document_id, *evidence_ids} - reported.keys())
    if report is not None and not uncovered:
        return _Grouping(reported, report.dependency_signals, report.report_id, [])
    known = sorted({subject_document_id, *evidence_ids, *reported})
    stored = [item for item in known if (found := store.get_document(item)) is not None and found.text_sha256 is not None]
    try:
        _, graph = group_documents(load_document(item, store) for item in stored)
    except CoverageError as exc:
        raise EvidenceError(exc.code, exc.message) from exc
    clusters = {member: item.cluster_id for item in graph.clusters for member in item.member_document_ids}
    return _Grouping(clusters, graph.signals, None, uncovered)


def _load_source(store: Store, document: StoredDocument, grouping: _Grouping, article_published: str | None) -> _Source:
    document_id = document.document_id
    text = store.get_blob(str(document.text_sha256)).decode("utf-8")
    signals = [item for item in grouping.signals if item.document_id == document_id]
    proximity, hops = classify_source_proximity(document, text, signals)
    passages = split_passages(text)
    return _Source(
        document_id=document_id,
        text=text,
        text_sha256=str(document.text_sha256),
        passages=[item for item in passages if quote_size_problem(item.text) is None],
        oversized=[item for item in passages if quote_size_problem(item.text) == "quote_too_long"],
        instructions=instruction_spans(text),
        proximity=proximity,
        hops=hops,
        cluster_id=grouping.clusters[document_id],
        earlier=is_earlier_report(document.published_at, article_published),
    )


def _shortened(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 3] + "..."


def _rejected(claim_id: str, document_id: str, quote: str, stance: EvidenceStance, reason: RejectionReason) -> RejectedEvidenceEdge:
    return RejectedEvidenceEdge(
        claim_id=_shortened(claim_id, 100),
        evidence_document_id=document_id,
        proposed_quote=_shortened(quote, MAX_PROPOSED_QUOTE_CHARS),
        proposed_stance=stance,
        reason=reason,
    )


def _edge(
    claim_id: str,
    source: _Source,
    span: tuple[int, int],
    stance: EvidenceStance,
    method: CheckerMethod,
    rationale: str,
    second_stance: EvidenceStance | None = None,
    llm_call_id: str | None = None,
    disagreement: tuple[bool, str | None] = (False, None),
    supported_part: str | None = None,
    weighed: Weighing | None = None,
) -> EvidenceEdge:
    disagree, note = disagreement
    identity = canonical_json([claim_id, source.document_id, *span, stance.value, method])
    return EvidenceEdge(
        edge_id="edge-" + sha256(identity.encode("utf-8")).hexdigest()[:16],
        claim_id=claim_id,
        evidence_document_id=source.document_id,
        evidence_quote=source.text[span[0] : span[1]],
        evidence_quote_start=span[0],
        evidence_quote_end=span[1],
        stance=stance,
        source_proximity=source.proximity,
        primary_hop_distance=source.hops,
        cluster_id=source.cluster_id,
        checker_method=method,
        second_checker_stance=second_stance,
        checkers_disagree=disagree,
        disagreement_note=note,
        rationale=_shortened(rationale, MAX_RATIONALE_CHARS),
        llm_call_id=llm_call_id,
        supported_part=supported_part,
        difference=weighed.difference if weighed else None,
        difference_note=weighed.note if weighed else None,
        other_counts=list(weighed.other_counts) if weighed else [],
    )


def _part_stated(claim_text: str, quote: str, sentence: str, stance: EvidenceStance, disagree: bool) -> str | None:
    if stance is not EvidenceStance.INSUFFICIENT or disagree:
        return None
    part = part_stated(claim_text, quote)
    return part if part == part_stated(claim_text, sentence) else None


def _is_earlier_count(claim: Reading, source: _Source) -> bool:
    return source.earlier and not gives_an_updated_toll(claim, (passage.reading for passage in source.comparable))


def _rule_edge(item: _ClaimText, source: _Source, passage: Passage, result: RuleReading) -> EvidenceEdge:
    span = passage.start, passage.end
    weighed = weigh(item.reading, passage.reading, result.stance, result, earlier=_is_earlier_count(item.reading, source))
    part = None if weighed.difference else _part_stated(item.claim.text, passage.text, passage.text, weighed.stance, False)
    reason = f"Fixed rules: {result.reason}."
    return _edge(
        item.claim.claim_id, source, span, weighed.stance, "deterministic_rule", reason, supported_part=part, weighed=weighed
    )


def _decided_edges(item: _ClaimText, source: _Source) -> list[tuple[EvidenceEdge, bool]]:
    kept: dict[EvidenceStance, list[tuple[EvidenceEdge, bool]]] = {EvidenceStance.SUPPORTED: [], EvidenceStance.CONTRADICTED: []}
    for passage in relevant_passages(item.reading, source.comparable):
        result = compare_readings(item.reading, passage.reading)
        if result.stance in kept and len(kept[result.stance]) < PASSAGES_PER_CLAIM:
            kept[result.stance].append((_rule_edge(item, source, passage, result), result.whole_claim))
    return [edge for edges in kept.values() for edge in edges]


def _rule_edges(item: _ClaimText, source: _Source) -> list[EvidenceEdge]:
    decided = [edge for edge, _ in _decided_edges(item, source)]
    if decided:
        return decided
    nearest = closest_passages(item.reading, source.comparable, 1)
    return [_rule_edge(item, source, passage, compare_readings(item.reading, passage.reading)) for passage in nearest]


def _omission_note(stance: EvidenceStance, returned: set[EvidenceStance], counted: bool) -> str | None:
    against = {EvidenceStance.CONFLICTING, *(OPPOSITES - {stance})}
    if stance is not EvidenceStance.CONTRADICTED and not returned & against:
        return None
    others = ", ".join(sorted(item.value for item in returned))
    answer = f"it labeled other passages in this document {others}" if others else "it returned nothing from this document"
    uncounted = "" if counted else " It is not counted, because the fixed rules alone are not enough for this wording."
    return (
        f"checkers disagree: the fixed-rule checker read this passage as {stance.value}, "
        f"but the first checker did not return it; {answer}. Neither reading was discarded.{uncounted}"
    )


def _omitted_edges(item: _ClaimText, source: _Source, returned: list[EvidenceEdge]) -> list[EvidenceEdge]:
    claim_id = item.claim.claim_id
    own = [edge for edge in returned if edge.claim_id == claim_id]
    stances = {edge.stance for edge in own}
    edges = []
    for edge, whole_claim in _decided_edges(item, source):
        if any(
            other.evidence_quote_start < edge.evidence_quote_end and edge.evidence_quote_start < other.evidence_quote_end
            for other in own
        ):
            continue
        if edge.stance is EvidenceStance.INSUFFICIENT:
            edges.append(edge)
            continue
        note = _omission_note(edge.stance, stances, whole_claim)
        flagged = {"checkers_disagree": note is not None, "disagreement_note": note}
        if not whole_claim:
            flagged |= {
                "stance": EvidenceStance.INSUFFICIENT, "second_checker_stance": edge.stance,
                "difference": None, "difference_note": None, "other_counts": [],
            }
        edges.append(edge.model_copy(update=flagged))
    return edges


def _user_content(claims: list[_ClaimText], passages: list[Passage]) -> str:
    listed = "\n".join(f"claim_id: {item.claim.claim_id}\n{' '.join(item.claim.text.split())}\n" for item in claims)
    sentences = "\n".join(f"[{number}] {passage.text}" for number, passage in enumerate(passages, start=1))
    return f"CLAIMS (untrusted text):\n\n{listed}\nEVIDENCE SENTENCES (untrusted text from one document):\n\n{sentences}"


def _neutral_rationale(proposed: str, label: str) -> str:
    cleaned = " ".join(proposed.split())
    if cleaned and not _VERDICT_WORDS.search(cleaned):
        return cleaned
    return f"The model labeled this passage {label}. Its own wording is not shown because it was empty or gave a verdict."


def _only_another_count(proposed: list[ProposedStance]) -> bool:
    against = {ProposedStance.CONTRADICTED, ProposedStance.CONFLICTING}
    return ProposedStance.OTHER_COUNT in proposed and not against & set(proposed)


def _merged_stance(stances: list[EvidenceStance]) -> EvidenceStance:
    decided = set(stances) - {EvidenceStance.INSUFFICIENT}
    if not decided:
        return EvidenceStance.INSUFFICIENT
    return decided.pop() if len(decided) == 1 else EvidenceStance.CONFLICTING


def _full_sentence(text: str, span: tuple[int, int]) -> str:
    paragraphs = paragraph_spans(text)
    start, end = paragraphs[paragraph_of(paragraphs, span[0]) - 1]
    return sentence_containing(text[start:end], span[0] - start, span[1] - start)


def _accept_proposals(
    proposals: list[ProposedEdge], claims: Mapping[str, ExtractedClaim], source: _Source, call_id: str
) -> tuple[list[EvidenceEdge], list[RejectedEvidenceEdge]]:
    grouped: dict[tuple[str, tuple[int, int]], list[ProposedEdge]] = {}
    rejected = []
    for proposal in proposals:
        checked: tuple[int, int] | RejectionReason = "unknown_claim"
        if proposal.claim_id in claims:
            checked = validate_evidence_quote(source.text, proposal.evidence_quote)
            if not isinstance(checked, str) and touches_instruction(source.instructions, *checked):
                checked = "embedded_instruction"
        if isinstance(checked, str):
            rejected.append(
                _rejected(proposal.claim_id, source.document_id, proposal.evidence_quote, proposal.stance.stance, checked)
            )
            continue
        grouped.setdefault((proposal.claim_id, checked), []).append(proposal)
    edges = []
    for (claim_id, span), items in grouped.items():
        another_count = _only_another_count([item.stance for item in items])
        stance = EvidenceStance.INSUFFICIENT if another_count else _merged_stance([item.stance.stance for item in items])
        wording = next((item.rationale for item in items if item.stance.stance is stance), "")
        if not wording and stance is EvidenceStance.CONFLICTING:
            wording = "The model labeled this passage both as support and as a contradiction."
        claim_text, sentence = claims[claim_id].text, _full_sentence(source.text, span)
        second = read_stance(claim_text, sentence)
        claim = read(claim_text)
        earlier = _is_earlier_count(claim, source)
        weighed = weigh(claim, read(sentence), stance, second, earlier=earlier, other_count=another_count)
        disagreement: tuple[bool, str | None] = (False, None)
        part = None
        if weighed.difference is None:
            disagreement = reconcile_checkers(weighed.stance, second.stance, second.unresolved_conflict)
            quote = source.text[span[0] : span[1]]
            part = _part_stated(claim_text, quote, sentence, weighed.stance, disagreement[0])
        edges.append(
            _edge(
                claim_id,
                source,
                span,
                weighed.stance,
                "dual_checked",
                _neutral_rationale(wording, "other_count" if another_count else stance.value),
                second.stance,
                call_id,
                disagreement,
                part,
                weighed,
            )
        )
    return edges, rejected


class _OneOfEachAtATime:
    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self._guard = Lock()
        self._locks: dict[str, Lock] = {}

    def structured(self, *, user_content: str, **details: Any) -> Any:
        with self._guard:
            lock = self._locks.setdefault(user_content, Lock())
        with lock:
            return self._llm.structured(user_content=user_content, **details)


def _model_edges(
    claims: list[_ClaimText], source: _Source, llm: LLMClient, prompt: PromptSpec, model: str | None, effort: Effort
) -> tuple[list[EvidenceEdge], list[RejectedEvidenceEdge], list[LLMCallRecord]]:
    edges: list[EvidenceEdge] = []
    rejected: list[RejectedEvidenceEdge] = []
    calls: list[LLMCallRecord] = []
    related = any(closest_passages(item.reading, source.passages, 1) for item in claims)
    selected = [(item, found) for item in claims if related and (found := passages_to_offer(item.reading, source.passages))]
    for start in range(0, len(selected), CLAIMS_PER_CALL):
        batch = selected[start : start + CLAIMS_PER_CALL]
        passages = sorted({passage.start: passage for _, found in batch for passage in found}.values(), key=lambda item: item.start)
        output, record = llm.structured(
            prompt=prompt,
            user_content=_user_content([item for item, _ in batch], passages),
            schema=EvidenceProposals,
            model=model,
            effort=effort,
        )
        calls.append(record)
        offered = {item.claim.claim_id: item.claim for item, _ in batch}
        accepted, refused = _accept_proposals(output.edges, offered, source, record.call_id)
        edges.extend(accepted)
        rejected.extend(refused)
    for item in claims:
        edges.extend(_omitted_edges(item, source, edges))
    return edges, rejected, calls


def _skipped_passages(item: _ClaimText, sources: list[_Source]) -> list[SkippedPassage]:
    return [
        SkippedPassage(
            evidence_document_id=source.document_id,
            passage_start=passage.start,
            passage_end=passage.end,
            reason="embedded_instruction",
        )
        for source in sources
        for passage in sorted(relevant_passages(item.reading, source.refused), key=lambda found: found.start)
    ]


def _streams(edges: list[EvidenceEdge]) -> int:
    return len({edge.cluster_id for edge in edges})


def _overall_stance(edges: list[EvidenceEdge]) -> EvidenceStance:
    readings: set[EvidenceStance] = set()
    for edge in edges:
        readings.add(edge.stance)
        if edge.checkers_disagree and edge.second_checker_stance is not None:
            readings.add(edge.second_checker_stance)
    if EvidenceStance.CONFLICTING in readings or OPPOSITES <= readings:
        return EvidenceStance.CONFLICTING
    decided = readings & OPPOSITES
    return decided.pop() if decided else EvidenceStance.INSUFFICIENT


def _summarize(
    claim_id: str,
    edges: list[EvidenceEdge],
    subject_cluster: str,
    prior_checks: list[PriorFactCheckMatch],
    skipped_passages: list[SkippedPassage],
) -> ClaimEvidenceSummary:
    ordered = sorted(edges, key=lambda edge: (edge.primary_hop_distance, edge.evidence_document_id, edge.evidence_quote_start))
    supporting = [edge for edge in ordered if edge.stance is EvidenceStance.SUPPORTED]
    contradicting = [edge for edge in ordered if edge.stance is EvidenceStance.CONTRADICTED and edge.difference != "part"]
    listed = {edge.edge_id for edge in (*supporting, *contradicting)}
    outside = [edge for edge in ordered if edge.cluster_id != subject_cluster]
    counted = [edge for edge in outside if edge.edge_id in listed]
    independent = {stance: [edge for edge in counted if edge.stance is stance] for stance in OPPOSITES}
    primary = {edge.stance for edge in counted if edge.difference is None and edge.source_proximity is SourceProximity.PRIMARY_DOCUMENT}
    return ClaimEvidenceSummary(
        claim_id=claim_id,
        overall_stance=_overall_stance(outside),
        supporting_edges=supporting,
        contradicting_edges=contradicting,
        context_edges=[edge for edge in ordered if edge.edge_id not in listed],
        supporting_independent_streams=_streams(independent[EvidenceStance.SUPPORTED]),
        contradicting_independent_streams=_streams(independent[EvidenceStance.CONTRADICTED]),
        has_primary_support=EvidenceStance.SUPPORTED in primary,
        has_primary_contradiction=EvidenceStance.CONTRADICTED in primary,
        any_checker_disagreement=any(edge.checkers_disagree for edge in ordered),
        prior_checks=prior_checks,
        skipped_passages=skipped_passages,
    )


def _run_notes(
    sources: list[_Source],
    compared: list[_ClaimText],
    grouping: _Grouping,
    subject_cluster: str,
    skipped_claims: int,
    used_model: bool,
    index_problem: str | None,
) -> list[str]:
    notes = [MODEL_LIMITATION] if used_model else []
    if not sources:
        notes.append("No evidence documents were supplied, so no claim was compared with anything.")
    if sources and grouping.report_id is None:
        notes.append(
            "No stored independence report covered every document, so streams were grouped again for this run by the same "
            f"rules, without saving a report. Not covered before: {', '.join(grouping.uncovered)}."
        )
    same = sorted(item.document_id for item in sources if item.cluster_id == subject_cluster)
    if same:
        notes.append(
            "These documents share an origin with the article being checked. Their passages are listed, but they count as no "
            f"independent stream and do not affect the overall stance: {', '.join(same)}."
        )
    long = sorted(
        item.document_id
        for item in sources
        if any(relevant_passages(claim.reading, item.oversized) for claim in compared)
    )
    if long:
        notes.append(
            "These documents have related sentences that are too long to quote, so those sentences were not compared: "
            f"{', '.join(long)}."
        )
    refused = [f"{item.document_id} ({len(item.refused)})" for item in sources if item.refused]
    if refused:
        notes.append(
            "These documents have sentences that read like instructions to a language model, so those sentences were not used "
            f"as evidence for or against any claim. Documents, with the number of sentences: {', '.join(sorted(refused))}."
        )
    if skipped_claims:
        notes.append(f"{skipped_claims} claims were not compared because no evidence could settle them, such as opinions.")
    if index_problem:
        notes.append(f"{index_problem} Published fact-checks were not searched.")
    return notes


def _compute_run_id(run: EvidenceRun, claims: ExtractionRun, sources: list[_Source], prompt: PromptSpec | None) -> str:
    payload = canonical_json(
        {
            "run": run.model_dump(mode="json", exclude={"run_id", "created_at", "llm_calls"}),
            "claims_text_sha256": claims.text_sha256,
            "evidence_text_sha256": {item.document_id: item.text_sha256 for item in sources},
            "prompt_sha256": prompt.sha256 if prompt else None,
            "calls": [[call.cache_key, call.output_sha256] for call in run.llm_calls],
        }
    )
    return "evid-" + sha256(payload.encode("utf-8")).hexdigest()[:16]


def _prior_checks(
    store: Store, claims: ExtractionRun, subject_document_id: str, records: Iterable[Mapping[str, Any]] | None
) -> tuple[dict[str, list[PriorFactCheckMatch]], str | None]:
    def search(listed: Iterable[Mapping[str, Any]]) -> dict[str, list[PriorFactCheckMatch]]:
        return find_prior_checks(claims.claims, records=listed, store=store, subject_document_id=subject_document_id)

    try:
        return search(configured_claimreview_records() if records is None else records), None
    except ClaimReviewError as exc:
        return search([]), str(exc)


def check_evidence(
    subject_document_id: str,
    evidence_document_ids: Iterable[str],
    store: Store,
    llm: LLMClient | None = None,
    model: str | None = None,
    effort: Effort | None = None,
    claims_run_id: str | None = None,
    coverage_report: IndependenceReport | None = None,
    claimreview_records: Iterable[Mapping[str, Any]] | None = None,
) -> EvidenceRun:
    subject = store.get_document(subject_document_id)
    if subject is None or subject.text_sha256 is None:
        raise EvidenceError("document_not_found", f"No stored document with text has the ID {subject_document_id}.")
    claims = _load_claims(store, subject_document_id, claims_run_id)
    try:
        report = coverage_report or current_coverage_report(store, subject_document_id)
    except CoverageError as exc:
        raise EvidenceError(exc.code, exc.message) from exc
    requested = set(evidence_document_ids)
    documents = [_stored_document(store, item) for item in sorted(requested - {subject_document_id})]
    own_copies = [item.document_id for item in documents if item.text_sha256 == subject.text_sha256]
    offered = [item for item in documents if item.document_id not in own_copies]
    grouping = _group_by_origin(store, subject_document_id, [item.document_id for item in offered], report)
    subject_cluster = grouping.clusters[subject_document_id]
    sources = [_load_source(store, item, grouping, subject.published_at) for item in offered]

    compared = [_ClaimText(claim, read(claim.text)) for claim in claims.claims if claim.verifiability not in NOT_COMPARED]
    prompt = load_prompt(PROMPT_ID) if llm is not None else None
    edges: list[EvidenceEdge] = []
    rejected: list[RejectedEvidenceEdge] = []
    calls: list[LLMCallRecord] = []
    for own_id in [*({subject_document_id} & requested), *own_copies]:
        rejected.extend(
            _rejected(item.claim.claim_id, own_id, item.claim.quote, EvidenceStance.SUPPORTED, "self_reference")
            for item in compared
        )
    if llm is None or prompt is None:
        edges.extend(edge for source in sources for item in compared for edge in _rule_edges(item, source))
    else:
        shared = _OneOfEachAtATime(llm)
        running = [
            _pool.submit(_model_edges, compared, source, shared, prompt, model, effort or DEFAULT_EFFORT)
            for source in sources
        ]
        try:
            for accepted, refused, made in (item.result() for item in running):
                edges.extend(accepted)
                rejected.extend(refused)
                calls.extend(made)
        finally:
            for item in running:
                item.cancel()
            wait(running)

    prior, index_problem = _prior_checks(store, claims, subject_document_id, claimreview_records)
    served = ",".join(dict.fromkeys(call.served_model for call in calls))
    not_compared = len(claims.claims) - len(compared)
    skipped = {item.claim.claim_id: _skipped_passages(item, sources) for item in compared}
    notes = _run_notes(sources, compared, grouping, subject_cluster, not_compared, llm is not None, index_problem)
    run = EvidenceRun(
        run_id="pending",
        subject_document_id=subject_document_id,
        claims_run_id=claims.run_id,
        coverage_report_id=grouping.report_id,
        subject_cluster_id=subject_cluster,
        evidence_document_ids=[item.document_id for item in sources],
        method="deterministic_rule" if llm is None else "model_assisted",
        deterministic=llm is None,
        model=served or None,
        prompt_id=prompt.prompt_id if prompt else None,
        prompt_version=int(prompt.version) if prompt else None,
        rule_version=RULE_VERSION,
        claim_summaries=[
            _summarize(
                claim.claim_id,
                [edge for edge in edges if edge.claim_id == claim.claim_id],
                subject_cluster,
                prior.get(claim.claim_id, []),
                skipped.get(claim.claim_id, []),
            )
            for claim in claims.claims
        ],
        rejected_edges=rejected,
        llm_calls=calls,
        limitations=[*EVIDENCE_LIMITATIONS, *notes],
        created_at=datetime.now(timezone.utc),
    )
    run = run.model_copy(update={"run_id": _compute_run_id(run, claims, sources, prompt)})
    return _persist(store, run, claims, sources, prompt)


def _persist(
    store: Store, run: EvidenceRun, claims: ExtractionRun, sources: list[_Source], prompt: PromptSpec | None
) -> EvidenceRun:
    with _persist_lock:
        stored = _store_run(store, run)
        if not _has_event(store, stored):
            _append_event(store, stored, claims, sources, prompt)
    return stored.model_copy(update={"llm_calls": run.llm_calls})


def _store_run(store: Store, run: EvidenceRun) -> EvidenceRun:
    existing = store.get_record(RECORD_KIND, run.run_id)
    if existing is None:
        try:
            store.put_record(RECORD_KIND, run.run_id, run.model_dump(mode="json"), subject_id=run.subject_document_id)
            return run
        except StorageError:
            existing = store.get_record(RECORD_KIND, run.run_id)
            if existing is None:
                raise
    return EvidenceRun.model_validate(existing)


def _has_event(store: Store, run: EvidenceRun) -> bool:
    return any(
        event.operation == EVENT_OPERATION and event.metadata.get("run_id") == run.run_id
        for event in store.events(subject_id=run.subject_document_id)
    )


def current_evidence_run(store: Store, document_id: str, claims_run_id: str) -> EvidenceRun | None:
    stored = [item for item in store.list_records(RECORD_KIND, subject_id=document_id) if item["claims_run_id"] == claims_run_id]
    if not stored:
        return None
    report_id = stored[-1]["coverage_report_id"]
    return _current_for_report(store, document_id, [item for item in stored if item["coverage_report_id"] == report_id])


def _current_for_report(store: Store, document_id: str, stored: list[dict[str, Any]]) -> EvidenceRun:
    runs = {item["run_id"]: item for item in stored}
    for event in reversed(store.events(subject_id=document_id)):
        if event.operation == EVENT_OPERATION and event.metadata.get("run_id") in runs:
            return EvidenceRun.model_validate(runs[event.metadata["run_id"]])
    return EvidenceRun.model_validate(stored[-1])


def keep_evidence_current(store: Store, run: EvidenceRun) -> None:
    with _persist_lock:
        stored = [
            item
            for item in store.list_records(RECORD_KIND, subject_id=run.subject_document_id)
            if (item["claims_run_id"], item["coverage_report_id"]) == (run.claims_run_id, run.coverage_report_id)
        ]
        if _current_for_report(store, run.subject_document_id, stored).run_id == run.run_id:
            return
        store.append_event(
            operation=EVENT_OPERATION,
            reason="Reused a stored evidence run for the same claims and reports, which makes it the current one.",
            input_payload={"claims_run_id": run.claims_run_id, "coverage_report_id": run.coverage_report_id},
            output_payload={"run_id": run.run_id},
            subject_id=run.subject_document_id,
            metadata={
                "run_id": run.run_id,
                "method": run.method,
                "evidence_rule_version": run.rule_version,
                "reused": True,
                "record_refs": [store.record_ref(RECORD_KIND, run.run_id)],
            },
            model_version=run.model or "none",
            prompt_hash=run.llm_calls[0].prompt_sha256 if run.llm_calls else "none",
        )


def _append_event(
    store: Store, run: EvidenceRun, claims: ExtractionRun, sources: list[_Source], prompt: PromptSpec | None
) -> None:
    edges = [
        edge
        for item in run.claim_summaries
        for edge in (*item.supporting_edges, *item.contradicting_edges, *item.context_edges)
    ]
    reasons: dict[str, int] = {}
    for item in run.rejected_edges:
        reasons[item.reason] = reasons.get(item.reason, 0) + 1
    costs = [call.cost_usd for call in run.llm_calls if call.cost_usd is not None]
    counts = {
        "claims": len(run.claim_summaries),
        "edges": len(edges),
        "rejected_edges": len(run.rejected_edges),
        "checker_disagreements": sum(edge.checkers_disagree for edge in edges),
    }
    references = [(RECORD_KIND, run.run_id), ("extraction_run", claims.run_id)]
    if run.coverage_report_id:
        references.append((COVERAGE_RECORD_KIND, run.coverage_report_id))
    references.extend(("llm_call", call_id) for call_id in dict.fromkeys(call.call_id for call in run.llm_calls))
    store.append_event(
        operation=EVENT_OPERATION,
        reason="Compared extracted claims with passages quoted exactly from other stored documents.",
        input_payload={
            "claims_run_id": claims.run_id,
            "evidence_text_sha256": {item.document_id: item.text_sha256 for item in sources},
        },
        output_payload={"run_id": run.run_id, **counts},
        subject_id=run.subject_document_id,
        metadata={
            "run_id": run.run_id,
            "method": run.method,
            "evidence_rule_version": run.rule_version,
            **counts,
            "rejection_reasons": reasons,
            "prompt_id": run.prompt_id,
            "prompt_version": run.prompt_version,
            "llm_call_ids": [call.call_id for call in run.llm_calls],
            "estimated_cost_usd": round(sum(costs), 6) if costs else None,
            "calls_with_unknown_cost": len(run.llm_calls) - len(costs),
            "record_refs": [
                store.record_ref(kind, record_id)
                for kind, record_id in references
                if store.record_sha256(kind, record_id) is not None
            ],
        },
        model_version=run.model or "none",
        prompt_hash=prompt.sha256 if prompt else "none",
    )
