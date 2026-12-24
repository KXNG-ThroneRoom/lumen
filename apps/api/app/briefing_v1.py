from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .audit import canonical_json
from .background import RECORD_KIND as BACKGROUND_RECORD_KIND
from .background import BackgroundContext, BackgroundRun, latest_background
from .claims.types import ExtractionRun
from .coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from .coverage import RULE_VERSION as INDEPENDENCE_RULE_VERSION
from .coverage import IndependenceReport
from .coverage.documents import CoverageError
from .coverage.matrix import CoverageMatrix, build_coverage_matrix
from .evidence import RECORD_KIND as EVIDENCE_RECORD_KIND
from .evidence import EvidenceRun, current_evidence_run
from .ingest import TEXT_PROVENANCE_NOTICE
from .screenshots import OCR_MODEL_DISAGREEMENT_WARNING, PROVENANCE_LABEL, SCREENSHOT_NOTICE, lookup_provenance
from .scoring_v3 import RULE_VERSION_V3, ScoredClaim, score_real_claims
from .storage import StorageError, Store, StoredDocument
from .unmentioned import RECORD_KIND as UNMENTIONED_RECORD_KIND
from .unmentioned import UnmentionedDetails, UnmentionedRun, has_other_reports, latest_run, not_compared

SCHEMA_VERSION = "lumen.briefing.v1"
RECORD_KIND = "briefing_v1"
CLAIMS_RECORD_KIND = "extraction_run"
EVENT_OPERATION = "briefing_generated"

NOTICE = (
    "Lumen exposes methods, evidence, claims, uncertainty, and provenance. It helps humans reason; it does not replace "
    "judgment. Unknown, unresolved, and contested are valid outcomes."
)
URL_PROVENANCE_NOTICE = (
    "Fetched from the address shown and archived unchanged. The title, author and date come from the page and were not verified."
)
BRIEFING_V1_LIMITATIONS: list[str] = [
    "Statuses and confidence bands describe single claims. Nothing here rates the article as a whole.",
    "A band shows what the published rules found in the documents listed. It is not the probability that a claim is true, "
    "and its point values have not been calibrated against real news.",
    "Only stored documents were compared. Evidence that was never added is not reflected.",
]
NO_CLAIMS = "No claims have been extracted from this document yet, so there is nothing to score."
NOT_COMPARED = "No other documents have been compared with these claims yet, so checkable claims stay unchecked."
NO_COVERAGE = "No related coverage has been compared, so nothing is known about how independent this account is."
UNMATCHED_STREAMS = (
    "No stored independence report covers every evidence document. Streams were grouped only for the evidence run, so no "
    "stream total and no coverage grid are shown."
)
NEWER_COVERAGE = "A newer independence report exists that these scores do not use. Run the analysis again to include it."
OLDER_COVERAGE_RULES = (
    "These sources were counted under older rules, which can count too many. Run the analysis again to count them under "
    "the current rules."
)
MATRIX_UNAVAILABLE = (
    "The coverage grid could not be built because the stored text of a compared document is missing or damaged."
)
_STALE_ONCE_COMPARED = "No claim has been checked against evidence at this stage"

_persist_lock = Lock()


class BriefingError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProvenanceReceipt(_Strict):
    document_id: str
    input_method: Literal["url", "manual_text"]
    raw_sha256: str
    text_sha256: str | None
    fetched_at: datetime
    url: str | None
    url_was_fetched: bool
    notice: str


class IndependenceSummary(_Strict):
    report_id: str | None
    total_articles: int = Field(ge=1)
    independent_evidence_streams: int | None = Field(ge=1)
    streams_may_be_too_high: bool = False
    warnings: list[str]


class DocumentBriefing(_Strict):
    schema_version: Literal["lumen.briefing.v1"] = SCHEMA_VERSION
    briefing_id: str
    notice: str = NOTICE
    limitations: list[str] = Field(min_length=1)
    limitations_ref: str = "LIMITATIONS.md"
    document: StoredDocument
    provenance_receipt: ProvenanceReceipt
    independence_summary: IndependenceSummary
    scored_claims: list[ScoredClaim]
    coverage_matrix: CoverageMatrix | None
    unmentioned_details: UnmentionedDetails | None = None
    background: BackgroundContext | None = None
    unresolved_questions: list[str]
    model_assisted: bool
    model_disclosures: list[str]
    rule_version: str = RULE_VERSION_V3
    audit_refs: list[str]
    ledger_verified: bool
    created_at: datetime


