from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from hashlib import sha256
from itertools import combinations

import httpx

from ..audit import canonical_json
from ..fetch import Resolver
from ..ingest import ingest_url
from ..storage import StorageError, Store
from .discovery import (
    DEFAULT_MAX_CANDIDATES,
    MAX_CANDIDATES,
    build_query,
    default_client,
    discover_urls,
    failure_warnings,
    ingest_candidates,
)
from .documents import CoverageDocument, load_document, share_entities
from .origin import COPY_KINDS, build_origin_graph
from .similarity import compare
from .types import COVERAGE_LIMITATIONS, RULE_VERSION, IndependenceReport, OverlapReceipt

RECORD_KIND = "coverage_report"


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


def _discover(
    subject: CoverageDocument,
    known: list[CoverageDocument],
    store: Store,
    client: httpx.Client | None,
    transport: httpx.BaseTransport | None,
    resolver: Resolver | None,
    max_candidates: int,
) -> tuple[list[CoverageDocument], list[str]]:
    runs = store.list_records("extraction_run", subject_id=subject.document_id)
    query = build_query(subject.title, [claim["text"] for claim in runs[-1]["claims"]] if runs else [])
    active = client or default_client()
    try:
        found = discover_urls(
            query,
            client=active,
            exclude=[url for document in (subject, *known) for url in document.page_urls.values()],
            max_candidates=max_candidates,
        )
    finally:
        if client is None:
            active.close()
    ingested = ingest_candidates(
        found.urls, lambda url: ingest_url(url, store=store, transport=transport, resolver=resolver)
    )
    already = {document.document_id for document in (subject, *known)}
    candidates = [load_document(item, store) for item in ingested.document_ids if item not in already]
    kept: list[CoverageDocument] = []
    left_out: list[str] = []
    for candidate in candidates:
        overlap = compare(subject.fingerprint, candidate.fingerprint)
        if share_entities(subject, candidate) or (overlap is not None and overlap.match_kind in COPY_KINDS):
            kept.append(candidate)
        else:
            left_out.append(candidate.document_id)
    warnings = [*found.warnings, *failure_warnings(ingested.failed)]
    if left_out:
        warnings.append(
            f"Search results left out because they share few names with the subject article: {', '.join(sorted(left_out))}."
        )
    return kept, warnings


def _scope_warnings(subject: CoverageDocument, related: list[CoverageDocument], receipts: list[OverlapReceipt]) -> list[str]:
    if not related:
        return ["Only one article was analyzed, so nothing was compared."]
    overlapping = {
        item for receipt in receipts if receipt.match_kind in COPY_KINDS for item in (receipt.source_doc_id, receipt.target_doc_id)
    }
    unclear = sorted(
        item.document_id for item in related if item.document_id not in overlapping and not share_entities(subject, item)
    )
    if not unclear:
        return []
    return [
        f"These articles share few names with the subject article and may cover a different event: {', '.join(unclear)}. "
        "Do not read them as independent support."
    ]


def _persist(store: Store, report: IndependenceReport, documents: list[CoverageDocument]) -> IndependenceReport:
    existing = store.get_record(RECORD_KIND, report.report_id)
    if existing is not None:
        return IndependenceReport.model_validate(existing)
    try:
        store.put_record(
            RECORD_KIND, report.report_id, report.model_dump(mode="json"), subject_id=report.subject_document_id
        )
    except StorageError:
        winner = store.get_record(RECORD_KIND, report.report_id)
        if winner is None:
            raise
        return IndependenceReport.model_validate(winner)
    store.append_event(
        operation="coverage_clustered",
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
            "record_refs": [store.record_ref(RECORD_KIND, report.report_id)],
        },
    )
    return report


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
) -> IndependenceReport:
    if not 1 <= max_candidates <= MAX_CANDIDATES:
        raise ValueError(f"max_candidates must be between 1 and {MAX_CANDIDATES}")
    subject = load_document(subject_document_id, store)
    related_ids = sorted(set(related_document_ids) - {subject_document_id})
    related = [load_document(item, store) for item in related_ids]
    warnings = list(extra_warnings)
    if discover:
        found, notes = _discover(
            subject, related, store, discovery_client, fetch_transport, fetch_resolver, max_candidates
        )
        related = sorted([*related, *found], key=lambda item: item.document_id)
        warnings.extend(notes)

    documents = [subject, *related]
    receipts = _overlaps(documents)
    graph = build_origin_graph(documents, receipts)
    total, streams = len(documents), len(graph.clusters)
    if total > streams:
        warnings.insert(
            0,
            f"{total} articles analyzed across {streams} independent evidence streams; "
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
        clusters=graph.clusters,
        cross_stream_overlaps=graph.cross_stream_overlaps,
        dependency_signals=graph.signals,
        warnings=warnings,
        rule_version=RULE_VERSION,
        limitations=COVERAGE_LIMITATIONS,
        created_at=datetime.now(timezone.utc),
    )
    content = report.model_dump(mode="json", exclude={"report_id", "created_at"})
    digest = sha256(canonical_json(content).encode("utf-8")).hexdigest()
    return _persist(store, report.model_copy(update={"report_id": f"cov-{digest[:16]}"}), documents)
