from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from functools import cache, partial
from threading import Lock
from typing import Any

import httpx
from pydantic import Field

from .background import (
    BackgroundRun,
    background_enabled,
    latest_background,
    look_up_background,
    record_failed_background,
    reusable_background,
)
from .briefing_v1 import DocumentBriefing, build_document_briefing, latest_claims
from .claims import extract_claims
from .claims.extract import DEFAULT_EFFORT as EXTRACTION_EFFORT
from .claims.types import ExtractionRun
from .coverage import (
    CoverageError,
    CoverageRequest,
    IndependenceReport,
    analyze_coverage,
    current_coverage_report,
    failure_warnings,
    ingest_candidates,
)
from .coverage.discovery import DEFAULT_MAX_CANDIDATES, read_together
from .evidence import RECORD_KIND as EVIDENCE_RECORD_KIND
from .evidence import (
    RULE_VERSION as EVIDENCE_RULE_VERSION,
    ClaimReviewError,
    EvidenceError,
    EvidenceRun,
    check_evidence,
    keep_evidence_current,
)
from .evidence.check import DEFAULT_EFFORT, PROMPT_ID
from .evidence.claimreview import configured_claimreview_records, find_prior_checks
from .fetch import Resolver
from .ingest import fetch_page, ingest_url
from .llm import configured_model
from .llm.prompts import load_prompt
from .llm.types import Effort, LLMClient, LLMError
from .screenshots import shows_only_a_headline
from .storage import Store, StoredDocument
from .unmentioned import (
    UnmentionedRun,
    compare_with_other_reports,
    has_other_reports,
    keep_run,
    prepare_comparison,
    record_failed_comparison,
    recorded_run,
)

OpenModel = Callable[[], LLMClient]
MAX_COMPARISONS_AT_ONCE = 8
_comparison_pool = ThreadPoolExecutor(max_workers=MAX_COMPARISONS_AT_ONCE, thread_name_prefix="lumen-comparison")
_background_pool = ThreadPoolExecutor(max_workers=MAX_COMPARISONS_AT_ONCE, thread_name_prefix="lumen-background-topics")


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
    document: StoredDocument, store: Store, open_model: OpenModel | None, model: str | None, effort: Effort | None
) -> ExtractionRun:
    recorded = latest_claims(store, document.document_id)
    if recorded is not None:
        return recorded
    if open_model is None:
        raise AnalysisError(
            "not_extracted", "claims", "No claims have been extracted for this document yet, and that step needs a model."
        )
    llm = open_model()
    text = store.get_blob(str(document.text_sha256)).decode("utf-8")
    try:
        return extract_claims(
            text,
            document_id=document.document_id,
            llm=llm,
            model=model,
            effort=effort or EXTRACTION_EFFORT,
            store=store,
            headline_only=shows_only_a_headline(document),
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
        try:
            return current_coverage_report(store, document_id)
        except CoverageError as exc:
            raise AnalysisError(exc.code, "coverage", exc.message) from exc
    for related_id in related:
        stored = store.get_document(related_id)
        if stored is None or stored.text_sha256 is None:
            raise AnalysisError(
                "related_document_not_found", "coverage", f"No stored document with text has the ID {related_id}."
            )
    pages = read_together(urls, partial(fetch_page, transport=fetch_transport, resolver=fetch_resolver))
    ingested = ingest_candidates(urls, lambda url: ingest_url(url, store=store, page=pages[url]))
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
    any_model: bool = False,
) -> EvidenceRun | None:
    try:
        records = configured_claimreview_records()
    except ClaimReviewError:
        return None
    prior = find_prior_checks(claims.claims, records=records, store=store, subject_document_id=claims.document_id)
    prompt_sha256 = load_prompt(PROMPT_ID).sha256
    for body in reversed(store.list_records(EVIDENCE_RECORD_KIND, subject_id=claims.document_id)):
        run = EvidenceRun.model_validate(body)
        used = {(call.requested_model, call.params.get("effort"), call.prompt_sha256) for call in run.llm_calls}
        settings = {(name if any_model else model, effort or DEFAULT_EFFORT, prompt_sha256) for name, _, _ in used}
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
    open_model: OpenModel | None,
    default_model: str | None,
    model: str | None,
    effort: Effort | None,
) -> EvidenceRun:
    related = [item for item in report.analyzed_document_ids if item != document.document_id] if report else []

    def recorded(name: str | None, any_model: bool = False) -> EvidenceRun | None:
        if report is None:
            return None
        distinct = [
            item
            for item in related
            if (stored := store.get_document(item)) is not None and stored.text_sha256 != document.text_sha256
        ]
        return _recorded_model_run(store, claims, report, distinct, name, effort, any_model)

    active: LLMClient | None = None
    if open_model is not None and related:
        found = recorded(model or default_model)
        if found is not None:
            return found
        try:
            active = open_model()
        except Exception:
            found = recorded(None, any_model=True) if model is None else None
            if found is None:
                raise
            return found
        served_by_default = getattr(active, "default_model", None)
        found = recorded(served_by_default) if model is None and served_by_default != default_model else None
        if found is not None:
            return found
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
        found = recorded(None, any_model=True) if model is None and exc.code == "no_credentials" else None
        if found is not None:
            return found
        payload = {"evidence_document_ids": sorted(related)}
        raise _model_failure(store, document.document_id, "evidence_check_failed", "evidence", payload, exc) from exc