@dataclass(frozen=True)
class _Stages:
    claims: ExtractionRun | None
    evidence: EvidenceRun | None
    coverage: IndependenceReport | None
    notes: list[str]
    unmentioned: UnmentionedRun | None = None
    background: BackgroundRun | None = None

    @property
    def compared(self) -> bool:
        return self.evidence is not None and bool(self.evidence.evidence_document_ids)

    @property
    def streams_unmatched(self) -> bool:
        return self.compared and self.coverage is None

    @property
    def record_keys(self) -> list[tuple[str, str]]:
        found = [(CLAIMS_RECORD_KIND, self.claims.run_id)] if self.claims else []
        found.extend([(COVERAGE_RECORD_KIND, self.coverage.report_id)] if self.coverage else [])
        found.extend([(EVIDENCE_RECORD_KIND, self.evidence.run_id)] if self.evidence else [])
        found.extend([(UNMENTIONED_RECORD_KIND, self.unmentioned.run_id)] if self.unmentioned else [])
        found.extend([(BACKGROUND_RECORD_KIND, self.background.run_id)] if self.background else [])
        return found


def latest_claims(store: Store, document_id: str) -> ExtractionRun | None:
    runs = store.list_records(CLAIMS_RECORD_KIND, subject_id=document_id)
    return ExtractionRun.model_validate(runs[-1]) if runs else None


def _record(store: Store, kind: str, record_id: str, document_id: str, subject_field: str) -> dict[str, Any]:
    body = store.get_record(kind, record_id)
    if body is None or body.get(subject_field) != document_id:
        raise BriefingError("stage_not_found", f"No stored {kind} record with the ID {record_id} belongs to this document.")
    return body


def _load_stages(
    store: Store,
    document_id: str,
    claims_run_id: str | None,
    evidence_run_id: str | None,
    coverage_report_id: str | None,
    unmentioned_run_id: str | None,
    background_run_id: str | None,
) -> _Stages:
    if claims_run_id is None:
        claims = latest_claims(store, document_id)
    else:
        claims = ExtractionRun.model_validate(_record(store, CLAIMS_RECORD_KIND, claims_run_id, document_id, "document_id"))
    if evidence_run_id is not None:
        evidence: EvidenceRun | None = EvidenceRun.model_validate(
            _record(store, EVIDENCE_RECORD_KIND, evidence_run_id, document_id, "subject_document_id")
        )
    else:
        evidence = current_evidence_run(store, document_id, claims.run_id) if claims else None
    if evidence is not None and (claims is None or evidence.claims_run_id != claims.run_id):
        raise BriefingError("stage_mismatch", "The evidence run was made for a different claim list.")

    reports = store.list_records(COVERAGE_RECORD_KIND, subject_id=document_id)
    newest = reports[-1]["report_id"] if reports else None
    compared = evidence is not None and bool(evidence.evidence_document_ids)
    chosen = evidence.coverage_report_id if compared and evidence else coverage_report_id or newest
    if coverage_report_id is not None and chosen != coverage_report_id:
        raise BriefingError("stage_mismatch", "The evidence run used a different independence report.")
    coverage = (
        IndependenceReport.model_validate(_record(store, COVERAGE_RECORD_KIND, chosen, document_id, "subject_document_id"))
        if chosen
        else None
    )
    if not compared and evidence is not None and coverage is not None and evidence.coverage_report_id != coverage.report_id:
        evidence = None
    outdated = evidence_run_id is None and compared and newest is not None and newest != chosen
    unmentioned = None
    if unmentioned_run_id is not None:
        unmentioned = UnmentionedRun.model_validate(
            _record(store, UNMENTIONED_RECORD_KIND, unmentioned_run_id, document_id, "subject_document_id")
        )
        if coverage is None or unmentioned.coverage_report_id != coverage.report_id:
            raise BriefingError("stage_mismatch", "The comparison with other reports used a different independence report.")
    elif evidence_run_id is None and coverage is not None and evidence is not None and evidence.method == "model_assisted":
        unmentioned = latest_run(store, document_id, coverage.report_id)
    background = None
    if background_run_id is not None:
        background = BackgroundRun.model_validate(
            _record(store, BACKGROUND_RECORD_KIND, background_run_id, document_id, "subject_document_id")
        )
    elif evidence_run_id is None:
        background = latest_background(store, document_id)
    return _Stages(claims, evidence, coverage, [NEWER_COVERAGE] if outdated else [], unmentioned, background)


