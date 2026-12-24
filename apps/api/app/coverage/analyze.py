from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
from itertools import combinations
from threading import Lock
from typing import Any

import httpx

from ..audit import canonical_json
from ..fetch import Resolver
from ..ingest import fetch_page, ingest_url
from ..storage import StorageError, Store
from .discovery import (
    DEFAULT_MAX_CANDIDATES,
    MAX_CANDIDATES,
    SPELLED_OUT,
    SearchWindow,
    default_client,
    discover_urls,
    failure_warnings,
    ingest_candidates,
    plan_searches,
    read_together,
)
from .documents import CoverageDocument, load_document, share_event
from .origin import COPY_KINDS, JOINING_KINDS, OriginGraph, build_origin_graph
from .similarity import compare, plain_names, split_words
from .types import (
    COVERAGE_LIMITATIONS,
    RULE_VERSION,
    DiscoveryRecord,
    FailedUrl,
    IndependenceReport,
    OverlapReceipt,
    ReportMetadata,
)

RECORD_KIND = "coverage_report"
EVENT_OPERATION = "coverage_clustered"
ENOUGH_RELATED = 6
MAX_DAYS_APART = 30
MIN_QUERY_TERMS_FOUND = 0.5
NOTHING_RELATED = (
    "The search found no other report on this story that Lumen could open. Other coverage may exist, so this does not show "
    "that no one else reported it."
)

_persist_lock = Lock()


def _overlaps(documents: Iterable[CoverageDocument]) -> list[OverlapReceipt]:
    receipts = []
    for source, target in combinations(sorted(documents, key=lambda item: item.order_key), 2):
        overlap = compare(source.fingerprint, target.fingerprint)
        if overlap is not None:
            receipts.append(
                OverlapReceipt(
                    source_doc_id=source.document_id,
                    target_doc_id=target.document_id,
                    shingle_jaccard=overlap.shingle_jaccard,
                    containment_ratio=overlap.containment_ratio,
                    shared_excerpt=overlap.shared_excerpt,
                    match_kind=overlap.match_kind,
                )
            )
    return receipts


def group_documents(documents: Iterable[CoverageDocument]) -> tuple[list[OverlapReceipt], OriginGraph]:
    listed = list(documents)
    receipts = _overlaps(listed)
    return receipts, build_origin_graph(listed, receipts)


def _searchable_claims(run: dict[str, Any]) -> list[tuple[str, str]]:
    claims = run.get("claims")
    if not isinstance(claims, list):
        return []
    usable = [
        claim
        for claim in claims
        if isinstance(claim, dict) and isinstance(claim.get("text"), str) and claim.get("checkable") is not False
    ]
    usable.sort(key=lambda claim: (bool(claim.get("attributed")), bool(claim.get("ambiguity_note"))))
    return [(str(claim.get("claim_id") or ""), claim["text"]) for claim in usable]


def _is_copy(left: CoverageDocument, right: CoverageDocument, kinds: frozenset[str] = COPY_KINDS) -> bool:
    overlap = compare(left.fingerprint, right.fingerprint)
    return overlap is not None and overlap.match_kind in kinds


def _is_same_article(left: CoverageDocument, right: CoverageDocument) -> bool:
    return bool(left.page_urls.keys() & right.page_urls.keys()) or (
        left.host is not None and left.host == right.host and _is_copy(left, right)
    )


def _mentions_search_terms(candidate: CoverageDocument, queries: Iterable[str]) -> bool:
    listed = [word.value for word in split_words(plain_names(f"{candidate.title or ''}\n{candidate.text}"))]
    words, joined = set(listed), f" {' '.join(listed)} "

    def found(term: str) -> bool:
        return term in words or any(f" {phrase} " in joined for phrase in SPELLED_OUT.get(term, ()))

    return any(
        sum(map(found, set(terms))) >= MIN_QUERY_TERMS_FOUND * len(terms) for terms in (query.split() for query in queries)
    )


def _is_related(subject: CoverageDocument, candidate: CoverageDocument, queries: Iterable[str]) -> bool:
    return share_event(subject, candidate) and _mentions_search_terms(candidate, queries)


