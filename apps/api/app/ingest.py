"""URL ingestion: guarded fetch -> raw archive -> article extraction -> stored document.

Every step appends an event to the persistent audit ledger. The raw bytes are
stored exactly as received, so the extracted text can always be re-derived and
checked. A fetched article is a container of claims, not a verified fact.
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .article import ArticleExtractionError, ExtractedArticle, extract_article
from .fetch import FetchError, FetchLimits, Resolver, fetch_url
from .models import AuditVerification
from .storage import LedgerEvent, Store, StoredDocument

URL_INGEST_LIMITATIONS = [
    "A fetched article is a container of claims. Fetching it does not verify anything it says.",
    "Text extraction can miss parts of an article or include text that is not part of it.",
    "Author, date and publisher are taken from the page's own metadata and are not independently checked.",
    "Lumen does not bypass paywalls or logins. A blocked or partial page yields a partial or failed result.",
    "Reading an article checks nothing. Its claims are listed in a separate step, and none are checked against evidence yet.",
]


class UrlIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)


class UrlIngestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "lumen.ingest.url.v1"
    mode: str = "url_ingest"
    already_stored: bool
    document: StoredDocument
    article: ExtractedArticle
    audit_events: list[LedgerEvent]
    audit_verification: AuditVerification
    limitations: list[str] = Field(min_length=1)
    limitations_ref: str = "LIMITATIONS.md"


class PublicArticle(BaseModel):
    """Article details safe to send to a reader: everything except the full text.

    Lumen keeps the full text for its own checking and shows only short quotes
    with a link to the source (plan section 4.8).
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None
    authors: list[str]
    published_at: str | None
    site_name: str | None
    language: str | None
    canonical_url: str | None
    text_sha256: str
    word_count: int
    extractor: str
    extractor_version: str
    metadata_sources: dict[str, str]
    warnings: list[str]


class UrlIngestPublicResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "lumen.ingest.url.v1"
    mode: str = "url_ingest"
    already_stored: bool
    document: StoredDocument
    article: PublicArticle
    audit_events: list[LedgerEvent]
    audit_verification: AuditVerification
    limitations: list[str] = Field(min_length=1)
    limitations_ref: str = "LIMITATIONS.md"


def to_public(response: "UrlIngestResponse") -> UrlIngestPublicResponse:
    data = response.model_dump()
    data["article"] = {key: value for key, value in data["article"].items() if key != "text"}
    return UrlIngestPublicResponse.model_validate(data)


class IngestError(Exception):
    """A user-presentable ingestion failure with a stable code."""

    def __init__(self, code: str, message: str, *, stage: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.status_code = status_code


def _document_id(raw_sha256: str) -> str:
    return f"doc-{raw_sha256[:16]}"


def _response(store: Store, document: StoredDocument, article: ExtractedArticle, *, already_stored: bool) -> UrlIngestResponse:
    return UrlIngestResponse(
        already_stored=already_stored,
        document=document,
        article=article,
        audit_events=store.events(subject_id=document.document_id),
        audit_verification=store.verify_ledger(),
        limitations=URL_INGEST_LIMITATIONS,
    )


def ingest_url(
    url: str,
    *,
    store: Store,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    limits: FetchLimits | None = None,
    respect_robots: bool = True,
) -> UrlIngestResponse:
    """Fetch, archive, extract and store one article. Raises IngestError."""

    try:
        fetched = fetch_url(url, transport=transport, resolver=resolver, limits=limits, respect_robots=respect_robots)
    except FetchError as exc:
        store.append_event(
            operation="url_fetch_failed",
            reason="Guarded fetch of a user-supplied URL did not produce a usable page.",
            input_payload={"requested_url": url},
            output_payload={"code": exc.code, "status_code": exc.status_code},
            metadata={"code": exc.code, "status_code": exc.status_code},
        )
        raise IngestError(exc.code, exc.message, stage="fetch", status_code=exc.status_code) from exc

    raw_sha256 = store.put_blob(fetched.body)
    document_id = _document_id(raw_sha256)
    fetch_record: dict[str, Any] = {
        "requested_url": fetched.requested_url,
        "final_url": fetched.final_url,
        "status_code": fetched.status_code,
        "content_type": fetched.content_type,
        "charset": fetched.charset,
        "redirect_chain": list(fetched.redirect_chain),
        "resolved_ip": fetched.resolved_ip,
        "user_agent": fetched.user_agent,
        "raw_sha256": raw_sha256,
        "raw_bytes": len(fetched.body),
    }
    store.append_event(
        operation="url_fetched",
        reason="Fetched a user-supplied URL through the URL safety guard and archived the raw bytes unmodified.",
        input_payload={"requested_url": url},
        output_payload=fetch_record,
        subject_id=document_id,
        metadata=fetch_record,
    )

    try:
        article = extract_article(fetched.body, url=fetched.final_url, charset=fetched.charset)
    except ArticleExtractionError as exc:
        store.append_event(
            operation="article_extraction_failed",
            reason="Main article text could not be extracted from the archived page.",
            input_payload={"raw_sha256": raw_sha256},
            output_payload={"code": exc.code},
            subject_id=document_id,
            metadata={"code": exc.code},
        )
        raise IngestError(exc.code, exc.message, stage="extract") from exc

    text_sha256 = store.put_blob(article.text.encode("utf-8"))
    extraction_record: dict[str, Any] = {
        "text_sha256": text_sha256,
        "word_count": article.word_count,
        "extractor": article.extractor,
        "extractor_version": article.extractor_version,
        "metadata_sources": article.metadata_sources,
        "warnings": article.warnings,
    }
    store.append_event(
        operation="article_extracted",
        reason="Extracted main article text and metadata from the archived page with a pinned extractor version.",
        input_payload={"raw_sha256": raw_sha256},
        output_payload=extraction_record,
        subject_id=document_id,
        metadata=extraction_record,
    )

    existing = store.get_document(document_id)
    if existing is not None:
        store.append_event(
            operation="document_seen_again",
            reason="The fetched bytes are identical to an already stored document; no new document was created.",
            input_payload={"raw_sha256": raw_sha256},
            output_payload={"document_id": document_id},
            subject_id=document_id,
        )
        return _response(store, existing, article, already_stored=True)

    document = StoredDocument(
        document_id=document_id,
        input_method="url",
        requested_url=fetched.requested_url,
        final_url=fetched.final_url,
        raw_sha256=raw_sha256,
        raw_content_type=fetched.content_type,
        text_sha256=text_sha256,
        title=article.title,
        site_name=article.site_name,
        authors=article.authors,
        published_at=article.published_at,
        fetched_at=fetched.fetched_at,
        metadata={
            "redirect_chain": list(fetched.redirect_chain),
            "canonical_url": article.canonical_url,
            "language": article.language,
            "word_count": article.word_count,
            "extractor": article.extractor,
            "extractor_version": article.extractor_version,
            "metadata_sources": article.metadata_sources,
            "warnings": article.warnings,
        },
    )
    store.save_document(document)
    store.append_event(
        operation="document_stored",
        reason="Stored the document record linking the archived raw bytes to the extracted text.",
        input_payload={"raw_sha256": raw_sha256, "text_sha256": text_sha256},
        output_payload=document.model_dump(mode="json"),
        subject_id=document_id,
    )
    return _response(store, document, article, already_stored=False)
