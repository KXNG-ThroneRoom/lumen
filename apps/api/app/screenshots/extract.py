from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any

from ..audit import canonical_json
from ..ingest import _clean_detail, _normalize_text, _text_problem
from ..storage import StorageError, Store, StoredDocument, screenshot_document_id
from .cues import changed_figures_or_negation, classify_text, compare_readings, merge_posts, missing_context, read_post
from .ocr import MESSAGES, OcrResult
from .provenance import BYTE_BAND_PREFIX, MAX_IMAGE_BYTES, MIME_BY_FORMAT, ScreenshotError, inspect_image_bytes
from .types import (
    C2PA_ABSENCE_NOTE,
    C2PA_PRESENT_NOTE,
    MAX_SHOWN_TEXT_CHARS,
    OCR_MODEL_DISAGREEMENT_WARNING,
    SCREENSHOT_LIMITATIONS,
    SUPPLIED_TEXT_LIMITATION,
    ExtractedPostMetadata,
    ImageInspection,
    MissingContext,
    ProvenanceClass,
    ProvenanceLookup,
    ProvenanceSignal,
    ScreenshotIngestRequest,
    ScreenshotIngestResponse,
    ScreenshotProvenanceReport,
    TextReading,
)

RECORD_KIND = "screenshot_provenance"
EVENT_OPERATION = "screenshot_ingested"
PROVENANCE_LABEL = "user_supplied_screenshot"
MIN_READING_SIMILARITY = 0.70
SHORTENED_TEXT = "Only the first part of the extracted text is shown here. The full text is kept in the local store."
NO_TEXT = "No text is stored for this image, so no claims can be extracted from it."
SUPPLIED_TEXT = "The words were supplied with the image. Lumen did not read them from the image."
MODEL_TEXT = "The words come from the supplied vision-model reading. Lumen did not read them from the image."
NOT_TRIED = "No words were supplied, and Lumen did not try to read the image."
DROPPED_TEXT = "Words that looked like screen controls or marks around the story were left out. They are listed with the reading."
GAP_TEXT = "Some lines have an unusually wide space where a word may have been missed. They are listed with the reading."
UNCERTAIN_TEXT = "The text reader was unsure of some words. They are listed with the reading."
QUOTED_POST = "A quoted post is listed separately. Unless the supplied OCR text contains it, claims are not taken from it."
MODEL_TEXT_ONLY = "The text came only from a vision model and was not compared with a second reading."

OcrExtractor = Callable[[bytes, str], OcrResult | str | None]
VlmExtractor = Callable[[bytes, str], ExtractedPostMetadata | None]

_MISSING_EXPLANATIONS: dict[MissingContext, str] = {
    "missing_url": "No link is visible in the extracted text.",
    "missing_timestamp": "No publication date or time is visible in the extracted text.",
    "headline_only": "Only a headline is visible. The article text that would explain or qualify it is not shown.",
    "possible_crop": "The text shows a sign that more content existed than the image contains.",
    "missing_full_thread": "The post appears to belong to a thread or reply chain that is not fully shown.",
}
_persist_lock = Lock()


@dataclass(frozen=True)
class _Readings:
    text: str | None
    post: ExtractedPostMetadata | None
    kind: ProvenanceClass
    missing: list[MissingContext]
    similarity: float | None
    diverged: bool
    model_only: bool
    reading: TextReading