def _opened_once(source: OpenModel) -> OpenModel:
    lock, opened = Lock(), cache(source)

    def open_model() -> LLMClient:
        with lock:
            return opened()

    return open_model


def _comparison_stage(
    document_id: str,
    store: Store,
    report: IndependenceReport,
    open_model: OpenModel,
    default_model: str | None,
    model: str | None,
    effort: Effort | None,
) -> UnmentionedRun:
    def recorded(name: str | None, any_model: bool = False) -> UnmentionedRun | None:
        run = recorded_run(store, document_id, report, name, effort, any_model)
        return None if run is None else keep_run(store, run)

    found = recorded(model or default_model)
    if found is not None:
        return found
    comparison = prepare_comparison(document_id, report, store)
    if comparison.reason is not None:
        return compare_with_other_reports(comparison, store, None)
    try:
        llm = open_model()
    except Exception:
        found = recorded(None, any_model=True) if model is None else None
        return found or record_failed_comparison(
            store, document_id, report.report_id, "model_unavailable", model=model or default_model, effort=effort
        )
    served_by_default = getattr(llm, "default_model", None)
    if model is None and served_by_default != default_model:
        found = recorded(served_by_default)
        if found is not None:
            return found
    try:
        return compare_with_other_reports(comparison, store, llm, model=model, effort=effort)
    except LLMError as exc:
        found = recorded(None, any_model=True) if model is None and exc.code == "no_credentials" else None
        return found or record_failed_comparison(
            store, document_id, report.report_id, exc.code, model=model or served_by_default, effort=effort
        )


def _safe_comparison_stage(
    document_id: str,
    store: Store,
    report: IndependenceReport,
    open_model: OpenModel,
    default_model: str | None,
    model: str | None,
    effort: Effort | None,
) -> UnmentionedRun:
    try:
        return _comparison_stage(document_id, store, report, open_model, default_model, model, effort)
    except Exception:
        return record_failed_comparison(
            store, document_id, report.report_id, "unexpected_error", model=model or default_model, effort=effort
        )


def _background_stage(
    document_id: str,
    store: Store,
    open_model: OpenModel,
    default_model: str | None,
    model: str | None,
    effort: Effort | None,
    client: httpx.Client | None,
) -> BackgroundRun:
    found = reusable_background(store, document_id, model or default_model, effort)
    if found is not None:
        return found
    try:
        llm = open_model()
    except Exception:
        found = reusable_background(store, document_id, None, effort, any_model=True) if model is None else None
        return found or record_failed_background(
            store, document_id, "model_failed", "model_unavailable", model=model or default_model, effort=effort
        )
    served_by_default = getattr(llm, "default_model", None)
    if model is None and served_by_default != default_model:
        found = reusable_background(store, document_id, served_by_default, effort)
        if found is not None:
            return found
    try:
        return look_up_background(document_id, store, llm, model=model, effort=effort, client=client)
    except LLMError as exc:
        reuse = model is None and exc.code == "no_credentials"
        found = reusable_background(store, document_id, None, effort, any_model=True) if reuse else None
        return found or record_failed_background(
            store, document_id, "model_failed", exc.code, model=model or served_by_default, effort=effort
        )


def _safe_background_stage(
    document_id: str,
    store: Store,
    open_model: OpenModel,
    default_model: str | None,
    model: str | None,
    effort: Effort | None,
    client: httpx.Client | None,
) -> BackgroundRun:
    try:
        return _background_stage(document_id, store, open_model, default_model, model, effort, client)
    except Exception:
        return record_failed_background(
            store, document_id, "unfinished", "unexpected_error", model=model or default_model, effort=effort
        )


def analyze_document(
    document_id: str,
    store: Store,
    llm: LLMClient | None = None,
    *,
    llm_factory: OpenModel | None = None,
    related_document_ids: Iterable[str] = (),
    related_urls: Iterable[str] = (),
    discover: bool = False,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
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
    default_model = configured_model() if llm is None else getattr(llm, "default_model", None)
    source = llm_factory if llm is None else lambda: llm
    open_model = None if deterministic_only or source is None else _opened_once(source)
    claims = _claims_stage(document, store, open_model, model, effort)
    background = None
    if discover and open_model is not None and background_enabled():
        background = _background_pool.submit(
            _safe_background_stage, document_id, store, open_model, default_model, model, effort, discovery_client
        )
    comparing = None
    try:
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
        if open_model is not None and report is not None and has_other_reports(document_id, report):
            comparing = _comparison_pool.submit(
                _safe_comparison_stage, document_id, store, report, open_model, default_model, model, effort
            )
        evidence = _evidence_stage(document, store, claims, report, open_model, default_model, model, effort)
    finally:
        wait([item for item in (comparing, background) if item is not None])
    keep_evidence_current(store, evidence)
    compared = comparing.result() if comparing is not None else None
    context = background.result() if background is not None else latest_background(store, document_id)
    return build_document_briefing(
        document_id,
        store,
        claims_run_id=claims.run_id,
        evidence_run_id=evidence.run_id,
        coverage_report_id=report.report_id if report else None,
        unmentioned_run_id=compared.run_id if compared else None,
        background_run_id=context.run_id if context else None,
        persist=True,
    )