def _discover(
    subject: CoverageDocument,
    known: list[CoverageDocument],
    store: Store,
    client: httpx.Client | None,
    transport: httpx.BaseTransport | None,
    resolver: Resolver | None,
    max_candidates: int,
) -> tuple[list[CoverageDocument], list[str], DiscoveryRecord]:
    runs = store.list_records("extraction_run", subject_id=subject.document_id)
    claims = _searchable_claims(runs[-1]) if runs else []
    plan = plan_searches(subject.title, claims, subject.ranked_names)
    moment, days = subject.published.moment, timedelta(days=MAX_DAYS_APART)
    active = client or default_client()
    try:
        found = discover_urls(
            plan.query,
            client=active,
            exclude=[url for document in (subject, *known) for url in document.page_urls.values()],
            max_candidates=max_candidates,
            extra_queries=plan.queries[1:],
            window=SearchWindow(moment - days, moment + days) if moment else None,
        )
    finally:
        if client is None:
            active.close()

    examined = {document.document_id for document in (subject, *known)}
    kept: list[CoverageDocument] = []
    tried: list[str] = []
    failed: list[FailedUrl] = []
    repeated: list[str] = []
    unrelated: list[str] = []
    distant: list[str] = []
    originals = 0
    waiting = list(found.urls)
    while waiting and originals < ENOUGH_RELATED:
        size = ENOUGH_RELATED - originals
        batch, waiting = waiting[:size], waiting[size:]
        tried.extend(batch)
        pages = read_together(batch, partial(fetch_page, transport=transport, resolver=resolver))
        ingested = ingest_candidates(
            batch, lambda url: ingest_url(url, store=store, page=pages[url], ingest_source="coverage_discovery")
        )
        failed.extend(ingested.failed)
        for document_id in ingested.document_ids:
            if document_id in examined:
                continue
            examined.add(document_id)
            candidate = load_document(document_id, store)
            compared = [subject, *known, *kept]
            if any(_is_same_article(item, candidate) for item in compared):
                repeated.append(document_id)
            elif _is_copy(subject, candidate):
                kept.append(candidate)
            elif not _is_related(subject, candidate, found.queries):
                unrelated.append(document_id)
            elif subject.published.within(candidate.published, days) is False:
                distant.append(document_id)
            else:
                originals += not any(_is_copy(item, candidate, JOINING_KINDS) for item in compared)
                kept.append(candidate)
    warnings = [*found.warnings, *failure_warnings(failed)]
    if not kept and not distant and any(service.outcome == "answered" for service in found.services):
        warnings.insert(0, NOTHING_RELATED)
    for reason, left_out in (
        ("they are the same article as one already included", repeated),
        ("they share few names with the subject article, or few of the words searched for", unrelated),
        (f"they were published more than {MAX_DAYS_APART} days before or after the subject article", distant),
    ):
        if left_out:
            warnings.append(f"Search results left out because {reason}: {', '.join(sorted(left_out))}.")
    record = DiscoveryRecord(
        query=found.query,
        queries=found.queries,
        claim_searches=plan.claims,
        services=found.services,
        selected_urls=tried,
    )
    return kept, warnings, record


def _scope_warnings(subject: CoverageDocument, related: list[CoverageDocument], receipts: list[OverlapReceipt]) -> list[str]:
    if not related:
        return ["Only one article was analyzed, so nothing was compared."]
    overlapping = {
        item for receipt in receipts if receipt.match_kind in JOINING_KINDS for item in (receipt.source_doc_id, receipt.target_doc_id)
    }
    unclear = sorted(
        item.document_id for item in related if item.document_id not in overlapping and not share_event(subject, item)
    )
    if not unclear:
        return []
    return [
        f"These articles share few names with the subject article and may cover a different event: {', '.join(unclear)}. "
        "Do not read them as independent support."
    ]


def _persist(store: Store, report: IndependenceReport, documents: list[CoverageDocument]) -> IndependenceReport:
    with _persist_lock:
        stored = _store_report(store, report)
        if not _has_event(store, stored):
            _append_event(store, stored, documents)
    return stored


def _store_report(store: Store, report: IndependenceReport) -> IndependenceReport:
    existing = store.get_record(RECORD_KIND, report.report_id)
    if existing is None:
        try:
            store.put_record(
                RECORD_KIND, report.report_id, report.model_dump(mode="json"), subject_id=report.subject_document_id
            )
            return report
        except StorageError:
            existing = store.get_record(RECORD_KIND, report.report_id)
            if existing is None:
                raise
    return IndependenceReport.model_validate(existing)