def decode_image(encoded: str) -> bytes:
    if len(encoded) > (MAX_IMAGE_BYTES // 3 + 2) * 4:
        raise ScreenshotError("image_too_large", f"The image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ScreenshotError("invalid_base64", "The image is not valid base64.") from None


def _readable(text: str | None) -> str | None:
    if text is None:
        return None
    submitted = text.replace("\x00", "")
    if not submitted.strip():
        return None
    problem = _text_problem(submitted)
    if problem is not None:
        raise ScreenshotError(*problem)
    return _normalize_text(submitted)


def _clean_vlm(post: ExtractedPostMetadata | None) -> ExtractedPostMetadata | None:
    if post is None:
        return None
    details = post.model_dump()
    details.update(body_text=_readable(post.body_text) or "", quoted_post_text=_readable(post.quoted_post_text))
    return ExtractedPostMetadata.model_validate(details)


def _compare(ocr_text: str | None, vlm: ExtractedPostMetadata | None) -> tuple[float | None, bool]:
    if ocr_text is None or vlm is None or not vlm.body_text:
        return None, False
    similarity = compare_readings(ocr_text, vlm)
    seen, proposed = read_post(ocr_text).visible_handle, vlm.visible_handle
    other_handle = bool(seen and proposed and seen.casefold() != proposed.casefold())
    diverged = similarity < MIN_READING_SIMILARITY or other_handle or changed_figures_or_negation(ocr_text, vlm)
    return round(similarity, 4), diverged


def machine_text_limitation(engine: str, version: str) -> str:
    return (
        f"Lumen read this text from the image with {engine.capitalize()} {version}. A machine reading can contain mistakes, "
        "such as wrong letters or figures and missing words. Check quotes against the image."
    )


def _text_reading(supplied: bool, ocr: str | None, vlm: ExtractedPostMetadata | None, result: OcrResult | None) -> TextReading:
    if result is not None:
        details = {"engine": result.engine, "engine_version": result.engine_version, "language": result.language}
        if ocr is not None:
            return TextReading(
                source="machine_read",
                status="read",
                message=machine_text_limitation(result.engine or "a text reader", result.engine_version or "(version unknown)"),
                headline_shown=result.headline,
                outlet_shown=result.outlet,
                uncertain_words=result.uncertain_words,
                possible_gaps=result.possible_gaps,
                dropped=result.dropped,
                **details,
            )
        source = "vision_model" if vlm is not None and vlm.body_text else "none"
        status = "no_text" if result.status == "read" else result.status
        return TextReading(source=source, status=status, message=MESSAGES[status], **details)
    if supplied and ocr is not None:
        return TextReading(source="supplied_text", status="not_needed", message=SUPPLIED_TEXT)
    if vlm is not None and vlm.body_text:
        return TextReading(source="vision_model", status="not_needed", message=MODEL_TEXT)
    return TextReading(source="none", status="not_tried", message=NOT_TRIED)


def _read(
    ocr_text: str | None, vlm_post: ExtractedPostMetadata | None, result: OcrResult | None = None
) -> _Readings:
    ocr, vlm = _readable(ocr_text), _clean_vlm(vlm_post)
    similarity, diverged = _compare(ocr, vlm)
    text = ocr or (vlm.body_text if vlm else None) or None
    visible = (result.context if result is not None and ocr else None) or text or ""
    post = merge_posts(read_post(visible) if ocr else None, vlm)
    kind = classify_text(visible, post) if post is not None else ProvenanceClass.UNKNOWN_IMAGE
    missing = missing_context(kind, post)
    if post is not None and ocr:
        post = post.model_copy(update={"body_text": ocr})
    return _Readings(
        text=text,
        post=post,
        kind=kind,
        missing=missing,
        similarity=similarity,
        diverged=diverged,
        model_only=ocr is None and text is not None,
        reading=_text_reading(result is None, ocr, vlm, result),
    )


def _shown(text: str | None) -> str | None:
    if text is None or len(text) <= MAX_SHOWN_TEXT_CHARS:
        return text
    return text[: MAX_SHOWN_TEXT_CHARS - 1].rstrip() + "…"


def _shown_post(post: ExtractedPostMetadata | None) -> ExtractedPostMetadata | None:
    if post is None:
        return None
    return post.model_copy(update={"body_text": _shown(post.body_text), "quoted_post_text": _shown(post.quoted_post_text)})


def _signal(signal_id: str, value: object, explanation: str, limitation: str) -> ProvenanceSignal:
    shown = str(value).lower() if isinstance(value, bool) else str(value)
    return ProvenanceSignal(signal_id=signal_id, value=shown, explanation=explanation, limitation=limitation)


def _file_signals(image: ImageInspection) -> list[ProvenanceSignal]:
    pixels = not image.perceptual_hash.startswith(BYTE_BAND_PREFIX)
    signals = [
        _signal(
            "container_format", image.container_format, "The file format, read from the first bytes of the file.",
            "Any image can be saved again in another format.",
        ),
        _signal(
            "mime_mismatch", image.mime_mismatch, "Whether the declared file type differs from the detected format.",
            "Apps often label files wrongly. If no type was declared, nothing was compared.",
        ),
        _signal(
            "screen_geometry_match", image.screen_geometry_match,
            f"Whether {image.width} by {image.height} pixels fits a known screen and no camera details are present.",
            "Cropped or resized screenshots do not fit, and other images can fit by chance.",
        ),
        _signal(
            "exif_present", image.has_exif, "Whether the file carries an EXIF metadata block.",
            "Many apps remove EXIF, and it can be edited. Its absence is normal for screenshots.",
        ),
        _signal(
            "xmp_present", image.has_xmp, "Whether the file carries an XMP metadata block.",
            "Many apps add or remove XMP. Its contents were not read.",
        ),
        _signal(
            "c2pa_present", image.c2pa_present, "Whether the file carries a Content Credentials (C2PA) block.",
            f"Only the marker was looked for; no signature was checked. {C2PA_ABSENCE_NOTE}",
        ),
        _signal(
            "perceptual_hash", image.perceptual_hash,
            "A fingerprint of the picture's brightness pattern, for finding similar copies."
            if pixels
            else "A fingerprint of the file's bytes. The picture itself was not decoded.",
            "Different pictures can share a fingerprint, and a crop changes it."
            if pixels
            else "It only helps to spot the same file. Saving the picture again changes it.",
        ),
    ]
    if image.exif_software:
        signals.append(
            _signal(
                "software_name", image.exif_software, "A software name written in the file's metadata.",
                "Ordinary tools write such names for harmless reasons, and the name can be changed.",
            )
        )
    return signals


def _text_signals(readings: _Readings) -> list[ProvenanceSignal]:
    signals = [
        _signal(item, "true", _MISSING_EXPLANATIONS[item], "Found by fixed rules over the extracted text, which can be incomplete.")
        for item in readings.missing
    ]
    post = readings.post
    if post is not None and post.handle_disclosure:
        signals.append(
            _signal(
                "visible_handle", post.handle_disclosure, "A handle appears in the extracted text.",
                "Text in a picture does not identify who posted it.",
            )
        )
    if readings.similarity is not None:
        signals.append(
            _signal(
                "ocr_vlm_similarity", f"{readings.similarity:.4f}",
                "How closely the OCR text and the vision-model text match, from 0 to 1.",
                "Both readings can contain the same mistake.",
            )
        )
    if readings.diverged:
        signals.append(
            _signal(
                "ocr_model_disagreement", "true", OCR_MODEL_DISAGREEMENT_WARNING,
                f"Raised below a similarity of {MIN_READING_SIMILARITY:.2f}, or when a figure, a negation or the handle differs.",
            )
        )
    return signals


def _limitations(readings: _Readings) -> list[str]:
    found = list(SCREENSHOT_LIMITATIONS)
    reading = readings.reading
    if reading.source == "machine_read":
        found[found.index(SUPPLIED_TEXT_LIMITATION)] = reading.message
        notes = ((DROPPED_TEXT, reading.dropped), (UNCERTAIN_TEXT, reading.uncertain_words), (GAP_TEXT, reading.possible_gaps))
        found.extend(note for note, shown in notes if shown)
    if readings.text is None:
        found.remove(SUPPLIED_TEXT_LIMITATION)
        found.extend((reading.message, NO_TEXT))
    if readings.diverged:
        found.insert(1, OCR_MODEL_DISAGREEMENT_WARNING)
    if readings.model_only:
        found.append(MODEL_TEXT_ONLY)
    if readings.post is not None:
        if readings.post.quoted_post_text:
            found.append(QUOTED_POST)
        if readings.post != _shown_post(readings.post):
            found.append(SHORTENED_TEXT)
    return found


def _report(document_id: str, image_sha256: str, image: ImageInspection, readings: _Readings) -> ScreenshotProvenanceReport:
    return ScreenshotProvenanceReport(
        document_id=document_id,
        image_sha256=image_sha256,
        perceptual_hash=image.perceptual_hash,
        container_format=image.container_format,
        declared_mime=image.declared_mime,
        mime_mismatch=image.mime_mismatch,
        byte_size=image.byte_size,
        width=image.width,
        height=image.height,
        has_exif=image.has_exif,
        exif_software=image.exif_software,
        c2pa_present=image.c2pa_present,
        c2pa_note=f"{C2PA_PRESENT_NOTE} {C2PA_ABSENCE_NOTE}" if image.c2pa_present else C2PA_ABSENCE_NOTE,
        screen_geometry_match=image.screen_geometry_match,
        provenance_class=readings.kind,
        missing_context=readings.missing,
        ocr_vlm_similarity=readings.similarity,
        ocr_model_disagreement=readings.diverged,
        extracted_post=_shown_post(readings.post),
        text_reading=readings.reading,
        signals=[*_file_signals(image), *_text_signals(readings)],
        limitations=_limitations(readings),
        created_at=datetime.now(timezone.utc),
    )


def _report_id(report: ScreenshotProvenanceReport) -> str:
    content = canonical_json(report.model_dump(mode="json", exclude={"created_at"}))
    return "prov-" + sha256(content.encode("utf-8")).hexdigest()[:16]


def _save_document(store: Store, document: StoredDocument) -> StoredDocument:
    existing = store.get_document(document.document_id)
    if existing is not None:
        return existing
    try:
        store.save_document(document)
        return document
    except StorageError:
        existing = store.get_document(document.document_id)
        if existing is None:
            raise
        return existing


def _save_report(store: Store, report_id: str, report: ScreenshotProvenanceReport) -> ScreenshotProvenanceReport:
    existing = store.get_record(RECORD_KIND, report_id)
    if existing is None:
        try:
            store.put_record(RECORD_KIND, report_id, report.model_dump(mode="json"), subject_id=report.document_id)
            return report
        except StorageError:
            existing = store.get_record(RECORD_KIND, report_id)
            if existing is None:
                raise
    return ScreenshotProvenanceReport.model_validate(existing)


def _append_missing_events(store: Store, document: StoredDocument, report_id: str, report: ScreenshotProvenanceReport) -> None:
    events = store.events(subject_id=document.document_id)
    hashes = {"raw_sha256": document.raw_sha256, "text_sha256": document.text_sha256}
    if not any(item.operation == EVENT_OPERATION and item.metadata.get("report_id") == report_id for item in events):
        store.append_event(
            operation=EVENT_OPERATION,
            reason="Archived a user-supplied image and listed file and text signals. Its origin is unverified and no link was opened.",
            input_payload=hashes,
            output_payload=report.model_dump(mode="json"),
            subject_id=document.document_id,
            metadata={
                "report_id": report_id,
                **hashes,
                "container_format": report.container_format,
                "provenance_class": report.provenance_class.value,
                "missing_context": list(report.missing_context),
                "c2pa_present": report.c2pa_present,
                "ocr_vlm_similarity": report.ocr_vlm_similarity,
                "ocr_model_disagreement": report.ocr_model_disagreement,
                "text_source": report.text_reading.source if report.text_reading else None,
                "text_reading_status": report.text_reading.status if report.text_reading else None,
                "extractor": report.text_reading.engine if report.text_reading else None,
                "extractor_version": report.text_reading.engine_version if report.text_reading else None,
                "record_refs": [store.record_ref(RECORD_KIND, report_id)],
            },
        )
    if not any(item.operation == "document_stored" for item in events):
        store.append_event(
            operation="document_stored",
            reason="Stored the document record linking the archived image to its extracted text.",
            input_payload=hashes,
            output_payload=document.model_dump(mode="json"),
            subject_id=document.document_id,
        )


def _title_from_image(readings: _Readings) -> str | None:
    reading, post = readings.reading, readings.post
    if reading.headline_shown is None or (post is not None and (post.visible_handle or post.platform_guess)):
        return None
    return _clean_detail(" | ".join(part for part in (reading.headline_shown, reading.outlet_shown) if part))


def _document(
    image_sha256: str, image: ImageInspection, readings: _Readings, text_sha256: str | None, url: str | None, title: str | None
) -> StoredDocument:
    text = readings.text or ""
    supplied_title, shown_title = _clean_detail(title), _title_from_image(readings)
    return StoredDocument(
        document_id=screenshot_document_id(image_sha256, text_sha256),
        input_method="manual_text",
        requested_url=None,
        final_url=None,
        raw_sha256=image_sha256,
        raw_content_type=MIME_BY_FORMAT[image.container_format],
        text_sha256=text_sha256,
        title=supplied_title or shown_title,
        site_name=None,
        authors=[],
        published_at=None,
        fetched_at=datetime.now(timezone.utc),
        metadata={
            "provenance": PROVENANCE_LABEL,
            "content_kind": "social_post" if readings.kind is ProvenanceClass.SCREENSHOT_OF_POST else "excerpt",
            "source_label": None,
            "headline_only": readings.kind is ProvenanceClass.SCREENSHOT_OF_HEADLINE,
            "title_source": "supplied" if supplied_title else "read_from_image" if shown_title else None,
            "unverified_user_supplied_url": _clean_detail(url),
            "source_url_fetched": False,
            "word_count": len(text.split()),
            "character_count": len(text),
        },
    )


def _run_extractors(
    raw: bytes, image: ImageInspection, ocr: OcrExtractor | None, vlm: VlmExtractor | None
) -> tuple[OcrResult | str | None, ExtractedPostMetadata | None]:
    mime = MIME_BY_FORMAT[image.container_format]
    return ocr(raw, mime) if ocr else None, vlm(raw, mime) if vlm else None


def _is_supplied(ocr_text: str | None, vlm_post: ExtractedPostMetadata | None) -> bool:
    return bool((ocr_text or "").strip() or (vlm_post is not None and vlm_post.body_text.strip()))


def ingest_screenshot(
    raw_bytes: bytes,
    declared_mime: str | None,
    store: Store,
    ocr_text: str | None = None,
    vlm_post: ExtractedPostMetadata | None = None,
    unverified_source_url: str | None = None,
    title: str | None = None,
    *,
    ocr_extractor: OcrExtractor | None = None,
    vlm_extractor: VlmExtractor | None = None,
) -> tuple[StoredDocument, ScreenshotProvenanceReport]:
    try:
        image = inspect_image_bytes(raw_bytes, declared_mime)
        reads_image = ocr_extractor is not None and not _is_supplied(ocr_text, vlm_post)
        found, found_post = _run_extractors(
            raw_bytes, image, ocr_extractor if reads_image else None, vlm_extractor if vlm_post is None else None
        )
        result = found if isinstance(found, OcrResult) else OcrResult("read", text=found) if reads_image else None
        text = result.text if result is not None else ocr_text
        readings = _read(text, found_post if vlm_post is None else vlm_post, result)
    except ScreenshotError as exc:
        record_refusal(store, exc, len(raw_bytes))
        raise
    image_sha256 = store.put_blob(raw_bytes)
    text_sha256 = store.put_blob(readings.text.encode("utf-8")) if readings.text is not None else None
    document = _document(image_sha256, image, readings, text_sha256, unverified_source_url, title)
    report = _report(document.document_id, image_sha256, image, readings)
    report_id = _report_id(report)
    with _persist_lock:
        document = _save_document(store, document)
        report = _save_report(store, report_id, report)
        _append_missing_events(store, document, report_id, report)
    return document.to_public(), report


def record_refusal(store: Store, error: ScreenshotError, size: int) -> None:
    store.append_event(
        operation="screenshot_ingest_failed",
        reason="A user-supplied image was refused before storage.",
        input_payload={"size": size},
        output_payload={"code": error.code},
        metadata={"code": error.code, "size": size},
    )


def _stored_text(store: Store, document: StoredDocument, report: ScreenshotProvenanceReport) -> str | None:
    read = report.text_reading is not None and report.text_reading.source == "machine_read"
    return store.get_blob(document.text_sha256).decode("utf-8") if read and document.text_sha256 else None


def ingest_screenshot_request(
    request: ScreenshotIngestRequest, store: Store, *, ocr_extractor: OcrExtractor | None = None
) -> ScreenshotIngestResponse:
    try:
        raw = decode_image(request.image_base64)
    except ScreenshotError as exc:
        record_refusal(store, exc, len(request.image_base64))
        raise
    started = store.head()
    document, report = ingest_screenshot(
        raw, request.declared_mime, store, request.ocr_text, request.vlm_post, request.unverified_source_url, request.title,
        ocr_extractor=ocr_extractor,
    )
    events = store.events(subject_id=document.document_id)
    stored_before = any(
        item.operation == "document_stored" and started is not None and item.seq <= started.seq for item in events
    )
    submitted: dict[str, Any] = {
        "title": (_clean_detail(request.title), document.title),
        "unverified_source_url": (
            _clean_detail(request.unverified_source_url), document.metadata.get("unverified_user_supplied_url")
        ),
    }
    return ScreenshotIngestResponse(
        already_stored=stored_before,
        document=document,
        provenance=report,
        read_text=_stored_text(store, document, report),
        ignored_details=[name for name, (given, kept) in submitted.items() if given and given != kept],
        audit_events=events,
        audit_verification=store.verify_ledger(),
        limitations=report.limitations,
    )


def shows_only_a_headline(document: StoredDocument) -> bool:
    return document.metadata.get("provenance") == PROVENANCE_LABEL and document.metadata.get("headline_only") is True


def lookup_provenance(store: Store, document_id: str) -> ProvenanceLookup:
    reports = [
        ScreenshotProvenanceReport.model_validate(body) for body in store.list_records(RECORD_KIND, subject_id=document_id)
    ]
    return ProvenanceLookup(
        latest=reports[-1] if reports else None,
        report_count=len(reports),
        any_ocr_model_disagreement=any(item.ocr_model_disagreement for item in reports),
        limitations=reports[-1].limitations if reports else SCREENSHOT_LIMITATIONS,
    )
