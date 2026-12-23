from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import httpx
from pydantic import Field

from .briefing_v1 import DocumentBriefing, build_document_briefing, latest_claims
from .claims import extract_claims
from .claims.types import ExtractionRun
from .coverage import CoverageRequest, IndependenceReport, analyze_coverage, failure_warnings, ingest_candidates
from .evidence import RECORD_KIND as EVIDENCE_RECORD_KIND
from .evidence import (
    RULE_VERSION as EVIDENCE_RULE_VERSION,
    ClaimReviewError,
    EvidenceError,
    EvidenceRun,
    check_evidence,
    latest_coverage_report,
)
from .evidence.check import DEFAULT_EFFORT, PROMPT_ID
from .evidence.claimreview import configured_claimreview_records, find_prior_checks
from .fetch import Resolver
from .ingest import ingest_url
from .llm.prompts import load_prompt
from .llm.types import Effort, LLMClient, LLMError
from .storage import Store, StoredDocument


class AnalysisError(Exception):
    def __init__(self, code: str, stage: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.message = message


class AnalyzeRequest(CoverageRequest):
    deterministic_only: bool = False
    model: str | None = Field(default=None, min_length=1, max_length=200)
    effort: Effort | None = None


def _model_failure(
    store: Store, document_id: str, operation: str, stage: str, payload: dict[str, Any], error: LLMError
) -> AnalysisError:
    store.append_event(
        operation=operation,
        reason=f"The model-assisted {stage} step of an analysis did not complete.",
        input_payload=payload,
        output_payload={"code": error.code},
        subject_id=document_id,
        metadata={"code": error.code},
    )
    return AnalysisError(error.code, stage, error.message)


def _claims_stage(
    document: StoredDocument, store: Store, llm: LLMClient | None, model: str | None, effort: Effort | None
) -> ExtractionRun:
    recorded = latest_claims(store, document.document_id)
    if recorded is not None:
        return recorded
    if llm is None:
        raise AnalysisError(
            "not_extracted", "claims", "No claims have been extracted for this document yet, and that step needs a model."
        )
    text = store.get_blob(str(document.text_sha256)).decode("utf-8")
    try:
        return extract_claims(
            text, document_id=document.document_id, llm=llm, model=model, effort=effort or DEFAULT_EFFORT, store=store
        )
    except LLMError as exc:
        payload = {"text_sha256": document.text_sha256}
        raise _model_failure(store, document.document_id, "claims_extraction_failed", "claims", payload, exc) from exc


def _coverage_stage(
    document_id: str,
    store: Store,
    related_document_ids: Iterable[str],
    related_urls: Iterable[str],
    discover: bool,
    max_candidates: int,
    discovery_client: httpx.Client | None,
    fetch_transport: httpx.BaseTransport | None,
    fetch_resolver: Resolver | None,
) -> IndependenceReport | None:
    related, urls = list(related_document_ids), sorted(related_urls)
    if not related and not urls and not discover:
        return latest_coverage_report(store, document_id)
    for related_id in related:
        stored = store.get_document(related_id)
        if stored is None or stored.text_sha256 is None:
            raise AnalysisError(
                "related_document_not_found", "coverage", f"No stored document with text has the ID {related_id}."
            )
    ingested = ingest_candidates(
        urls, lambda url: ingest_url(url, store=store, transport=fetch_transport, resolver=fetch_resolver)
    )
    return analyze_coverage(
        document_id,
        [*related, *ingested.document_ids],
        store,
        discover=discover,
        discovery_client=discovery_client,
        fetch_transport=fetch_transport,
        fetch_resolver=fetch_resolver,
        max_candidates=max_candidates,
        extra_warnings=failure_warnings(ingested.failed),
    )


def _recorded_model_run(
    store: Store,
    claims: ExtractionRun,
    report: IndependenceReport,
    evidence_ids: list[str],
    model: str | None,
    effort: Effort | None,
) -> EvidenceRun | None:
    try:
        records = configured_claimreview_records()
    except ClaimReviewError:
        return None
    prior = find_prior_checks(claims.claims, records=records, store=store, subject_document_id=claims.document_id)
    prompt_sha256 = load_prompt(PROMPT_ID).sha256
    settings = {(model, effort or DEFAULT_EFFORT, prompt_sha256)}
    for body in reversed(store.list_records(EVIDENCE_RECORD_KIND, subject_id=claims.document_id)):
        run = EvidenceRun.model_validate(body)
        used = {(call.requested_model, call.params.get("effort"), call.prompt_sha256) for call in run.llm_calls}
        if (
            (run.claims_run_id, run.coverage_report_id, run.rule_version, run.method)
            == (claims.run_id, report.report_id, EVIDENCE_RULE_VERSION, "model_assisted")
            and used == settings
            and set(run.evidence_document_ids) == set(evidence_ids)
            and all(item.prior_checks == prior.get(item.claim_id, []) for item in run.claim_summaries)
        ):
            return run
    return None


def _evidence_stage(
    document: StoredDocument,
    store: Store,
    claims: ExtractionRun,
    report: IndependenceReport | None,
    llm: LLMClient | None,
    model: str | None,
    effort: Effort | None,
) -> EvidenceRun:
    related = [item for item in report.analyzed_document_ids if item != document.document_id] if report else []
    active = llm if related else None
    if active is not None and report is not None:
        distinct = [
            item
            for item in related
            if (stored := store.get_document(item)) is not None and stored.text_sha256 != document.text_sha256
        ]
        requested_model = model or getattr(active, "default_model", None)
        recorded = _recorded_model_run(store, claims, report, distinct, requested_model, effort)
        if recorded is not None:
            return recorded
    try:
        return check_evidence(
            document.document_id,
            related,
            store,
            llm=active,
            model=model,
            effort=effort,
            claims_run_id=claims.run_id,
            coverage_report=report,
        )
    except EvidenceError as exc:
        raise AnalysisError(exc.code, "evidence", exc.message) from exc
    except LLMError as exc:
        payload = {"evidence_document_ids": sorted(related)}
        raise _model_failure(store, document.document_id, "evidence_check_failed", "evidence", payload, exc) from exc


def analyze_document(
    document_id: str,
    store: Store,
    llm: LLMClient | None = None,
    *,
    related_document_ids: Iterable[str] = (),
    related_urls: Iterable[str] = (),
    discover: bool = False,
    max_candidates: int = 5,
    deterministic_only: bool = False,
    model: str | None = None,
    effort: Effort | None = None,
    discovery_client: httpx.Client | None = None,
    fetch_transport: httpx.BaseTransport | None = None,
    fetch_resolver: Resolver | None = None,
) -> DocumentBriefing:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise AnalysisError("not_found", "document", "No such document.")
    active = None if deterministic_only else llm
    claims = _claims_stage(document, store, active, model, effort)
    report = _coverage_stage(
        document_id,
        store,
        related_document_ids,
        related_urls,
        discover,
        max_candidates,
        discovery_client,
        fetch_transport,
        fetch_resolver,
    )
    evidence = _evidence_stage(document, store, claims, report, active, model, effort)
    return build_document_briefing(
        document_id,
        store,
        claims_run_id=claims.run_id,
        evidence_run_id=evidence.run_id,
        coverage_report_id=report.report_id if report else None,
    )
