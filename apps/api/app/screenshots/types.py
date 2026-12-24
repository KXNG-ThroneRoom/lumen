from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models import AuditVerification
from ..storage import LedgerEvent, StoredDocument

SCREENSHOT_NOTICE = (
    "User-supplied screenshot/image; platform UI can be edited or cropped; absence of Content Credentials (C2PA) is normal "
    "and is not evidence of manipulation."
)
C2PA_ABSENCE_NOTE = "Absence of Content Credentials (C2PA) is normal and is not evidence of manipulation."
C2PA_PRESENT_NOTE = "A Content Credentials (C2PA) marker was found. Its signature and contents were not checked."
OCR_MODEL_DISAGREEMENT_WARNING = (
    "OCR and vision-model text diverged; inspect original screenshot before trusting extracted quotes."
)
SUPPLIED_TEXT_LIMITATION = (
    "The text was supplied with the image. It can contain reading mistakes, and Lumen did not compare it with the pixels."
)
SCREENSHOT_LIMITATIONS: list[str] = [
    SCREENSHOT_NOTICE,
    "This report lists signals read from the file. It does not judge whether the image shows what it appears to show.",
    "A name, handle, date or link visible in an image is text in a picture. It does not identify who posted it.",
    "File details such as software names, sizes and metadata can be changed or removed by ordinary apps.",
    SUPPLIED_TEXT_LIMITATION,
    "Any link supplied with the image was kept as an unverified label and was not opened.",
]
MAX_BODY_CHARS = 200_000
MAX_SHOWN_TEXT_CHARS = 500
MAX_DETAIL_CHARS = 200
MAX_LINK_CHARS = 2048
MAX_CUES = 20

ContainerFormat = Literal["png", "jpeg", "webp"]
MissingContext = Literal["missing_url", "missing_timestamp", "headline_only", "possible_crop", "missing_full_thread"]
TextSource = Literal["supplied_text", "machine_read", "vision_model", "none"]
ReadingStatus = Literal["read", "not_needed", "not_tried", "no_text", "not_installed", "turned_off", "timed_out", "failed"]
DroppedReason = Literal[
    "status_bar", "address_bar", "navigation", "interaction_counts", "outlet_name", "side_column", "unreadable_marks"
]

HANDLE_PATTERN = r"[A-Za-z0-9_](?:[A-Za-z0-9_.\-]{0,62}[A-Za-z0-9_])?(?:@[A-Za-z0-9.\-]{1,80}\.[A-Za-z]{2,24})?"
_HANDLE = re.compile(HANDLE_PATTERN)