def _unmentioned(document_id: str, stages: _Stages) -> UnmentionedDetails:
    if stages.unmentioned is not None:
        return stages.unmentioned.result
    if not has_other_reports(document_id, stages.coverage):
        return not_compared("no_other_reports")
    used_a_model = stages.evidence is not None and stages.evidence.method == "model_assisted"
    return not_compared("not_stored" if used_a_model else "no_model")


def _is_screenshot(document: StoredDocument) -> bool:
    return document.metadata.get("provenance") == PROVENANCE_LABEL


def _screenshot_limitations(store: Store, document: StoredDocument) -> list[str]:
    if not _is_screenshot(document):
        return []
    found = lookup_provenance(store, document.document_id)
    warning = [OCR_MODEL_DISAGREEMENT_WARNING] if found.any_ocr_model_disagreement else []
    return list(dict.fromkeys([*warning, *found.limitations]))


def _provenance(document: StoredDocument) -> ProvenanceReceipt:
    fetched = document.input_method == "url"
    supplied_notice = SCREENSHOT_NOTICE if _is_screenshot(document) else TEXT_PROVENANCE_NOTICE
    return ProvenanceReceipt(
        document_id=document.document_id,
        input_method=document.input_method,
        raw_sha256=document.raw_sha256,
        text_sha256=document.text_sha256,
        fetched_at=document.fetched_at,
        url=document.final_url if fetched else document.metadata.get("unverified_user_supplied_url"),
        url_was_fetched=fetched,
        notice=URL_PROVENANCE_NOTICE if fetched else supplied_notice,
    )


def _independence(stages: _Stages) -> IndependenceSummary:
    report = stages.coverage
    if report is not None:
        older = report.rule_version != INDEPENDENCE_RULE_VERSION
        return IndependenceSummary(
            report_id=report.report_id,
            total_articles=report.total_articles,
            independent_evidence_streams=report.independent_evidence_streams,
            streams_may_be_too_high=report.independent_evidence_streams > 1 and (older or report.streams_may_be_too_high),
            warnings=[*([OLDER_COVERAGE_RULES] if older else []), *report.warnings],
        )
    if stages.evidence is not None and stages.compared:
        return IndependenceSummary(
            report_id=None,
            total_articles=1 + len(stages.evidence.evidence_document_ids),
            independent_evidence_streams=None,
            warnings=[UNMATCHED_STREAMS],
        )
    return IndependenceSummary(report_id=None, total_articles=1, independent_evidence_streams=1, warnings=[NO_COVERAGE])


def _numbered(numbers: list[int]) -> str:
    if len(numbers) == 1:
        return f"Claim {numbers[0]}"
    return f"Claims {', '.join(map(str, numbers[:-1]))} and {numbers[-1]}"


def _undecided_question(claim: ScoredClaim) -> str:
    if claim.supporting_quotes or claim.contradicting_quotes or claim.partial_quotes:
        return "only reports that share an origin with this article speak to it directly. What does an independent source say?"
    if claim.related_quotes:
        return "the related passages found do not settle it. Where could it be checked?"
    return "nothing compared so far supports or contradicts it. Where could it be checked?"


def _limited_support_question(claim: ScoredClaim) -> str:
    if claim.supporting_independent_streams == 1:
        return "only one independent source supports it. Is there another that did its own reporting?"
    return "the evidence found does not settle it. Which source addresses it most directly?"


def unresolved_questions(claims: list[ScoredClaim]) -> list[str]:
    questions = []
    unchecked = [number for number, claim in enumerate(claims, start=1) if claim.status == "unchecked"]
    if unchecked:
        questions.append(f"{_numbered(unchecked)}: what do other sources or primary documents say?")
    for number, claim in enumerate(claims, start=1):
        if claim.status == "not_checkable":
            continue
        flagged = {chip.dimension for chip in claim.evidence_state_vector if chip.state in ("flagged", "disagreed")}
        label = f"Claim {number}"
        confirmed_against = claim.contradicting_independent_streams - claim.unconfirmed_contradicting_streams
        if claim.supporting_independent_streams and confirmed_against > 0:
            questions.append(f"{label}: independent sources point both ways. What explains the difference?")
        elif claim.status == "contested":
            questions.append(f"{label}: an independent source has a passage that points both ways. What does it say in full?")
        elif claim.status == "contradicted":
            none = "none supports all of it" if claim.partial_independent_streams else "none supports it"
            questions.append(f"{label}: independent sources contradict it and {none}. Is there a primary record?")
        elif claim.status == "partly_contradicted":
            questions.append(f"{label}: other reports give a different figure for part of it. Which figure is current, and who counted?")
        elif claim.unconfirmed_contradicting_streams:
            questions.append(f"{label}: the model read a passage as possibly against it. What does the passage say in context?")
        elif claim.status == "other_count":
            questions.append(f"{label}: other reports give another count, which can also be true. What is the latest count?")
        elif claim.status == "partly_supported":
            questions.append(f"{label}: other sources support only part of it. Does any source cover all of it?")
        elif claim.status == "unknown":
            questions.append(f"{label}: {_undecided_question(claim)}")
        elif claim.status == "unresolved" and not flagged & {"anonymity", "missing_denominator", "checker_agreement"}:
            questions.append(f"{label}: {_limited_support_question(claim)}")
        if "anonymity" in flagged:
            questions.append(f"{label}: the source is not named. Who is making this claim, and how would they know?")
        if "missing_denominator" in flagged:
            questions.append(f"{label}: the figure has no comparison base. Compared with what, and over what period?")
        if "checker_agreement" in flagged:
            questions.append(f"{label}: the checkers read a passage differently. What does the passage say in context?")
    return questions


