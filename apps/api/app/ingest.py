"""URL ingestion: guarded fetch -> raw archive -> article extraction -> stored document.

Every step appends an event to the persistent audit ledger. The raw bytes are
stored exactly as received, so the extracted text can always be re-derived and
checked. A fetched article is a container of claims, not a verified fact.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Literal, get_args

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .article import ArticleExtractionError, ExtractedArticle, extract_article
from .fetch import FetchError, FetchLimits, FetchResult, Resolver, fetch_url
from .models import AuditVerification
from .storage import LedgerEvent, StorageError, Store, StoredDocument, manual_text_document_id

URL_INGEST_LIMITATIONS = [
    "A fetched article is a container of claims. Fetching it does not verify anything it says.",
    "Text extraction can miss parts of an article or include text that is not part of it.",
    "Author, date and publisher are taken from the page's own metadata and are not independently checked.",
    "Lumen does not bypass paywalls or logins. A blocked or partial page yields a partial or failed result.",
    "Reading an article checks nothing. Its claims are listed in a separate step, and none are checked against evidence yet.",
]


MAX_TEXT_CHARS = 200_000
TEXT_PROVENANCE_NOTICE = "User-supplied text; source identity and completeness are unverified."
TEXT_INGEST_LIMITATIONS = [
    "Pasted text is a container of claims. Storing it does not verify anything it says.",
    "Lumen cannot confirm who wrote this text, where it was published, or whether it is complete or was edited.",
    "The title, source, author, date and link were typed in by the user and were not checked. No link was opened.",
    "Storing text checks nothing. Its claims are listed in a separate step, and none are checked against evidence yet.",
]

IngestSource = Literal["user_supplied", "coverage_discovery"]
_URL_ORIGINS: dict[IngestSource, str] = {
    "user_supplied": "user-supplied URL",
    "coverage_discovery": "URL found by the related-coverage search",
}

ContentKind = Literal["article_text", "social_post", "transcript", "excerpt"]
_BLANK_LINES = re.compile(r"\n[^\S\n]*\n\s*")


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


def fetch_page(
    url: str, *, transport: httpx.BaseTransport | None = None, resolver: Resolver | None = None
) -> FetchResult | FetchError:
    try:
        return fetch_url(url, transport=transport, resolver=resolver)
    except FetchError as exc:
        return exc


def ingest_url(
    url: str,
    *,
    store: Store,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    limits: FetchLimits | None = None,
    respect_robots: bool = True,
    ingest_source: IngestSource = "user_supplied",
    page: FetchResult | FetchError | None = None,
) -> UrlIngestResponse:
    """Fetch, archive, extract and store one article. Raises IngestError."""

    origin = _URL_ORIGINS[ingest_source]
    try:
        if isinstance(page, FetchError):
            raise page
        fetched = page or fetch_url(
            url, transport=transport, resolver=resolver, limits=limits, respect_robots=respect_robots
        )
    except FetchError as exc:
        store.append_event(
            operation="url_fetch_failed",
            reason=f"Guarded fetch of a {origin} did not produce a usable page.",
            input_payload={"requested_url": url},
            output_payload={"code": exc.code, "status_code": exc.status_code},
            metadata={"code": exc.code, "status_code": exc.status_code, "ingest_source": ingest_source},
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
        reason=f"Fetched a {origin} through the URL safety guard and archived the raw bytes unmodified.",
        input_payload={"requested_url": url},
        output_payload=fetch_record,
        subject_id=document_id,
        metadata={**fetch_record, "ingest_source": ingest_source},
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


class TextIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    title: str | None = Field(default=None, max_length=500)
    source_label: str | None = Field(default=None, max_length=200)
    author: str | None = Field(default=None, max_length=200)
    published_at: str | None = Field(default=None, max_length=100)
    unverified_source_url: str | None = Field(default=None, max_length=2048)
    content_kind: ContentKind = "article_text"


class TextIngestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "lumen.ingest.text.v1"
    mode: str = "text_ingest"
    already_stored: bool
    document: StoredDocument
    provenance_notice: str = TEXT_PROVENANCE_NOTICE
    ignored_details: list[str]
    audit_events: list[LedgerEvent]
    audit_verification: AuditVerification
    limitations: list[str] = Field(min_length=1)
    limitations_ref: str = "LIMITATIONS.md"


def _clean_detail(value: str | None) -> str | None:
    if value is None:
        return None
    printable = "".join(" " if unicodedata.category(ch) in ("Cc", "Cs") else ch for ch in value)
    return " ".join(printable.split()) or None


def _normalize_text(text: str) -> str:
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return _BLANK_LINES.sub("\n\n", unified).strip()


def _text_problem(text: str) -> tuple[str, str] | None:
    if len(text) > MAX_TEXT_CHARS:
        return "text_too_long", f"The text is longer than {MAX_TEXT_CHARS:,} characters. Submit a shorter part of it."
    if not text.strip():
        return "empty_text", "The text is empty."
    if any(unicodedata.category(ch) == "Cs" for ch in text):
        return "invalid_text", "The text contains characters that are not valid Unicode text."
    if all(unicodedata.category(ch)[0] in "CZ" for ch in text):
        return "no_readable_text", "The text contains only control or invisible characters."
    return None


def ingest_text(
    text: str,
    *,
    store: Store,
    title: str | None = None,
    source_label: str | None = None,
    author: str | None = None,
    published_at: str | None = None,
    unverified_source_url: str | None = None,
    content_kind: ContentKind = "article_text",
) -> TextIngestResponse:
    problem = _text_problem(text)
    if content_kind not in get_args(ContentKind):
        problem = ("invalid_content_kind", f"The content kind must be one of: {', '.join(get_args(ContentKind))}.")
    if problem is not None:
        code, message = problem
        store.append_event(
            operation="text_ingest_failed",
            reason="User-supplied text was refused before storage.",
            input_payload={"characters": len(text)},
            output_payload={"code": code},
            metadata={"code": code, "characters": len(text)},
        )
        raise IngestError(code, message, stage="validate")

    submitted = text.replace("\x00", "")
    readable = _normalize_text(submitted)
    raw_bytes = submitted.encode("utf-8")
    raw_sha256 = store.put_blob(raw_bytes)
    text_sha256 = store.put_blob(readable.encode("utf-8"))
    document_id = manual_text_document_id(raw_bytes)
    cleaned_author = _clean_detail(author)
    metadata: dict[str, Any] = {
        "provenance": "user_supplied_unverified",
        "content_kind": content_kind,
        "source_label": _clean_detail(source_label),
        "unverified_user_supplied_url": _clean_detail(unverified_source_url),
        "source_url_fetched": False,
        "word_count": len(readable.split()),
        "character_count": len(readable),
        "nul_characters_removed": len(text) - len(submitted),
        "whitespace_normalized": readable != submitted,
    }
    document = StoredDocument(
        document_id=document_id,
        input_method="manual_text",
        requested_url=None,
        final_url=None,
        raw_sha256=raw_sha256,
        raw_content_type="text/plain; charset=utf-8",
        text_sha256=text_sha256,
        title=_clean_detail(title),
        site_name=None,
        authors=[cleaned_author] if cleaned_author else [],
        published_at=_clean_detail(published_at),
        fetched_at=datetime.now(timezone.utc),
        metadata=metadata,
    )
    details = _user_details(document)
    store.append_event(
        operation="text_ingested",
        reason="Archived user-supplied text. Its source, author and completeness are unverified and no link was opened.",
        input_payload={"raw_sha256": raw_sha256},
        output_payload={"text_sha256": text_sha256},
        subject_id=document_id,
        metadata={"raw_sha256": raw_sha256, "text_sha256": text_sha256, **metadata, **details},
    )

    existing = store.get_document(document_id)
    if existing is None:
        try:
            store.save_document(document)
        except StorageError:
            existing = store.get_document(document_id)
            if existing is None:
                raise
    if existing is None:
        store.append_event(
            operation="document_stored",
            reason="Stored the document record linking the archived submission to its readable text.",
            input_payload={"raw_sha256": raw_sha256, "text_sha256": text_sha256},
            output_payload=document.model_dump(mode="json"),
            subject_id=document_id,
        )
    else:
        store.append_event(
            operation="document_seen_again",
            reason="The supplied text is identical to an already stored document; no new document was created.",
            input_payload={"raw_sha256": raw_sha256},
            output_payload={"document_id": document_id},
            subject_id=document_id,
        )
    stored = existing or document
    kept = _user_details(stored)
    return TextIngestResponse(
        already_stored=existing is not None,
        document=stored.to_public(),
        ignored_details=[name for name, value in details.items() if value and value != kept[name]],
        audit_events=store.events(subject_id=document_id),
        audit_verification=store.verify_ledger(),
        limitations=TEXT_INGEST_LIMITATIONS,
    )


def _user_details(document: StoredDocument) -> dict[str, Any]:
    return {
        "title": document.title,
        "source_label": document.metadata.get("source_label"),
        "author": ", ".join(document.authors) or None,
        "published_at": document.published_at,
        "unverified_user_supplied_url": document.metadata.get("unverified_user_supplied_url"),
        "content_kind": document.metadata.get("content_kind"),
    }