def _has_event(store: Store, report: IndependenceReport) -> bool:
    return any(
        event.operation == EVENT_OPERATION and event.metadata.get("report_id") == report.report_id
        for event in store.events(subject_id=report.subject_document_id)
    )


def _append_event(store: Store, report: IndependenceReport, documents: list[CoverageDocument]) -> None:
    store.append_event(
        operation=EVENT_OPERATION,
        reason="Grouped related articles into evidence streams by copied text, credits, shared origins and citations.",
        input_payload={"documents": {item.document_id: sha256(item.text.encode("utf-8")).hexdigest() for item in documents}},
        output_payload={
            "report_id": report.report_id,
            "total_articles": report.total_articles,
            "independent_evidence_streams": report.independent_evidence_streams,
        },
        subject_id=report.subject_document_id,
        metadata={
            "report_id": report.report_id,
            "total_articles": report.total_articles,
            "independent_evidence_streams": report.independent_evidence_streams,
            "rule_version": report.rule_version,
            **report.metadata.model_dump(mode="json"),
            "record_refs": [store.record_ref(RECORD_KIND, report.report_id)],
        },
    )


def analyze_coverage(
    subject_document_id: str,
    related_document_ids: Iterable[str],
    store: Store,
    discover: bool = False,
    discovery_client: httpx.Client | None = None,
    fetch_transport: httpx.BaseTransport | None = None,
    *,
    fetch_resolver: Resolver | None = None,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    extra_warnings: Iterable[str] = (),
    earlier_discovery: DiscoveryRecord | None = None,
) -> IndependenceReport:
    if not 1 <= max_candidates <= MAX_CANDIDATES:
        raise ValueError(f"max_candidates must be between 1 and {MAX_CANDIDATES}")
    subject = load_document(subject_document_id, store)
    related_ids = sorted(set(related_document_ids) - {subject_document_id})
    related = [load_document(item, store) for item in related_ids]
    warnings = sorted(extra_warnings)
    discovery = earlier_discovery
    if discover:
        found, notes, discovery = _discover(
            subject, related, store, discovery_client, fetch_transport, fetch_resolver, max_candidates
        )
        related = sorted([*related, *found], key=lambda item: item.document_id)
        warnings.extend(notes)

    documents = [subject, *related]
    receipts, graph = group_documents(documents)
    total, streams = len(documents), len(graph.clusters)
    too_high = streams > 1 and graph.may_be_too_high
    if total > streams:
        warnings.insert(
            0,
            f"{total} articles analyzed across {'up to ' if too_high else ''}{streams} independent evidence streams; "
            "article count is not proof of independence.",
        )
    warnings.extend(_scope_warnings(subject, related, receipts))
    warnings.extend(graph.warnings)

    report = IndependenceReport(
        report_id="pending",
        subject_document_id=subject_document_id,
        analyzed_document_ids=[item.document_id for item in documents],
        total_articles=total,
        independent_evidence_streams=streams,
        streams_may_be_too_high=too_high,
        clusters=graph.clusters,
        cross_stream_overlaps=graph.cross_stream_overlaps,
        dependency_signals=graph.signals,
        warnings=warnings,
        rule_version=RULE_VERSION,
        limitations=COVERAGE_LIMITATIONS,
        metadata=ReportMetadata(discovery=discovery),
        created_at=datetime.now(timezone.utc),
    )
    content = report.model_dump(mode="json", exclude={"report_id", "created_at"})
    digest = sha256(canonical_json(content).encode("utf-8")).hexdigest()
    return _persist(store, report.model_copy(update={"report_id": f"cov-{digest[:16]}"}), documents)


def current_coverage_report(store: Store, document_id: str) -> IndependenceReport | None:
    reports = store.list_records(RECORD_KIND, subject_id=document_id)
    if not reports:
        return None
    latest = IndependenceReport.model_validate(reports[-1])
    if latest.rule_version == RULE_VERSION:
        return latest
    return analyze_coverage(
        document_id,
        latest.analyzed_document_ids,
        store,
        extra_warnings=[
            f"These articles were grouped again because the rules changed from {latest.rule_version} to {RULE_VERSION}. No new "
            f"search was made. Notes about the original search are in the earlier report, {latest.report_id}."
        ],
        earlier_discovery=latest.metadata.discovery,
    )
