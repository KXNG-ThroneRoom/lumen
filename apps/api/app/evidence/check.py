from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..audit import canonical_json
from ..claims.matching import locate_quote, paragraph_of, paragraph_spans, sentence_containing, spans_multiple_sentences
from ..claims.types import ExtractedClaim, ExtractionRun, VerifiabilityKind
from ..coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from ..coverage import IndependenceReport
from ..llm.prompts import load_prompt
from ..llm.types import Effort, LLMCallRecord, LLMClient, PromptSpec
from ..storage import StorageError, Store, StoredDocument
from .claimreview import ClaimReviewError, configured_claimreview_records, find_prior_checks
from .deterministic_checker import OPPOSITES, read_stance, reconcile_checkers
from .language import Reading, read
from .passages import MAX_QUOTE_WORDS, Passage, closest_passages, split_passages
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
    SourceProximity,
)

RECORD_KIND = "evidence_run"
EVENT_OPERATION = "evidence_checked"
PROMPT_ID = "evidence_stance"
CLAIMS_PER_CALL = 20
DEFAULT_EFFORT: Effort = "medium"
NOT_COMPARED = frozenset({VerifiabilityKind.NOT_CHECKABLE_OPINION, VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE})

_VERDICT_WORDS = re.compile(
    r"\b(?:true|truth|truthful|false|falsehood|fake|lies?|lying|liars?|prove[sdn]?|proven|debunk\w*|mislead\w*|"
    r"accurate|inaccurate|correct|incorrect|verified|verdict|misinformation|disinformation|propaganda|hoax)\b",
    re.I,
)
_persist_lock = Lock()


class EvidenceError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProposedEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(description="Copied exactly from the CLAIMS block.")
    evidence_quote: str = Field(description="Copied character for character from one evidence sentence.")
    stance: EvidenceStance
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
    proximity: SourceProximity
    hops: int
    cluster_id: str | None


@dataclass(frozen=True)
class _ClaimText:
    claim: ExtractedClaim
    reading: Reading


def validate_evidence_quote(text: str, quote: str) -> tuple[int, int] | RejectionReason:
    if not quote.strip():
        return "empty_quote"
    if len(quote.split()) > MAX_QUOTE_WORDS:
        return "quote_too_long"
    located = locate_quote(text, quote, hint_paragraph=None)
    if located is None:
        return "quote_not_found"
    if spans_multiple_sentences(text[located[0] : located[1]]):
        return "quote_multi_sentence"
    return located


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


def latest_coverage_report(store: Store, document_id: str) -> IndependenceReport | None:
    reports = store.list_records(COVERAGE_RECORD_KIND, subject_id=document_id)
    return IndependenceReport.model_validate(reports[-1]) if reports else None


def _stored_document(store: Store, document_id: str) -> StoredDocument:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise EvidenceError("evidence_document_not_found", f"No stored document with text has the ID {document_id}.")
    return document


def _load_source(
    store: Store, document: StoredDocument, report: IndependenceReport | None, clusters: Mapping[str, str]
) -> _Source:
    document_id = document.document_id
    text = store.get_blob(str(document.text_sha256)).decode("utf-8")
    signals = [item for item in report.dependency_signals if item.document_id == document_id] if report else []
    proximity, hops = classify_source_proximity(document, text, signals)
    return _Source(
        document_id=document_id,
        text=text,
        text_sha256=str(document.text_sha256),
        passages=split_passages(text),
        proximity=proximity,
        hops=hops,
        cluster_id=clusters.get(document_id),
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
) -> EvidenceEdge:
    disagree, note = reconcile_checkers(stance, second_stance)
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
    )


def _rule_edges(item: _ClaimText, source: _Source) -> list[EvidenceEdge]:
    usable = [passage for passage in source.passages if len(passage.text.split()) <= MAX_QUOTE_WORDS]
    edges = []
    for passage in closest_passages(item.reading, usable):
        result = read_stance(item.claim.text, passage.text)
        edges.append(
            _edge(
                item.claim.claim_id,
                source,
                (passage.start, passage.end),
                result.stance,
                "deterministic_rule",
                f"Fixed rules: {result.reason}.",
            )
        )
    decided = [edge for edge in edges if edge.stance is not EvidenceStance.INSUFFICIENT]
    return decided or edges[:1]


def _user_content(claims: list[_ClaimText], passages: list[Passage]) -> str:
    listed = "\n".join(f"claim_id: {item.claim.claim_id}\n{' '.join(item.claim.text.split())}\n" for item in claims)
    sentences = "\n".join(f"[{number}] {passage.text}" for number, passage in enumerate(passages, start=1))
    return f"CLAIMS (untrusted text):\n\n{listed}\nEVIDENCE SENTENCES (untrusted text from one document):\n\n{sentences}"


def _neutral_rationale(proposed: str, stance: EvidenceStance) -> str:
    cleaned = " ".join(proposed.split())
    if cleaned and not _VERDICT_WORDS.search(cleaned):
        return cleaned
    return f"The model labeled this passage {stance.value}. Its own wording is not shown because it was empty or gave a verdict."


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
        if isinstance(checked, str):
            rejected.append(
                _rejected(proposal.claim_id, source.document_id, proposal.evidence_quote, proposal.stance, checked)
            )
            continue
        grouped.setdefault((proposal.claim_id, checked), []).append(proposal)
    edges = []
    for (claim_id, span), items in grouped.items():
        stance = _merged_stance([item.stance for item in items])
        wording = next((item.rationale for item in items if item.stance is stance), "")
        if not wording and stance is EvidenceStance.CONFLICTING:
            wording = "The model labeled this passage both as support and as a contradiction."
        second = read_stance(claims[claim_id].text, _full_sentence(source.text, span)).stance
        edges.append(
            _edge(claim_id, source, span, stance, "dual_checked", _neutral_rationale(wording, stance), second, call_id)
        )
    return edges, rejected