def _model_disclosures(stages: _Stages) -> list[str]:
    claims, evidence = stages.claims, stages.evidence
    if claims is None:
        return []
    found = []
    if claims.method == "model_assisted":
        found.append(
            f"Model-assisted: claims were proposed by {claims.model} (prompt {claims.prompt_id}, version "
            f"{claims.prompt_version}). Code checked every quote against the article."
        )
    if stages.compared and evidence is not None:
        if evidence.model:
            found.append(
                f"Model-assisted: evidence passages and stances were proposed by {evidence.model} (prompt "
                f"{evidence.prompt_id}, version {evidence.prompt_version}). Code checked every quote and a fixed-rule checker "
                "read each passage again."
            )
        else:
            found.append("Evidence passages were compared by fixed rules only. No model was called for that step.")
    if stages.unmentioned is not None and stages.unmentioned.result.model:
        result = stages.unmentioned.result
        found.append(
            f"Model-assisted: which sentences from other reports state something this article does not was proposed by "
            f"{result.model} (prompt {result.prompt_id}, version {result.prompt_version}). It returned sentence numbers and "
            "copied words. Code found the words shown as new in the quoted sentence, and at least one of them nowhere in the article, "
            "and dropped picks the model marked as already stated or only a small addition. "
            "Fixed rules chose the sentences offered and the order shown."
        )
    if stages.background is not None and stages.background.result.model:
        context = stages.background.result
        found.append(
            f"Model-assisted: the topics looked up in Wikipedia were proposed by {context.model} (prompt {context.prompt_id}, "
            f"version {context.prompt_version}). Code checked each topic and page against the article. The text shown is "
            "Wikipedia's own."
        )
    found.append(f"Confidence bands and statuses were set by fixed rules ({RULE_VERSION_V3}), never by a model.")
    return found


def _limitations(stages: _Stages, matrix: CoverageMatrix | None) -> list[str]:
    found = [*BRIEFING_V1_LIMITATIONS, *stages.notes]
    if stages.claims is None:
        found.append(NO_CLAIMS)
    elif not stages.compared:
        found.append(NOT_COMPARED)
    if stages.streams_unmatched:
        found.append(UNMATCHED_STREAMS)
    if stages.claims is not None:
        found.extend(
            item
            for item in stages.claims.limitations
            if not (stages.compared and item.startswith(_STALE_ONCE_COMPARED))
        )
    if stages.coverage is not None:
        found.extend(stages.coverage.limitations)
    if stages.evidence is not None:
        found.extend(stages.evidence.limitations)
    if matrix is not None:
        found.extend(matrix.limitations)
    return list(dict.fromkeys(found))


def _audit_refs(store: Store, document_id: str, stages: _Stages) -> list[str]:
    keys = stages.record_keys
    wanted = {record_id for _, record_id in keys}
    events: dict[str, str] = {}
    for event in store.events(subject_id=document_id):
        produced = event.metadata.get("run_id") or event.metadata.get("report_id")
        if event.operation == "document_stored":
            events.setdefault(document_id, event.event_hash)
        elif produced in wanted and event.operation != EVENT_OPERATION:
            events.setdefault(produced, event.event_hash)
    return [*(f"{kind}/{record_id}" for kind, record_id in keys), *(f"ledger_event/{digest}" for digest in events.values())]


