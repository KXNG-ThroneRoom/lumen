"""FastAPI routes for Lumen's deterministic local backend core."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from functools import lru_cache

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from .audit import append_audit_event, create_genesis_event, verify_audit_chain

from .briefing import generate_briefing
from .briefing_v1 import BriefingError, DocumentBriefing, build_document_briefing
from .challenges import (
    CHALLENGE_LIMITATIONS,
    ChallengeError,
    ChallengeList,
    ChallengeRecord,
    ChallengeResolution,
    ChallengeSubmission,
    ResolutionRequest,
    list_challenges,
    resolve_challenge,
    submit_challenge,
)
from .claim_extraction import extract_claims
from .claims import EXTRACTION_LIMITATIONS, extract_claims as extract_article_claims
from .claims.types import ExtractionRun
from .coverage import (
    COVERAGE_LIMITATIONS,
    RECORD_KIND as COVERAGE_RECORD_KIND,
    RULE_VERSION as INDEPENDENCE_RULE_VERSION,
    CoverageError,
    CoverageLookup,
    CoverageRequest,
    CoverageResponse,
    IndependenceReport,
    analyze_coverage,
    current_coverage_report,
    failure_warnings,
    ingest_candidates,
)
from .evidence import (
    EVIDENCE_LIMITATIONS,
    RECORD_KIND as EVIDENCE_RECORD_KIND,
    EvidenceError,
    EvidenceLookup,
    EvidenceRequest,
    EvidenceRun,
    check_evidence,
)
from .llm import create_llm_client
from .llm.types import LLMClient, LLMError
from .contradiction import detect_contradictions
from .demo_fixtures import build_demo_fixture
from .ingest import (
    IngestError,
    TextIngestRequest,
    TextIngestResponse,
    UrlIngestPublicResponse,
    UrlIngestRequest,
    ingest_text,
    ingest_url,
    to_public,
)
from .manual_input import build_manual_ingest_response, normalize_manual_text
from .models import (
    AnalysisRequest,
    AnalysisResponse,
    Briefing,
    Claim,
    Contradiction,
    Evidence,
    EvidenceType,
    ManualIngestRequest,
    ManualIngestResponse,
    Source,
)

from .pipeline import AnalysisError, AnalyzeRequest, analyze_document
from .rhetoric import FRAMING_LIMITATIONS, FramingError, FramingLookup, FramingRequest, FramingRun, analyze_framing, load_framing_run
from .rhetoric import RECORD_KIND as FRAMING_RECORD_KIND
from .scoring import apply_scoring
from .screenshots import (
    ProvenanceLookup,
    ScreenshotError,
    ScreenshotIngestRequest,
    ScreenshotIngestResponse,
    default_ocr_extractor,
    ingest_screenshot_request,
    lookup_provenance,
    shows_only_a_headline,
)
from .source_graph import build_source_graph
from .storage import LedgerEvent, Store, StoredDocument, default_data_dir

app = FastAPI(
    title="Lumen API",
    version="0.4.0",
    description="Deterministic local claim/evidence primitives. Not a final authority on reality.",
)


LIMITATIONS = [
    "Local deterministic MVP only; no real-time ingestion.",
    "No LLM calls, no paid APIs, and no production intelligence reliability claims.",
    "Confidence values expose method signals and uncertainty; they are not truth verdicts.",
]

def _with_audit_timestamp(ledger, timestamp: datetime | None):
    if timestamp is None:
        return ledger
    return [event.model_copy(update={"timestamp": timestamp}) for event in ledger]


def _assemble_analysis(
    *,
    topic: str,
    claims: list[Claim],
    evidence: list[Evidence],
    sources: list[Source],
    mode: str = "fixture_demo",
    fixture_timestamp: datetime | None = None,
) -> AnalysisResponse:
    graph = build_source_graph(sources)
    contradictions = cast(list[Contradiction], detect_contradictions(claims))

    evidence_by_claim: dict[str, list[Evidence]] = {claim.id: [] for claim in claims}
    for item in evidence:
        if item.claim_id and item.claim_id in evidence_by_claim:
            evidence_by_claim[item.claim_id].append(item)
    # If fixture evidence is not claim-bound, keep it available for the sample's contested claims.
    if evidence and not any(item.claim_id for item in evidence):
        for claim in claims:
            evidence_by_claim[claim.id] = evidence

    contradiction_counts = {claim.id: 0 for claim in claims}
    for contradiction in contradictions:
        for claim_id in contradiction.claim_ids:
            contradiction_counts[claim_id] = contradiction_counts.get(claim_id, 0) + 1

    scored_claims = [
        apply_scoring(claim, evidence_by_claim.get(claim.id, []), graph, contradiction_counts.get(claim.id, 0))
        for claim in claims
    ]

    ledger = [create_genesis_event()]
    append_audit_event(
        ledger,
        operation="claim_extracted",
        reason="Represent local input or fixture claims as inspectable claim objects.",
        input_payload={"topic": topic},
        output_payload=[claim.model_dump(mode="json") for claim in scored_claims],
    )
    append_audit_event(
        ledger,
        operation="source_graph_built",
        reason="Track wire/citation dependency and source independence notes.",
        input_payload=[source.model_dump(mode="json") for source in sources],
        output_payload=graph.model_dump(mode="json"),
    )
    append_audit_event(
        ledger,
        operation="contradiction_detected",
        reason="Expose deterministic fixture contradictions without resolving them as final truth.",
        input_payload=[claim.model_dump(mode="json") for claim in scored_claims],
        output_payload=[item.model_dump(mode="json") for item in contradictions],
    )
    score_event = append_audit_event(
        ledger,
        operation="score_assigned",
        reason="Apply documented deterministic confidence rules with visible reasons.",
        input_payload=[claim.id for claim in scored_claims],
        output_payload=[{"id": claim.id, "score": claim.confidence_score, "status": claim.status} for claim in scored_claims],
    )
    scored_claims = [claim.model_copy(update={"audit_reference": score_event.event_hash}) for claim in scored_claims]
    evidence = [item.model_copy(update={"audit_reference": score_event.event_hash}) for item in evidence]

    briefing = cast(
        Briefing,
        generate_briefing(
            topic=topic,
            claims=scored_claims,
            evidence=evidence,
            contradictions=contradictions,
            audit_reference=ledger[-1].event_hash,
        ),
    )
    if fixture_timestamp is not None:
        briefing = briefing.model_copy(update={"generated_at": fixture_timestamp})
    append_audit_event(
        ledger,
        operation="briefing_generated",
        reason="Generate deterministic briefing with limitations and audit reference.",
        input_payload=[claim.model_dump(mode="json") for claim in scored_claims],
        output_payload=briefing.model_dump(mode="json"),
    )

    ledger = _with_audit_timestamp(ledger, fixture_timestamp)
    verification = verify_audit_chain(ledger)
    return AnalysisResponse(
        mode=mode,  # type: ignore[arg-type]
        topic=topic,
        claims=scored_claims,
        evidence=evidence,
        sources=sources,
        source_graph=graph,
        contradictions=contradictions,
        briefing=briefing,
        audit_trail=ledger,
        audit_events=ledger,
        audit_verification=verification,
        limitations=LIMITATIONS,
        limitations_ref="LIMITATIONS.md",
    )


def build_sample_analysis() -> AnalysisResponse:
    fixture = build_demo_fixture()
    return _assemble_analysis(
        topic=fixture.topic,
        claims=fixture.claims,
        evidence=fixture.evidence,
        sources=fixture.sources,
        mode="fixture_demo",
        fixture_timestamp=fixture.fixture_timestamp,
    )


def _evidence_from_local_input(claims: list[Claim], source_id: str) -> tuple[list[Claim], list[Evidence]]:
    enriched_claims: list[Claim] = []
    evidence: list[Evidence] = []
    for claim in claims:
        evidence_id = f"ev-{claim.id}-local-input"
        evidence.append(
            Evidence(
                id=evidence_id,
                claim_id=claim.id,
                source_id=source_id,
                evidence_type=EvidenceType.NAMED_SOURCE,
                summary="User supplied local text containing this claim; no external retrieval or verification was performed.",
                quote=claim.raw_claim_text,
                provenance="local_user_input",
                proximity="source_text",
                timestamp_quality="not_applicable",
                limitations=["Local user input is evidence that the claim was supplied, not evidence that the claim is true."],
            )
        )
        enriched_claims.append(claim.model_copy(update={"evidence_refs": [evidence_id]}))
    return enriched_claims, evidence


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "lumen-api",
        "version": "0.4.0",
        "deterministic": True,
        "doctrine": "methods over conclusions; more informed humans, not a new oracle",
        "limitations": LIMITATIONS,
    }


@app.get("/sample", response_model=AnalysisResponse)
def sample() -> AnalysisResponse:
    return build_sample_analysis()


@app.post("/analyze", response_model=AnalysisResponse)
def analyze(request: AnalysisRequest) -> AnalysisResponse:
    extraction = extract_claims(request.text, source_document_id="user-input")
    source = Source(
        id="src-user-input",
        name=request.source_name,
        source_type="user_supplied_text",
        independence_notes=["User supplied one local text input; independence is not established."],
    )
    claims, evidence = _evidence_from_local_input(extraction.claims, source.id)
    return _assemble_analysis(topic=request.topic, claims=claims, evidence=evidence, sources=[source], mode="local_input")


@app.post("/ingest/manual", response_model=ManualIngestResponse)
def ingest_manual(request: ManualIngestRequest) -> ManualIngestResponse:
    analysis = analyze(
        AnalysisRequest(
            text=normalize_manual_text(request.raw_text),
            topic=request.title,
            source_name=request.source_name,
        )
    )
    return build_manual_ingest_response(request, analysis=analysis)


@app.get("/audit/verify")
def audit_verify() -> dict[str, object]:
    analysis = build_sample_analysis()
    return analysis.audit_verification.model_dump(mode="json")


@lru_cache(maxsize=1)
def _default_store() -> Store:
    return Store(default_data_dir())


def get_store() -> Store:
    """FastAPI dependency; tests override it with a temporary store."""

    return _default_store()


# Failures the caller can fix by changing the input return 422; upstream site problems return 502.
_CALLER_FIXABLE = {"invalid_url", "blocked_url", "not_html", "no_main_text", "too_short", "unsupported_content_type"}


@app.post("/ingest/url", response_model=UrlIngestPublicResponse)
def ingest_url_route(request: UrlIngestRequest, store: Store = Depends(get_store)) -> UrlIngestPublicResponse:
    try:
        return to_public(ingest_url(request.url, store=store))
    except IngestError as exc:
        raise HTTPException(
            status_code=422 if exc.code in _CALLER_FIXABLE else 502,
            detail={
                "code": exc.code,
                "stage": exc.stage,
                "message": exc.message,
                "upstream_status": exc.status_code,
                "next_step": "Lumen does not bypass paywalls or logins. If you have the article text, you can submit it yourself through POST /ingest/text.",
            },
        ) from exc


_PRIVATE_INPUT_PATHS = ("/ingest/text", "/ingest/screenshot", "/challenges")


@app.exception_handler(RequestValidationError)
async def validation_error_without_submitted_text(request: Request, exc: RequestValidationError) -> Response:
    if not request.url.path.startswith(_PRIVATE_INPUT_PATHS):
        return await request_validation_exception_handler(request, exc)
    issues = [{"type": item["type"], "loc": list(item["loc"]), "msg": item["msg"]} for item in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": issues})


@app.post("/ingest/text", response_model=TextIngestResponse)
def ingest_text_route(request: TextIngestRequest, store: Store = Depends(get_store)) -> TextIngestResponse:
    try:
        return ingest_text(store=store, **request.model_dump())
    except IngestError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "stage": exc.stage, "message": exc.message},
        ) from exc


@app.post("/ingest/screenshot", response_model=ScreenshotIngestResponse)
def ingest_screenshot_route(
    request: ScreenshotIngestRequest, store: Store = Depends(get_store)
) -> ScreenshotIngestResponse:
    try:
        return ingest_screenshot_request(request, store, ocr_extractor=default_ocr_extractor())
    except ScreenshotError as exc:
        raise HTTPException(
            status_code=422, detail={"code": exc.code, "stage": "validate", "message": exc.message}
        ) from exc


@app.get("/documents/{document_id}/provenance", response_model=ProvenanceLookup)
def get_document_provenance(document_id: str, store: Store = Depends(get_store)) -> ProvenanceLookup:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    return lookup_provenance(store, document_id)


@app.get("/documents/{document_id}")
def get_document(document_id: str, store: Store = Depends(get_store)) -> dict[str, object]:
    document: StoredDocument | None = store.get_document(document_id)
    if document is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    events: list[LedgerEvent] = store.events(subject_id=document_id)
    return {
        "document": document.to_public().model_dump(mode="json"),
        "audit_events": [event.model_dump(mode="json") for event in events],
    }


@app.get("/ledger/verify")
def ledger_verify(store: Store = Depends(get_store)) -> dict[str, object]:
    return store.verify_ledger().model_dump(mode="json")


@lru_cache(maxsize=1)
def _default_llm() -> LLMClient:
    return create_llm_client(store=_default_store())


def get_llm() -> LLMClient:
    """FastAPI dependency; tests override it with a fake model client."""

    try:
        return _default_llm()
    except (LLMError, ValueError) as exc:
        code = exc.code if isinstance(exc, LLMError) else "invalid_configuration"
        raise HTTPException(
            status_code=503,
            detail={"code": code, "stage": "configuration", "message": str(exc)},
        ) from exc


_LLM_STATUS = {"no_credentials": 503, "rate_limited": 503, "overloaded": 503, "refused": 422}
_ANALYSIS_STATUS = {
    "not_found": 404,
    "not_extracted": 404,
    "related_document_not_found": 422,
    "evidence_document_not_found": 422,
    "stored_text_unavailable": 422,
}


@app.post("/documents/{document_id}/claims", response_model=ExtractionRun)
def extract_document_claims(
    document_id: str,
    store: Store = Depends(get_store),
    llm: LLMClient = Depends(get_llm),
) -> ExtractionRun:
    """Model-assisted claim extraction. Every accepted claim quotes the article exactly."""

    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    text = store.get_blob(document.text_sha256).decode("utf-8")
    try:
        return extract_article_claims(
            text, document_id=document_id, llm=llm, store=store, headline_only=shows_only_a_headline(document)
        )
    except LLMError as exc:
        store.append_event(
            operation="claims_extraction_failed",
            reason="The model-assisted claim extraction step did not complete.",
            input_payload={"text_sha256": document.text_sha256},
            output_payload={"code": exc.code},
            subject_id=document_id,
            metadata={"code": exc.code},
        )
        raise HTTPException(
            status_code=_LLM_STATUS.get(exc.code, 502),
            detail={"code": exc.code, "stage": "claims", "message": exc.message},
        ) from exc


@app.get("/documents/{document_id}/claims")
def get_document_claims(document_id: str, store: Store = Depends(get_store)) -> dict[str, object]:
    runs = store.list_records("extraction_run", subject_id=document_id)
    if not runs:
        raise HTTPException(status_code=404, detail={"code": "not_extracted", "message": "No claims have been extracted for this document yet."})
    return {"latest": runs[-1], "run_count": len(runs), "limitations": EXTRACTION_LIMITATIONS}


@app.post("/documents/{document_id}/coverage", response_model=CoverageResponse)
def analyze_document_coverage(
    document_id: str, request: CoverageRequest, store: Store = Depends(get_store)
) -> CoverageResponse:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    for related_id in request.related_document_ids:
        related = store.get_document(related_id)
        if related is None or related.text_sha256 is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "related_document_not_found",
                    "stage": "coverage",
                    "message": f"No stored document with text has the ID {related_id}.",
                },
            )
    ingested = ingest_candidates(sorted(request.related_urls), lambda url: ingest_url(url, store=store))
    report = analyze_coverage(
        document_id,
        [*request.related_document_ids, *ingested.document_ids],
        store,
        discover=request.discover,
        max_candidates=request.max_candidates,
        extra_warnings=failure_warnings(ingested.failed),
    )
    return CoverageResponse(**report.model_dump(), failed_urls=ingested.failed)


@app.get("/documents/{document_id}/coverage", response_model=CoverageLookup)
def get_document_coverage(document_id: str, store: Store = Depends(get_store)) -> CoverageLookup:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    reports = store.list_records(COVERAGE_RECORD_KIND, subject_id=document_id)
    latest = IndependenceReport.model_validate(reports[-1]) if reports else None
    return CoverageLookup(
        latest=latest,
        rules_outdated=latest is not None and latest.rule_version != INDEPENDENCE_RULE_VERSION,
        report_count=len(reports),
        limitations=COVERAGE_LIMITATIONS,
    )


@app.post("/documents/{document_id}/evidence", response_model=EvidenceRun)
def check_document_evidence(
    document_id: str, request: EvidenceRequest, store: Store = Depends(get_store)
) -> EvidenceRun:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    evidence_ids = list(request.evidence_document_ids)
    if not evidence_ids and request.use_latest_coverage:
        try:
            report = current_coverage_report(store, document_id)
        except CoverageError as exc:
            raise HTTPException(
                status_code=422, detail={"code": exc.code, "stage": "coverage", "message": exc.message}
            ) from exc
        evidence_ids = [item for item in report.analyzed_document_ids if item != document_id] if report else []
    llm: LLMClient | None = None
    if not request.deterministic_only:
        llm = app.dependency_overrides.get(get_llm, get_llm)()
    try:
        return check_evidence(document_id, evidence_ids, store, llm=llm, model=request.model, effort=request.effort)
    except EvidenceError as exc:
        raise HTTPException(
            status_code=404 if exc.code == "not_extracted" else 422,
            detail={"code": exc.code, "stage": "evidence", "message": exc.message},
        ) from exc
    except LLMError as exc:
        store.append_event(
            operation="evidence_check_failed",
            reason="The model-assisted evidence step did not complete.",
            input_payload={"evidence_document_ids": sorted(set(evidence_ids))},
            output_payload={"code": exc.code},
            subject_id=document_id,
            metadata={"code": exc.code},
        )
        raise HTTPException(
            status_code=_LLM_STATUS.get(exc.code, 502),
            detail={"code": exc.code, "stage": "evidence", "message": exc.message},
        ) from exc


@app.get("/documents/{document_id}/evidence", response_model=EvidenceLookup)
def get_document_evidence(document_id: str, store: Store = Depends(get_store)) -> EvidenceLookup:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    runs = store.list_records(EVIDENCE_RECORD_KIND, subject_id=document_id)
    return EvidenceLookup(
        latest=EvidenceRun.model_validate(runs[-1]) if runs else None,
        run_count=len(runs),
        limitations=EVIDENCE_LIMITATIONS,
    )


@app.post("/documents/{document_id}/framing", response_model=FramingRun)
def analyze_document_framing(
    document_id: str,
    request: FramingRequest = Body(default_factory=FramingRequest),
    store: Store = Depends(get_store),
) -> FramingRun:
    try:
        return analyze_framing(
            document_id, store, open_model=app.dependency_overrides.get(get_llm, get_llm), **request.model_dump()
        )
    except FramingError as exc:
        raise HTTPException(status_code=404, detail={"code": exc.code, "stage": "framing", "message": exc.message}) from exc
    except LLMError as exc:
        store.append_event(
            operation="framing_analysis_failed",
            reason="The model-assisted framing step did not complete.",
            input_payload={"document_id": document_id},
            output_payload={"code": exc.code},
            subject_id=document_id,
            metadata={"code": exc.code},
        )
        raise HTTPException(
            status_code=_LLM_STATUS.get(exc.code, 502),
            detail={"code": exc.code, "stage": "framing", "message": exc.message},
        ) from exc


@app.get("/documents/{document_id}/framing", response_model=FramingLookup)
def get_document_framing(document_id: str, store: Store = Depends(get_store)) -> FramingLookup:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    runs = store.list_records(FRAMING_RECORD_KIND, subject_id=document_id)
    return FramingLookup(
        latest=load_framing_run(runs[-1]) if runs else None,
        run_count=len(runs),
        limitations=FRAMING_LIMITATIONS,
    )


@app.post("/documents/{document_id}/analyze", response_model=DocumentBriefing)
def analyze_stored_document(
    document_id: str,
    request: AnalyzeRequest = Body(default_factory=AnalyzeRequest),
    store: Store = Depends(get_store),
) -> DocumentBriefing:
    if store.get_document(document_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "No such document."})
    try:
        return analyze_document(
            document_id, store, llm_factory=app.dependency_overrides.get(get_llm, get_llm), **request.model_dump()
        )
    except AnalysisError as exc:
        raise HTTPException(
            status_code={**_LLM_STATUS, **_ANALYSIS_STATUS}.get(exc.code, 502),
            detail={"code": exc.code, "stage": exc.stage, "message": exc.message},
        ) from exc


@app.get("/documents/{document_id}/briefing", response_model=DocumentBriefing)
def get_document_briefing(document_id: str, store: Store = Depends(get_store)) -> DocumentBriefing:
    try:
        return build_document_briefing(document_id, store)
    except BriefingError as exc:
        raise HTTPException(
            status_code=404 if exc.code == "not_found" else 409, detail={"code": exc.code, "message": exc.message}
        ) from exc


@app.post("/challenges", response_model=ChallengeRecord)
def submit_challenge_route(request: ChallengeSubmission, store: Store = Depends(get_store)) -> ChallengeRecord:
    try:
        return submit_challenge(request, store)
    except ChallengeError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from exc


@app.get("/challenges", response_model=ChallengeList)
def list_challenges_route(
    document_id: str | None = None, target_id: str | None = None, store: Store = Depends(get_store)
) -> ChallengeList:
    found = list_challenges(store, subject_document_id=document_id, target_id=target_id)
    return ChallengeList(challenges=found, total=len(found), limitations=CHALLENGE_LIMITATIONS)


@app.post("/challenges/{challenge_id}/resolve", response_model=ChallengeResolution)
def resolve_challenge_route(
    challenge_id: str, request: ResolutionRequest, store: Store = Depends(get_store)
) -> ChallengeResolution:
    try:
        return resolve_challenge(challenge_id, request, store)
    except ChallengeError as exc:
        raise HTTPException(
            status_code=409 if exc.code == "idempotency_key_reused" else 404,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