def _model_edges(
    claims: list[_ClaimText], source: _Source, llm: LLMClient, prompt: PromptSpec, model: str | None, effort: Effort
) -> tuple[list[EvidenceEdge], list[RejectedEvidenceEdge], list[LLMCallRecord]]:
    edges: list[EvidenceEdge] = []
    rejected: list[RejectedEvidenceEdge] = []
    calls: list[LLMCallRecord] = []
    selected = [(item, found) for item in claims if (found := closest_passages(item.reading, source.passages))]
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
    return edges, rejected, calls


def _streams(edges: list[EvidenceEdge]) -> int:
    known = {edge.cluster_id for edge in edges if edge.cluster_id is not None}
    return len(known) or int(bool(edges))


def _overall_stance(edges: list[EvidenceEdge], subject_cluster: str | None) -> EvidenceStance:
    readings: set[EvidenceStance] = set()
    for edge in edges:
        if edge.cluster_id is not None and edge.cluster_id == subject_cluster:
            continue
        readings.add(edge.stance)
        if edge.checkers_disagree and edge.second_checker_stance is not None:
            readings.add(edge.second_checker_stance)
    if EvidenceStance.CONFLICTING in readings or OPPOSITES <= readings:
        return EvidenceStance.CONFLICTING
    decided = readings & OPPOSITES
    return decided.pop() if decided else EvidenceStance.INSUFFICIENT


def _summarize(
    claim_id: str, edges: list[EvidenceEdge], subject_cluster: str | None, prior_checks: list[PriorFactCheckMatch]
) -> ClaimEvidenceSummary:
    ordered = sorted(edges, key=lambda edge: (edge.primary_hop_distance, edge.evidence_document_id, edge.evidence_quote_start))
    supporting = [edge for edge in ordered if edge.stance is EvidenceStance.SUPPORTED]
    contradicting = [edge for edge in ordered if edge.stance is EvidenceStance.CONTRADICTED]
    primary = SourceProximity.PRIMARY_DOCUMENT
    return ClaimEvidenceSummary(
        claim_id=claim_id,
        overall_stance=_overall_stance(ordered, subject_cluster),
        supporting_edges=supporting,
        contradicting_edges=contradicting,
        context_edges=[edge for edge in ordered if edge.stance not in OPPOSITES],
        supporting_independent_streams=_streams(supporting),
        contradicting_independent_streams=_streams(contradicting),
        has_primary_support=any(edge.source_proximity is primary for edge in supporting),
        has_primary_contradiction=any(edge.source_proximity is primary for edge in contradicting),
        any_checker_disagreement=any(edge.checkers_disagree for edge in ordered),
        prior_checks=prior_checks,
    )


def _run_notes(
    sources: list[_Source], subject_cluster: str | None, skipped_claims: int, used_model: bool, index_problem: str | None
) -> list[str]:
    notes = [MODEL_LIMITATION] if used_model else []
    if not sources:
        notes.append("No evidence documents were supplied, so no claim was compared with anything.")
    unplaced = sorted(item.document_id for item in sources if item.cluster_id is None)
    if unplaced:
        notes.append(
            "The independence of these documents was not checked, so together they never count as more than one stream: "
            f"{', '.join(unplaced)}."
        )
    same = sorted(item.document_id for item in sources if subject_cluster and item.cluster_id == subject_cluster)
    if same:
        notes.append(
            "These documents share an origin with the article being checked. Their passages are listed and their stream is "
            f"counted, but they do not affect the overall stance: {', '.join(same)}."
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
    if subject is None:
        raise EvidenceError("document_not_found", f"No stored document has the ID {subject_document_id}.")
    claims = _load_claims(store, subject_document_id, claims_run_id)
    report = coverage_report or latest_coverage_report(store, subject_document_id)
    clusters = {member: item.cluster_id for item in report.clusters for member in item.member_document_ids} if report else {}
    subject_cluster = clusters.get(subject_document_id)
    requested = set(evidence_document_ids)
    documents = [_stored_document(store, item) for item in sorted(requested - {subject_document_id})]
    own_copies = [item.document_id for item in documents if item.text_sha256 == subject.text_sha256]
    sources = [_load_source(store, item, report, clusters) for item in documents if item.document_id not in own_copies]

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
    for source in sources:
        if llm is None or prompt is None:
            edges.extend(edge for item in compared for edge in _rule_edges(item, source))
            continue
        accepted, refused, made = _model_edges(compared, source, llm, prompt, model, effort or DEFAULT_EFFORT)
        edges.extend(accepted)
        rejected.extend(refused)
        calls.extend(made)

    index_problem = None
    if claimreview_records is None:
        try:
            claimreview_records = configured_claimreview_records()
        except ClaimReviewError as exc:
            claimreview_records, index_problem = [], str(exc)
    prior = find_prior_checks(
        claims.claims, records=claimreview_records, store=store, subject_document_id=subject_document_id
    )
    served = ",".join(dict.fromkeys(call.served_model for call in calls))
    notes = _run_notes(sources, subject_cluster, len(claims.claims) - len(compared), llm is not None, index_problem)
    run = EvidenceRun(
        run_id="pending",
        subject_document_id=subject_document_id,
        claims_run_id=claims.run_id,
        coverage_report_id=report.report_id if report else None,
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