def _coverage_grid(store: Store, stages: _Stages) -> tuple[CoverageMatrix | None, list[str]]:
    if stages.claims is None or stages.coverage is None or stages.coverage.total_articles < 2:
        return None, []
    try:
        return build_coverage_matrix(stages.claims, stages.coverage, stages.evidence, store), []
    except (CoverageError, StorageError, KeyError, OSError, UnicodeDecodeError):
        return None, [MATRIX_UNAVAILABLE]


def build_document_briefing(
    document_id: str,
    store: Store,
    *,
    claims_run_id: str | None = None,
    evidence_run_id: str | None = None,
    coverage_report_id: str | None = None,
    unmentioned_run_id: str | None = None,
    background_run_id: str | None = None,
    persist: bool = False,
) -> DocumentBriefing:
    document = store.get_document(document_id)
    if document is None:
        raise BriefingError("not_found", "No such document.")
    stages = _load_stages(
        store, document_id, claims_run_id, evidence_run_id, coverage_report_id, unmentioned_run_id, background_run_id
    )
    scored = score_real_claims(stages.claims, stages.evidence, stages.coverage) if stages.claims else []
    matrix, problems = _coverage_grid(store, stages)
    briefing = DocumentBriefing(
        briefing_id="pending",
        document=document.to_public(),
        provenance_receipt=_provenance(document),
        independence_summary=_independence(stages),
        scored_claims=scored,
        coverage_matrix=matrix,
        unmentioned_details=_unmentioned(document_id, stages),
        background=stages.background.result if stages.background else None,
        unresolved_questions=unresolved_questions(scored),
        model_assisted="model_assisted" in {run.method for run in (stages.claims, stages.evidence) if run is not None},
        model_disclosures=_model_disclosures(stages),
        limitations=[*_screenshot_limitations(store, document), *_limitations(stages, matrix), *problems],
        audit_refs=_audit_refs(store, document_id, stages),
        ledger_verified=store.verify_ledger().valid,
        created_at=datetime.now(timezone.utc),
    )
    content = briefing.model_dump(mode="json", exclude={"briefing_id", "created_at", "ledger_verified"})
    digest = sha256(canonical_json(content).encode("utf-8")).hexdigest()
    briefing = briefing.model_copy(update={"briefing_id": f"brief-{digest[:16]}"})
    if persist:
        return _persist(store, briefing, stages)
    recorded = store.get_record(RECORD_KIND, briefing.briefing_id)
    if recorded is None:
        return briefing
    return DocumentBriefing.model_validate(recorded).model_copy(update={"ledger_verified": briefing.ledger_verified})


def _persist(store: Store, briefing: DocumentBriefing, stages: _Stages) -> DocumentBriefing:
    with _persist_lock:
        stored = _store_briefing(store, briefing)
        if not _has_event(store, stored):
            _append_event(store, stored, stages)
    return stored.model_copy(update={"ledger_verified": briefing.ledger_verified})


def _store_briefing(store: Store, briefing: DocumentBriefing) -> DocumentBriefing:
    existing = store.get_record(RECORD_KIND, briefing.briefing_id)
    if existing is None:
        try:
            store.put_record(
                RECORD_KIND, briefing.briefing_id, briefing.model_dump(mode="json"), subject_id=briefing.document.document_id
            )
            return briefing
        except StorageError:
            existing = store.get_record(RECORD_KIND, briefing.briefing_id)
            if existing is None:
                raise
    return DocumentBriefing.model_validate(existing)


def _has_event(store: Store, briefing: DocumentBriefing) -> bool:
    return any(
        event.operation == EVENT_OPERATION and event.metadata.get("briefing_id") == briefing.briefing_id
        for event in store.events(subject_id=briefing.document.document_id)
    )


def _append_event(store: Store, briefing: DocumentBriefing, stages: _Stages) -> None:
    statuses: dict[str, int] = {}
    for claim in briefing.scored_claims:
        statuses[claim.status] = statuses.get(claim.status, 0) + 1
    store.append_event(
        operation=EVENT_OPERATION,
        reason="Scored each claim with the published rules and composed a briefing from stored records only.",
        input_payload={"stages": [list(key) for key in stages.record_keys]},
        output_payload={"briefing_id": briefing.briefing_id, "statuses": statuses},
        subject_id=briefing.document.document_id,
        metadata={
            "briefing_id": briefing.briefing_id,
            "schema_version": briefing.schema_version,
            "scoring_rule_version": briefing.rule_version,
            "statuses": statuses,
            "model_assisted": briefing.model_assisted,
            "record_refs": [
                store.record_ref(kind, record_id)
                for kind, record_id in [(RECORD_KIND, briefing.briefing_id), *stages.record_keys]
            ],
        },
    )