def clean_line(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    kept = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Cs") else ch for ch in value)
    return " ".join(kept.split())[:limit].rstrip() or None


def normalize_handle(value: str | None) -> str | None:
    words = (clean_line(value, MAX_DETAIL_CHARS) or "").split()
    if not words or (len(words) > 1 and not words[0].startswith("@")):
        return None
    candidate = words[0].removeprefix("@").rstrip(".,:;")
    return candidate if _HANDLE.fullmatch(candidate) else None


def handle_disclosure(handle: str) -> str:
    return f"handle shown in image: @{handle} (unverified)"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProvenanceClass(str, Enum):
    SCREENSHOT_OF_POST = "screenshot_of_post"
    SCREENSHOT_OF_HEADLINE = "screenshot_of_headline"
    SCREENSHOT_OF_ARTICLE_EXCERPT = "screenshot_of_article_excerpt"
    CHART_OR_GRAPHIC = "chart_or_graphic"
    UNKNOWN_IMAGE = "unknown_image"


class ProvenanceSignal(_Strict):
    signal_id: str
    value: str
    explanation: str
    limitation: str


class ExtractedPostMetadata(_Strict):
    platform_guess: str | None = Field(default=None, max_length=MAX_DETAIL_CHARS)
    visible_handle: str | None = Field(default=None, max_length=MAX_DETAIL_CHARS)
    handle_disclosure: str | None = None
    timestamp_text: str | None = Field(default=None, max_length=MAX_DETAIL_CHARS)
    body_text: str = Field(max_length=MAX_BODY_CHARS)
    quoted_post_text: str | None = Field(default=None, max_length=MAX_BODY_CHARS)
    link_text: str | None = Field(default=None, max_length=MAX_LINK_CHARS)
    truncation_cues: list[str] = Field(default_factory=list, max_length=MAX_CUES)

    @model_validator(mode="after")
    def _handle_is_always_labeled_unverified(self) -> "ExtractedPostMetadata":
        self.visible_handle = normalize_handle(self.visible_handle)
        self.handle_disclosure = handle_disclosure(self.visible_handle) if self.visible_handle else None
        return self


class ImageInspection(_Strict):
    container_format: ContainerFormat
    declared_mime: str | None
    mime_mismatch: bool
    byte_size: int = Field(ge=1)
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    has_exif: bool
    exif_software: str | None
    has_camera_exif: bool
    has_xmp: bool
    c2pa_present: bool
    screen_geometry_match: bool
    perceptual_hash: str


class DroppedText(_Strict):
    text: str = Field(max_length=MAX_DETAIL_CHARS)
    reason: DroppedReason


class TextReading(_Strict):
    source: TextSource
    status: ReadingStatus
    message: str
    engine: str | None = None
    engine_version: str | None = None
    language: str | None = None
    headline_shown: str | None = None
    outlet_shown: str | None = None
    uncertain_words: list[str] = Field(default_factory=list)
    possible_gaps: list[str] = Field(default_factory=list)
    dropped: list[DroppedText] = Field(default_factory=list)


class ScreenshotProvenanceReport(_Strict):
    document_id: str
    image_sha256: str
    perceptual_hash: str
    container_format: ContainerFormat
    declared_mime: str | None
    mime_mismatch: bool
    byte_size: int = Field(ge=1)
    width: int | None
    height: int | None
    has_exif: bool
    exif_software: str | None
    c2pa_present: bool
    c2pa_note: str
    screen_geometry_match: bool
    provenance_class: ProvenanceClass
    missing_context: list[MissingContext]
    ocr_vlm_similarity: float | None = Field(ge=0, le=1)
    ocr_model_disagreement: bool
    extracted_post: ExtractedPostMetadata | None
    text_reading: TextReading | None = None
    signals: list[ProvenanceSignal]
    limitations: list[str] = Field(min_length=1)
    created_at: datetime

    @model_validator(mode="after")
    def _required_disclosures(self) -> "ScreenshotProvenanceReport":
        if C2PA_ABSENCE_NOTE not in self.c2pa_note:
            raise ValueError("the C2PA note must say that absence is normal")
        if SCREENSHOT_NOTICE not in self.limitations:
            raise ValueError("the screenshot notice must be listed in the limitations")
        if self.ocr_model_disagreement and OCR_MODEL_DISAGREEMENT_WARNING not in self.limitations:
            raise ValueError("a disagreement between the two readings must be disclosed")
        return self


class ScreenshotIngestRequest(_Strict):
    image_base64: str = Field(min_length=1)
    declared_mime: str | None = Field(default=None, max_length=100)
    ocr_text: str | None = None
    vlm_post: ExtractedPostMetadata | None = None
    unverified_source_url: str | None = Field(default=None, max_length=MAX_LINK_CHARS)
    title: str | None = Field(default=None, max_length=500)


class ScreenshotIngestResponse(_Strict):
    schema_version: str = "lumen.ingest.screenshot.v1"
    mode: str = "screenshot_ingest"
    already_stored: bool
    document: StoredDocument
    provenance: ScreenshotProvenanceReport
    read_text: str | None = None
    provenance_notice: str = SCREENSHOT_NOTICE
    ignored_details: list[str]
    audit_events: list[LedgerEvent]
    audit_verification: AuditVerification
    limitations: list[str] = Field(min_length=1)
    limitations_ref: str = "LIMITATIONS.md"


class ProvenanceLookup(_Strict):
    latest: ScreenshotProvenanceReport | None
    report_count: int = Field(ge=0)
    any_ocr_model_disagreement: bool
    limitations: list[str] = Field(min_length=1)
