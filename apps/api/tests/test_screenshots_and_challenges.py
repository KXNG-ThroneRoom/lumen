from __future__ import annotations

import ast
import base64
import io
import json
import re
import struct
import sys
import time
import tokenize
import types
import zlib
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.briefing_v1 import build_document_briefing
from app.challenges import (
    ChallengeError,
    ChallengeSubmission,
    ResolutionRequest,
    list_challenges,
    resolve_challenge,
    submit_challenge,
)
from app.challenges.store_ops import KNOWN_RULE_VERSIONS
from app.evidence.proximity import classify_source_proximity
from app.evidence.types import SourceProximity
from app.ingest import ingest_text
from app.llm import FakeLLM
from app.rhetoric import analyze_framing
from app.screenshots import (
    C2PA_ABSENCE_NOTE,
    MAX_IMAGE_BYTES,
    OCR_MODEL_DISAGREEMENT_WARNING,
    SCREENSHOT_NOTICE,
    ExtractedPostMetadata,
    ProvenanceClass,
    ScreenshotError,
    ScreenshotProvenanceReport,
    ingest_screenshot,
    inspect_image_bytes,
)
from app.screenshots import extract, provenance
from app.screenshots.cues import changed_figures_or_negation, content_text, read_post, text_similarity, truncation_cues
from app.screenshots.provenance import matches_screen_geometry
from app.storage import Store, StorageError, manual_text_document_id, screenshot_document_id

APP = Path(main.__file__).parent
PHONE = (1170, 2532)
NOTICE = (
    "User-supplied screenshot/image; platform UI can be edited or cropped; absence of Content Credentials (C2PA) is normal "
    "and is not evidence of manipulation."
)
BODY = "The harbor authority closed the Salt Point ferry terminal on Friday. Crews found cracks in 12 beams."
POST = (
    "Jane Doe\n@jane_doe\n"
    "The harbor authority closed the Salt Point ferry terminal on Friday after crews found cracks ...see more\n"
    "3:45 PM · Jan 5, 2026\n12K Likes 300 Reposts"
)
HEADLINE = "Harbor Authority Closes Salt Point Ferry Terminal"
VERDICT_WORDS = re.compile(r"\b(?:real|authentic\w*|genuine\w*|fake\w*|deepfake\w*|doctored|forged|forgery|hoax)\b", re.IGNORECASE)


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(size: tuple[int, int] = PHONE, *extra: tuple[bytes, bytes]) -> bytes:
    width, height = size
    rows = b"".join(b"\x00" + bytes((column + row) % 256 for column in range(width)) for row in range(height))
    chunks = [(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)), *extra, (b"IDAT", zlib.compress(rows, 1)), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(png_chunk(kind, data) for kind, data in chunks)


def tiff(tags: dict[int, str], order: str = "<") -> bytes:
    start = 8 + 2 + 12 * len(tags) + 4
    entries, values = b"", b""
    for tag, text in sorted(tags.items()):
        raw = text.encode() + b"\x00"
        held = raw.ljust(4, b"\x00") if len(raw) <= 4 else struct.pack(order + "I", start + len(values))
        entries += struct.pack(order + "HHI", tag, 2, len(raw)) + held
        values += raw if len(raw) > 4 else b""
    mark = b"II" if order == "<" else b"MM"
    return mark + struct.pack(order + "HIH", 42, 8, len(tags)) + entries + b"\x00" * 4 + values


def segment(marker: int, data: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(data) + 2) + data


def jpeg(size: tuple[int, int] = PHONE, *extra: bytes, frame: int = 0xC0) -> bytes:
    width, height = size
    blocks = ((width + 7) // 8) * ((height + 7) // 8)
    padding = -2 * blocks % 8
    scan = bytearray((2 * blocks + 7) // 8)
    scan[-1] |= (1 << padding) - 1
    table = bytes([1, *([0] * 15), 0])
    return b"".join(
        [
            b"\xff\xd8", *extra, segment(0xDB, b"\x00" + b"\x01" * 64),
            segment(frame, struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"),
            segment(0xC4, b"\x00" + table), segment(0xC4, b"\x10" + table),
            segment(0xDA, b"\x01\x01\x00\x00\x3f\x00"), bytes(scan), b"\xff\xd9",
        ]
    )


EXIF_SEGMENT = segment(0xE1, b"Exif\x00\x00" + tiff({0x0131: "Picture Tool 9"}))


def jumbf(content_type: bytes, label: bytes, payload: bytes = b"") -> bytes:
    description = b"jumd" + content_type.ljust(16, b"\x00") + b"\x03" + label + b"\x00"
    inner = struct.pack(">I", len(description) + 4) + description + payload
    return struct.pack(">I", len(inner) + 8) + b"jumb" + inner


MANIFEST = jumbf(b"c2pa\x00\x11\x00\x10\x80\x00\x00\xaa\x00\x38\x9b\x71", b"c2pa")
GENERIC_BOX = jumbf(b"json\x00\x11\x00\x10\x80\x00\x00\xaa\x00\x38\x9b\x71", b"notes", b'{"text": "c2pa jumb"}')
UNLABELED_C2PA_TYPE_BOX = jumbf(b"c2paXXXX", b"notes")
C2PA_SEGMENT = segment(0xEB, b"JP\x00\x01\x00\x00\x00\x01" + MANIFEST)


def webp_chunk(kind: bytes, data: bytes) -> bytes:
    return kind + struct.pack("<I", len(data)) + data + b"\x00" * (len(data) % 2)


def webp(size: tuple[int, int] = PHONE, *extra: tuple[bytes, bytes], extended: bool = False) -> bytes:
    fields = [(size[0] - 1, 14), (size[1] - 1, 14), (0, 1), (0, 3), (0, 1), (0, 1), (0, 1)]
    for symbol in (120, 120, 120, 255):
        fields += [(1, 1), (0, 1), (1, 1), (symbol, 8)]
    fields += [(1, 1), (0, 1), (0, 1), (0, 1)]
    value = shift = 0
    for number, width in fields:
        value |= number << shift
        shift += width
    chunks = [(b"VP8L", b"\x2f" + value.to_bytes((shift + 7) // 8, "little")), *extra]
    if extra or extended:
        canvas = (size[0] - 1).to_bytes(3, "little") + (size[1] - 1).to_bytes(3, "little")
        flags = (8 if any(kind == b"EXIF" for kind, _ in extra) else 0) | (4 if any(kind == b"XMP " for kind, _ in extra) else 0)
        chunks.insert(0, (b"VP8X", bytes([flags, 0, 0, 0]) + canvas))
    content = b"WEBP" + b"".join(webp_chunk(kind, data) for kind, data in chunks)
    return b"RIFF" + struct.pack("<I", len(content)) + content


SMALL = png((60, 40))


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("LUMEN_MODEL", raising=False)
    with Store(tmp_path / "data") as opened:
        yield opened


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def post(body: str, **details) -> ExtractedPostMetadata:
    return ExtractedPostMetadata(body_text=body, **details)


def read(store: Store, text: str | None = None, vlm: ExtractedPostMetadata | None = None, raw: bytes = SMALL):
    return ingest_screenshot(raw, "image/png", store, ocr_text=text, vlm_post=vlm)[1]


def payload(raw: bytes = SMALL, **details) -> dict:
    return {"image_base64": base64.b64encode(raw).decode(), **details}


def operations(store: Store, document_id: str) -> list[str]:
    return [event.operation for event in store.events(subject_id=document_id)]


@pytest.mark.parametrize(
    ("raw", "kind", "size"),
    [
        (png(), "png", PHONE),
        (jpeg(), "jpeg", PHONE),
        (jpeg((801, 603), frame=0xC2), "jpeg", (801, 603)),
        (webp(), "webp", PHONE),
        (webp((801, 603), extended=True), "webp", (801, 603)),
    ],
    ids=["png", "jpeg", "jpeg_progressive", "webp", "webp_extended"],
)
def test_formats_and_sizes_are_read_from_the_bytes(raw, kind, size):
    found = inspect_image_bytes(raw, None)
    assert (found.container_format, found.width, found.height) == (kind, *size)
    assert found.byte_size == len(raw) and not found.mime_mismatch and found.declared_mime is None
    assert found.screen_geometry_match is (size == PHONE)
    assert not (found.has_exif or found.has_xmp or found.c2pa_present or found.exif_software)
    assert found == inspect_image_bytes(raw, None)


def test_lossy_webp_size_is_read():
    frame = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 801, 603)
    content = b"WEBP" + webp_chunk(b"VP8 ", frame)
    found = inspect_image_bytes(b"RIFF" + struct.pack("<I", len(content)) + content)
    assert (found.width, found.height) == (801, 603)


@pytest.mark.parametrize(
    ("raw", "declared", "mismatch"),
    [
        (SMALL, "image/png", False),
        (SMALL, "IMAGE/PNG; charset=binary", False),
        (SMALL, "image/jpeg", True),
        (jpeg((16, 16)), "image/jpg", False),
        (jpeg((16, 16)), "image/webp", True),
        (webp((16, 16)), "image/webp", False),
        (webp((16, 16)), "text/plain", True),
    ],
    ids=[f"type{number}" for number in range(7)],
)
def test_declared_type_is_compared_with_the_detected_format(raw, declared, mismatch):
    assert inspect_image_bytes(raw, declared).mime_mismatch is mismatch


def test_jpeg_exif_and_content_credentials(store):
    raw = jpeg((800, 600), EXIF_SEGMENT, segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x/>"), C2PA_SEGMENT)
    _, report = ingest_screenshot(raw, "image/jpeg", store)
    assert report.has_exif and report.exif_software == "Picture Tool 9"
    assert report.c2pa_present and "not checked" in report.c2pa_note
    assert C2PA_ABSENCE_NOTE in report.c2pa_note and "not evidence of manipulation" in report.c2pa_note
    assert {item.signal_id: item.value for item in report.signals}["xmp_present"] == "true"


@pytest.mark.parametrize("raw", [SMALL, jpeg((16, 16)), webp((16, 16))], ids=["png", "jpeg", "webp"])
def test_missing_content_credentials_are_called_normal(store, raw):
    _, report = ingest_screenshot(raw, None, store)
    assert not report.c2pa_present and report.c2pa_note == C2PA_ABSENCE_NOTE
    assert "not evidence of manipulation" in report.c2pa_note and NOTICE == SCREENSHOT_NOTICE in report.limitations


def test_png_and_webp_metadata_blocks():
    exif = tiff({0x0131: "Kit"}, order=">")
    xmp = b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<x/>"
    found = inspect_image_bytes(png((40, 40), (b"eXIf", exif), (b"iTXt", xmp), (b"caBX", MANIFEST)))
    assert (found.has_exif, found.exif_software, found.has_xmp, found.c2pa_present) == (True, "Kit", True, True)
    found = inspect_image_bytes(webp((40, 40), (b"EXIF", exif), (b"XMP ", b"<x/>"), (b"C2PA", MANIFEST)))
    assert (found.has_exif, found.exif_software, found.has_xmp, found.c2pa_present) == (True, "Kit", True, True)


@pytest.mark.parametrize(
    "chunk",
    [
        (b"tEXt", b"Software\x00Snip\x07 Tool"),
        (b"zTXt", b"Software\x00\x00" + zlib.compress(b"Snip Tool")),
        (b"iTXt", b"Software\x00\x00\x00en\x00\x00Snip Tool"),
        (b"iTXt", b"Software\x00\x01\x00\x00\x00" + zlib.compress(b"Snip Tool")),
    ],
)
def test_png_software_text(chunk):
    found = inspect_image_bytes(png((40, 40), chunk))
    assert found.exif_software == "Snip Tool" and not found.has_exif


def test_marker_words_outside_a_metadata_block_do_not_count():
    found = inspect_image_bytes(png((40, 40), (b"tEXt", b"Comment\x00jumb c2pa caBX Exif http://ns.adobe.com/xap/")))
    assert not (found.c2pa_present or found.has_exif or found.has_xmp)


def test_compressed_metadata_cannot_expand_without_limit():
    bomb = zlib.compress(b"A" * 20_000_000)
    found = inspect_image_bytes(png((40, 40), (b"zTXt", b"Software\x00\x00" + bomb)))
    assert len(found.exif_software) <= 200


@pytest.mark.parametrize("filler", [b" ", b"A"], ids=["blank", "text"])
def test_many_compressed_chunks_share_one_budget(monkeypatch, filler):
    sizes, original = [], provenance._inflate

    def counted(data, limit):
        shown = original(data, limit)
        sizes.append(len(shown))
        return shown

    monkeypatch.setattr(provenance, "_inflate", counted)
    bomb = (b"zTXt", b"Software\x00\x00" + zlib.compress(filler * 5_000_000))
    raw = png((40, 40), *[bomb] * 300)
    started = time.perf_counter()
    found = inspect_image_bytes(raw)
    assert time.perf_counter() - started < 1
    assert sum(sizes) <= 64 * 1024 and len(sizes) == 1
    assert found.exif_software == (None if filler == b" " else "A" * 200)


def test_compressed_chunk_count_is_capped(monkeypatch):
    calls, original = [], provenance._inflate
    monkeypatch.setattr(provenance, "_inflate", lambda data, limit: calls.append(limit) or original(data, limit))
    blank = (b"zTXt", b"Software\x00\x00" + zlib.compress(b" "))
    named = (b"zTXt", b"Software\x00\x00" + zlib.compress(b"Snip Tool"))
    assert inspect_image_bytes(png((40, 40), *[blank] * 300, named)).exif_software is None
    assert len(calls) == provenance.MAX_COMPRESSED_TEXT_CHUNKS == 64


def test_only_the_first_usable_software_name_is_kept(monkeypatch):
    seen, original = [], provenance._software_text
    monkeypatch.setattr(provenance, "_software_text", lambda *given: seen.append(given) or original(*given))
    chunks = [(b"tEXt", b"Software\x00  "), *[(b"tEXt", b"Software\x00Tool %d" % number) for number in range(5000)]]
    assert inspect_image_bytes(png((40, 40), *chunks)).exif_software == "Tool 0"
    assert len(seen) == 2


@pytest.mark.parametrize(
    "raw",
    [
        png((40, 40), (b"caBX", GENERIC_BOX)),
        jpeg((16, 16), segment(0xEB, b"JP\x00\x01\x00\x00\x00\x01" + GENERIC_BOX)),
        jpeg((16, 16), segment(0xEB, b"JP\x00\x01\x00\x00\x00\x01" + UNLABELED_C2PA_TYPE_BOX)),
        webp((16, 16), (b"C2PA", GENERIC_BOX)),
        png((40, 40), (b"caBX", b"\x00\x00\x00\x08jumb")),
    ],
    ids=["png", "jpeg", "jpeg_c2pa_type_wrong_label", "webp", "bare"],
)
def test_generic_metadata_boxes_are_not_content_credentials(raw):
    assert not inspect_image_bytes(raw).c2pa_present


def test_labeled_manifest_boxes_are_content_credentials():
    extended = b"\x00\x00\x00\x01jumb" + struct.pack(">Q", len(MANIFEST) + 8) + MANIFEST[8:]
    for box in (MANIFEST, extended, jumbf(b"", b"c2pa")):
        assert inspect_image_bytes(jpeg((16, 16), segment(0xEB, b"JP\x00\x01\x00\x00\x00\x01" + box))).c2pa_present


def huge_png() -> bytes:
    header = struct.pack(">IIBBBBB", 10_000, 4_001, 8, 0, 0, 0, 0)
    chunks = [(b"IHDR", header), (b"IDAT", zlib.compress(b"\x00")), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(png_chunk(kind, data) for kind, data in chunks)


def riff(*chunks: tuple[bytes, bytes]) -> bytes:
    content = b"WEBP" + b"".join(webp_chunk(kind, data) for kind, data in chunks)
    return b"RIFF" + struct.pack("<I", len(content)) + content


CANVAS = (b"VP8X", bytes(4) + b"\x0f\x00\x00" * 2)
BIG_FRAME = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 16_000, 16_000)


@pytest.mark.parametrize(
    "raw",
    [
        huge_png(),
        jpeg((16, 16), segment(0xC0, struct.pack(">BHHB", 8, 65_000, 65_000, 1) + b"\x01\x11\x00")),
        riff((b"VP8 ", BIG_FRAME)),
        riff(CANVAS, (b"VP8 ", BIG_FRAME)),
        riff(CANVAS, (b"ANMF", bytes(16) + webp_chunk(b"VP8 ", BIG_FRAME))),
    ],
    ids=["png", "jpeg", "webp", "webp_canvas", "webp_animation"],
)
def test_too_many_pixels_are_refused_before_any_other_work(store, client, monkeypatch, raw):
    def unexpected(*given):
        raise AssertionError("work ran on an oversized image")

    monkeypatch.setattr(provenance, "dhash_hex", unexpected)
    monkeypatch.setattr(provenance, "_note_png_chunk", unexpected)
    with pytest.raises(ScreenshotError) as caught:
        ingest_screenshot(raw, None, store, ocr_extractor=unexpected, vlm_extractor=unexpected)
    assert caught.value.code == "image_too_large"
    answer = client.post("/ingest/screenshot", json=payload(raw))
    assert answer.status_code == 422 and answer.json()["detail"]["code"] == "image_too_large"


@pytest.mark.parametrize(
    "raw",
    [
        b"\x89PNG\r\n\x1a\n" + b"".join(
            png_chunk(kind, data)
            for kind, data in [(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 0, 0, 0, 0)), (b"IDAT", b""), (b"IEND", b"")]
        ),
        riff(CANVAS, (b"ANMF", b"")),
        riff(CANVAS, (b"ANMF", bytes(16))),
        jpeg((16, 16)).partition(b"\xff\xda")[0] + segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\xff\xd9",
    ],
    ids=["png", "webp_empty_frame", "webp_header_only", "jpeg"],
)
def test_files_without_pixel_data_are_refused(client, raw):
    answer = client.post("/ingest/screenshot", json=payload(raw))
    assert answer.status_code == 422 and answer.json()["detail"]["code"] == "corrupt_image"


def test_animated_webp_with_a_frame_is_accepted():
    frame = b"\x00\x00\x00\x9d\x01\x2a" + struct.pack("<HH", 16, 16)
    found = inspect_image_bytes(riff(CANVAS, (b"ANMF", bytes(16) + webp_chunk(b"VP8 ", frame))))
    assert (found.width, found.height) == (16, 16)


@pytest.mark.parametrize("block", [b"", b"II", b"II*\x00\xff\xff\xff\xff", b"MM\x00*\x00\x00\x00\x08\xff\xff", b"junkjunkjunk"])
def test_damaged_exif_is_reported_without_details(block):
    found = inspect_image_bytes(jpeg((16, 16), segment(0xE1, b"Exif\x00\x00" + block)))
    assert found.has_exif and found.exif_software is None


def test_screen_geometry():
    assert matches_screen_geometry(1170, 2532, False) and matches_screen_geometry(2532, 1170, False)
    assert matches_screen_geometry(1920, 1080, False)
    assert not matches_screen_geometry(1170, 2532, True)
    assert not matches_screen_geometry(4032, 3024, False) and not matches_screen_geometry(90, 200, False)
    camera = segment(0xE1, b"Exif\x00\x00" + tiff({0x010F: "Camera Maker", 0x0110: "Model"}))
    assert not inspect_image_bytes(jpeg(PHONE, camera)).screen_geometry_match


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"", "empty_image"),
        (b"%PDF-1.7 hello", "unsupported_image"),
        (b"GIF89a" + b"\x00" * 40, "unsupported_image"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "unsupported_image"),
        (b"RIFF\x04\x00\x00\x00WAVE", "unsupported_image"),
        (SMALL[:-12], "corrupt_image"),
        (SMALL[:20], "corrupt_image"),
        (SMALL[:20] + b"\xff" + SMALL[21:], "corrupt_image"),
        (png((0, 5)), "corrupt_image"),
        (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IEND", b""), "corrupt_image"),
        (jpeg((16, 16))[:-2], "corrupt_image"),
        (jpeg((16, 16))[:30], "corrupt_image"),
        (b"\xff\xd8\xff\xd9", "corrupt_image"),
        (webp((16, 16))[:-4], "corrupt_image"),
        (b"RIFF\x04\x00\x00\x00WEBP", "corrupt_image"),
        (SMALL + b"\x00" * MAX_IMAGE_BYTES, "image_too_large"),
    ],
    ids=[f"file{number}" for number in range(16)],
)
def test_unusable_files_are_refused(store, client, raw, code):
    with pytest.raises(ScreenshotError) as caught:
        inspect_image_bytes(raw, "image/png")
    assert caught.value.code == code
    if raw:
        answer = client.post("/ingest/screenshot", json=payload(raw))
        assert answer.status_code == 422 and answer.json()["detail"]["code"] == code
        assert store.events()[-1].operation == "screenshot_ingest_failed"
        assert store.list_records(extract.RECORD_KIND) == [] and store.verify_ledger().valid


@pytest.mark.parametrize("raw", [png((20, 20), (b"eXIf", tiff({0x0131: "Kit tool"}))), jpeg((20, 20), EXIF_SEGMENT, C2PA_SEGMENT),
                                 webp((20, 20), (b"EXIF", tiff({0x0131: "Kit tool"})))],
                         ids=["png", "jpeg", "webp"])
def test_cut_or_altered_files_never_crash(raw):
    for index in range(len(raw)):
        for candidate in (raw[:index], raw[:index] + bytes([raw[index] ^ 0xFF]) + raw[index + 1 :]):
            try:
                inspect_image_bytes(candidate)
            except ScreenshotError:
                pass


def test_fingerprint_without_and_with_a_decoder(monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    plain = inspect_image_bytes(SMALL).perceptual_hash
    assert re.fullmatch(r"byteband:[0-9a-f]{16}", plain) and plain == inspect_image_bytes(SMALL).perceptual_hash

    class Picture:
        width, height = 60, 40

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def convert(self, mode):
            assert mode == "L"
            return self

        def resize(self, size):
            assert size == (9, 8)
            return self

        def tobytes(self):
            return bytes([9, 8, 7, 6, 5, 4, 3, 2, 1] * 4 + [1, 2, 3, 4, 5, 6, 7, 8, 9] * 4)

    package = types.ModuleType("PIL")
    package.Image = types.SimpleNamespace(open=lambda source, formats: Picture())
    monkeypatch.setitem(sys.modules, "PIL", package)
    assert inspect_image_bytes(SMALL).perceptual_hash == "dhash:ffffffff00000000"
    monkeypatch.setattr(Picture, "width", 10_000_000)
    assert inspect_image_bytes(SMALL).perceptual_hash == plain


def test_undecoded_fingerprint_says_so(store, monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    signal = {item.signal_id: item for item in read(store).signals}["perceptual_hash"]
    assert "not decoded" in signal.explanation


def test_truncated_post_is_flagged_and_its_handle_is_unverified(store):
    report = read(store, POST)
    shown = report.extracted_post
    assert report.provenance_class is ProvenanceClass.SCREENSHOT_OF_POST
    assert shown.visible_handle == "jane_doe"
    assert shown.handle_disclosure == "handle shown in image: @jane_doe (unverified)"
    assert shown.truncation_cues == ["...see more"]
    assert shown.timestamp_text == "3:45 PM · Jan 5, 2026"
    assert report.missing_context == ["missing_url", "possible_crop"]
    assert {item.signal_id: item.value for item in report.signals}["visible_handle"] == shown.handle_disclosure


def test_headline_only_picture(store):
    report = read(store, HEADLINE)
    assert report.provenance_class is ProvenanceClass.SCREENSHOT_OF_HEADLINE
    assert report.missing_context == ["missing_url", "missing_timestamp", "headline_only"]
    signal = {item.signal_id: item for item in report.signals}["headline_only"]
    assert "Only a headline is visible" in signal.explanation


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (BODY, ProvenanceClass.SCREENSHOT_OF_ARTICLE_EXCERPT),
        (f"{HEADLINE}\nJan 5, 2026\n{BODY}", ProvenanceClass.SCREENSHOT_OF_ARTICLE_EXCERPT),
        ("Is the Salt Point Bridge Safe to Cross?", ProvenanceClass.SCREENSHOT_OF_HEADLINE),
        ("New U.S. Harbor Rules Delay Salt Point Ferry", ProvenanceClass.SCREENSHOT_OF_HEADLINE),
        ("Facebook said on Monday that it would close an office in Salt Point.", ProvenanceClass.SCREENSHOT_OF_ARTICLE_EXCERPT),
        ("Ferry fares by year\n2020 12%\n2021 14%\n2022 19%\n2023 22%\nSource: port office", ProvenanceClass.CHART_OR_GRAPHIC),
        ("Truth Social\nThe terminal is closed", ProvenanceClass.SCREENSHOT_OF_POST),
        ("The terminal is closed\n4 ReTruths 12 Likes", ProvenanceClass.SCREENSHOT_OF_POST),
        ("9:41", ProvenanceClass.UNKNOWN_IMAGE),
        (None, ProvenanceClass.UNKNOWN_IMAGE),
        ("  \n ", ProvenanceClass.UNKNOWN_IMAGE),
    ],
)
def test_picture_kinds(store, text, kind):
    assert read(store, text).provenance_class is kind


@pytest.mark.parametrize(
    ("text", "cues"),
    [
        ("The terminal closed ...see more", ["...see more"]),
        ("The terminal closed… Show more", ["… show more"]),
        ("The terminal closed\nRead more", ["read more"]),
        ("The terminal closed See more", ["see more"]),
        ("The terminal closed after...", ["..."]),
        ("I want to read more\nevery day", []),
        ("Children read more books this year.", []),
        ("Wait... the terminal closed.", []),
    ],
)
def test_truncation_cues(text, cues):
    assert truncation_cues(text) == cues


@pytest.mark.parametrize(
    ("text", "handle"),
    [
        ("Jane Doe @jane_doe · 2h\nThe terminal closed.", "jane_doe"),
        ("@jane.bsky.social: The terminal closed.", "jane.bsky.social"),
        ("Replying to @port_office\nThe terminal closed.", None),
        ("Everyone should write to the office and ask @port_office for the full report today.", None),
        ("Write to jane@example.com", None),
    ],
)
def test_only_an_author_position_yields_a_handle(text, handle):
    found = read_post(text)
    assert found.visible_handle == handle
    assert found.handle_disclosure == (f"handle shown in image: @{handle} (unverified)" if handle else None)


@pytest.mark.parametrize(
    ("text", "platform"),
    [
        ("The terminal closed.\n3:45 PM · Jan 5, 2026 · Twitter for iPhone", "x"),
        ("The terminal closed.\nhttps://bsky.app/profile/jane", "bluesky"),
        ("The senator's retweets drew criticism from the harbor authority on Friday.", None),
    ],
)
def test_platform_is_guessed_only_from_interface_text(text, platform):
    assert read_post(text).platform_guess == platform


def test_thread_context(store):
    assert "missing_full_thread" in read(store, "@jane\nThe terminal closed on Friday 1/7").missing_context
    assert "missing_full_thread" in read(store, "@jane\nThe terminal closed.\nShow this thread").missing_context
    assert "missing_full_thread" not in read(store, "@jane\nThe terminal closed.").missing_context


def test_caller_cannot_mark_a_handle_as_verified(store):
    given = post(BODY, visible_handle="@jane ✓ verified", handle_disclosure="verified account", platform_guess="officially confirmed")
    shown = read(store, vlm=given).extracted_post
    assert shown.handle_disclosure == "handle shown in image: @jane (unverified)" and shown.platform_guess is None
    assert post("x", visible_handle="two words").visible_handle is None
    assert post("x", handle_disclosure="verified").handle_disclosure is None


def test_matching_readings_agree(store):
    report = read(store, POST, post(
        "The harbor authority closed the Salt Point ferry terminal on Friday after crews found cracks ...see more",
        visible_handle="@jane_doe", platform_guess="Twitter",
    ))
    assert report.ocr_vlm_similarity >= 0.7 and not report.ocr_model_disagreement
    assert OCR_MODEL_DISAGREEMENT_WARNING not in report.limitations
    assert report.extracted_post.platform_guess == "x"


@pytest.mark.parametrize(
    ("ocr", "vlm"),
    [
        (BODY, post("A storm sank three fishing boats near the old lighthouse last winter.")),
        (BODY, post(BODY.replace("12 beams", "72 beams"))),
        (BODY, post(BODY.replace("closed", "has not closed"))),
        (f"@jane_doe\n{BODY}", post(BODY, visible_handle="@john_roe")),
    ],
)
def test_diverging_readings_are_disclosed(store, ocr, vlm):
    document, report = ingest_screenshot(SMALL, None, store, ocr_text=ocr, vlm_post=vlm)
    assert report.ocr_model_disagreement and OCR_MODEL_DISAGREEMENT_WARNING in report.limitations
    assert "ocr_model_disagreement" in {item.signal_id for item in report.signals}
    assert store.get_blob(document.text_sha256).decode() == ocr
    assert OCR_MODEL_DISAGREEMENT_WARNING in build_document_briefing(document.document_id, store).limitations


SENTENCE = "The harbor authority said on Friday that repairs to the ferry terminal would cost {} in total this year."


@pytest.mark.parametrize("frame", ["{}", SENTENCE], ids=["alone", "sentence"])
@pytest.mark.parametrize(
    ("ocr", "vlm"),
    [
        ("$1.5M", "$1.5B"),
        ("1.5 million", "1.5 billion"),
        ("500 dollars", "dollars"),
        ("dollars", "500 dollars"),
        ("-5%", "5%"),
        ("\u22125%", "+5%"),
        ("$500", "\u20ac500"),
        ("20%", "20"),
        ("1,5", "15"),
        ("5 percent", "5 percentage points"),
        ("12 of 12", "12"),
    ],
)
def test_changed_figures_are_disclosed_in_both_directions(store, frame, ocr, vlm):
    assert read(store, frame.format(ocr), post(frame.format(vlm))).ocr_model_disagreement
    assert read(store, frame.format(vlm), post(frame.format(ocr))).ocr_model_disagreement


@pytest.mark.parametrize(
    ("ocr", "vlm"),
    [
        ("$1,000", "$1000"),
        ("20%", "20 percent"),
        ("$1.5M", "$1.5 million"),
        ("$1.5bn", "1.5 billion dollars"),
        ("40k", "40,000"),
        ("$5.00", "US$5"),
        ("1.5\nmillion", "1.5 million"),
        ("-5%", "\u22125%"),
        ("\u00a35m", "5 million pounds"),
    ],
)
def test_the_same_figure_written_differently_agrees(store, ocr, vlm):
    for first, second in ((ocr, vlm), (vlm, ocr)):
        assert not read(store, SENTENCE.format(first), post(SENTENCE.format(second))).ocr_model_disagreement


def test_interface_counts_are_not_missing_figures(store):
    seen = f"9:41\n@jane_99 \u00b7 2h\n{BODY}\n3:45 PM \u00b7 Jan 5, 2026\n12K Likes 300 Reposts\n45"
    assert not changed_figures_or_negation(seen, post(BODY))
    assert changed_figures_or_negation(f"$1.5B\n{BODY}", post(BODY))
    assert not changed_figures_or_negation(f"{BODY}\nIt cost $5M.", post(BODY, quoted_post_text="It cost $5 million."))
    assert changed_figures_or_negation(f"{BODY}\nIt cost $5M.", post(BODY, quoted_post_text="It cost $5 billion."))


def test_a_later_clean_reading_does_not_hide_a_disagreement(store, client):
    vlm = post("A storm sank three fishing boats near the old lighthouse.")
    first, _ = ingest_screenshot(SMALL, None, store, ocr_text=BODY, vlm_post=vlm)
    second, _ = ingest_screenshot(SMALL, None, store, ocr_text=BODY)
    assert first == second
    found = client.get(f"/documents/{first.document_id}/provenance").json()
    assert found["report_count"] == 2 and found["any_ocr_model_disagreement"]
    assert not found["latest"]["ocr_model_disagreement"]
    assert OCR_MODEL_DISAGREEMENT_WARNING in build_document_briefing(first.document_id, store).limitations


def test_similarity_counts_word_order():
    assert text_similarity("a b c", "a b c") == 1.0
    assert text_similarity("", "a") == 0.0
    assert text_similarity("the bank sued the city", "the city sued the bank") < 0.7


def test_report_model_enforces_its_disclosures(store):
    body = read(store, BODY).model_dump()
    for change in ({"c2pa_note": "none"}, {"limitations": ["short"]}, {"ocr_model_disagreement": True}, {"verdict": "ok"}):
        with pytest.raises(ValidationError):
            ScreenshotProvenanceReport.model_validate({**body, **change})


def test_reports_never_judge_the_picture(store):
    vlm = post("Something else entirely was written here.", quoted_post_text="Another post.", visible_handle="jane")
    raw = jpeg(PHONE, EXIF_SEGMENT, C2PA_SEGMENT)
    reports = [
        ingest_screenshot(raw, "image/png", store, ocr_text=POST, vlm_post=vlm)[1],
        read(store, HEADLINE), read(store), read(store, vlm=post(BODY * 9)),
    ]
    for report in reports:
        shown = [*report.limitations, report.c2pa_note]
        shown += [part for item in report.signals for part in (item.explanation, item.limitation)]
        assert not [text for text in shown if VERDICT_WORDS.search(text)]
        assert not {"verdict", "is_authentic", "score"} & set(type(report).model_fields)


def test_injected_extractors_run_only_when_no_text_is_given(store):
    calls = []

    def ocr(raw, mime):
        calls.append(("ocr", mime))
        return BODY

    def vlm(raw, mime):
        calls.append(("vlm", mime))
        return post(BODY)

    _, report = ingest_screenshot(SMALL, None, store, ocr_extractor=ocr, vlm_extractor=vlm)
    assert calls == [("ocr", "image/png"), ("vlm", "image/png")] and report.ocr_vlm_similarity == 1.0
    ingest_screenshot(SMALL, None, store, ocr_text=BODY, vlm_post=post(BODY), ocr_extractor=ocr, vlm_extractor=vlm)
    assert len(calls) == 2


def test_document_ids_never_collide_with_other_inputs(store):
    document, _ = ingest_screenshot(SMALL, None, store, ocr_text=BODY)
    image, text = sha256(SMALL).hexdigest(), sha256(BODY.encode()).hexdigest()
    assert document.document_id == "doc-" + sha256(f"screenshot\x00{image}{text}".encode()).hexdigest()[:16]
    pasted = ingest_text(BODY, store=store).document.document_id
    assert len({document.document_id, pasted, f"doc-{image[:16]}", f"doc-{text[:16]}", manual_text_document_id(SMALL)}) == 5
    assert ingest_screenshot(SMALL, None, store, ocr_text=BODY + " More.")[0].document_id != document.document_id
    assert store.get_blob(document.raw_sha256) == SMALL and document.raw_content_type == "image/png"
    with pytest.raises(StorageError, match="document_id"):
        store.save_document(document.model_copy(update={"document_id": pasted}))
    assert screenshot_document_id(image, None) != document.document_id


def test_repeating_an_ingest_adds_nothing(store, client):
    first = client.post("/ingest/screenshot", json=payload(ocr_text=BODY, title="First")).json()
    before = len(store.events())
    again = client.post("/ingest/screenshot", json=payload(ocr_text=BODY, title="Second")).json()
    assert (first["already_stored"], again["already_stored"]) == (False, True)
    assert again["provenance"] == first["provenance"] and again["document"] == first["document"]
    assert first["ignored_details"] == [] and again["ignored_details"] == ["title"]
    assert len(store.events()) == before


@pytest.mark.parametrize("failing_call", [1, 2])
def test_an_interrupted_ingest_is_completed_later(store, monkeypatch, failing_call):
    original, count = store.append_event, 0

    def interrupted(**details):
        nonlocal count
        count += 1
        if count == failing_call:
            raise RuntimeError("stopped")
        return original(**details)

    monkeypatch.setattr(store, "append_event", interrupted)
    with pytest.raises(RuntimeError):
        ingest_screenshot(SMALL, None, store, ocr_text=BODY)
    monkeypatch.setattr(store, "append_event", original)
    document, _ = ingest_screenshot(SMALL, None, store, ocr_text=BODY)
    assert operations(store, document.document_id) == ["screenshot_ingested", "document_stored"]
    assert len(store.list_records(extract.RECORD_KIND)) == 1 and store.verify_ledger().valid


def test_long_text_is_shortened_in_reports_but_stored_whole(store):
    text = " ".join([BODY] * 20)
    document, report = ingest_screenshot(SMALL, None, store, ocr_text=text)
    assert len(report.extracted_post.body_text) <= 500 and extract.SHORTENED_TEXT in report.limitations
    assert store.get_blob(document.text_sha256).decode() == text


def test_a_picture_never_counts_as_a_primary_or_official_source(store):
    document, _ = ingest_screenshot(
        SMALL, None, store, ocr_text=f"By Jane Doe\n{BODY}", unverified_source_url="https://www.supremecourt.gov/opinions/1.pdf"
    )
    assert classify_source_proximity(document, BODY)[0] is SourceProximity.UNKNOWN
    pasted = ingest_text(BODY, store=store, unverified_source_url="https://www.supremecourt.gov/opinions/1.pdf").document
    assert classify_source_proximity(pasted, BODY)[0] is SourceProximity.PRIMARY_DOCUMENT
    shared, _ = ingest_screenshot(SMALL, None, store, ocr_text=POST)
    assert classify_source_proximity(shared, POST)[0] is SourceProximity.SOCIAL_POST


def test_hostile_text_is_read_quickly():
    for text in ("a-" * 25_000, "a," * 25_000, "… " * 15_000, "@a." * 15_000, "the " * 12_000, "1/" * 25_000, ("no " * 9 + "\n") * 1700):
        started = time.perf_counter()
        found = read_post(text)
        extract._read(text, found)
        assert time.perf_counter() - started < 5


def test_a_long_run_of_digits_is_read_in_linear_time():
    started = time.process_time()
    assert content_text("1" * 199_999 + "x")
    assert time.process_time() - started < 1


@pytest.mark.parametrize(
    "text",
    ["1" * 199_999 + "x", "\u2026" + " " * 199_000 + "x", "by" + " " * 199_000 + "(@a", "a\n" + " \n" * 95_000 + "b"],
    ids=["digits", "ellipsis", "credit", "blank_lines"],
)
def test_long_runs_do_not_slow_the_whole_reading(text):
    started = time.perf_counter()
    extract._read(text, read_post(text))
    assert time.perf_counter() - started < 5


def test_screenshot_flows_through_every_stage(store, client):
    created = client.post("/ingest/screenshot", json=payload(
        png(), declared_mime="image/png", ocr_text=BODY, title=HEADLINE, unverified_source_url="https://news.example.com/a"
    ))
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["provenance_notice"] == NOTICE and body["document"]["input_method"] == "manual_text"
    assert body["provenance"]["screen_geometry_match"] and body["audit_verification"]["valid"]
    document_id = body["document"]["document_id"]
    assert operations(store, document_id) == ["screenshot_ingested", "document_stored"]

    quote = "The harbor authority closed the Salt Point ferry terminal on Friday."
    claim = {"paragraph": 1, "quote": quote, "claim": quote, "kind": "factual", "asserted_by": "the article", "checkable": True, "ambiguity_note": ""}
    main.app.dependency_overrides[main.get_llm] = lambda: FakeLLM(lambda call: {"claims": [claim]}, store=store)
    run = client.post(f"/documents/{document_id}/claims")
    assert run.status_code == 200 and run.json()["claims"][0]["quote"] == quote

    other = ingest_text(f"{quote} The dock log records the time as noon.", store=store).document.document_id
    assert client.post(f"/documents/{document_id}/coverage", json={"related_document_ids": [other]}).status_code == 200
    assert client.post(f"/documents/{document_id}/evidence", json={"deterministic_only": True}).status_code == 200
    assert client.post(f"/documents/{document_id}/framing", json={"deterministic_only": True}).status_code == 200
    briefing = client.get(f"/documents/{document_id}/briefing").json()
    assert briefing["provenance_receipt"]["notice"] == NOTICE and NOTICE in briefing["limitations"]
    assert not briefing["provenance_receipt"]["url_was_fetched"]

    found = client.get(f"/documents/{document_id}/provenance").json()
    assert found["latest"] == body["provenance"] and found["report_count"] == 1
    assert store.verify_ledger().valid


def test_provenance_route_for_other_documents(store, client):
    assert client.get("/documents/doc-0000000000000000/provenance").status_code == 404
    pasted = ingest_text(BODY, store=store).document.document_id
    found = client.get(f"/documents/{pasted}/provenance").json()
    assert found["latest"] is None and found["report_count"] == 0 and NOTICE in found["limitations"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"image_base64": "not base64!"}, "invalid_base64"),
        ({"image_base64": "A" * 14_000_000}, "image_too_large"),
        ({"ocr_text": "\ud800 text"}, "invalid_text"),
        ({"ocr_text": "a" * 200_001}, "text_too_long"),
    ],
    ids=["base64", "size", "unicode", "length"],
)
def test_unusable_requests(store, client, change, code):
    content = json.dumps({**payload(), **change})
    answer = client.post("/ingest/screenshot", content=content, headers={"content-type": "application/json"})
    assert answer.status_code == 422 and answer.json()["detail"]["code"] == code
    assert store.events()[-1].metadata["code"] == code


def test_malformed_requests_do_not_echo_what_was_sent(client):
    answer = client.post("/ingest/screenshot", json=payload(ocr_text="private words", extra_field="private words"))
    assert answer.status_code == 422 and "private words" not in answer.text
    answer = client.post("/challenges", json={"quoted_text": "private words"})
    assert answer.status_code == 422 and "private words" not in answer.text


@pytest.fixture()
def subject(store) -> str:
    return ingest_text(f"{BODY} The reckless decision will destroy every family on the island.", store=store).document.document_id


def packet(document_id: str | None = None, **changes) -> dict:
    return {
        "subject_document_id": document_id,
        "target_kind": "rule_version",
        "target_id": "lumen.rules.v0.4",
        "quoted_text": "Point at least 0.80",
        "failure_mode": "The threshold rewards repeated reporting.",
        "evidence_submitted": "Two outlets shared one unnamed source.",
        "rule_version_referenced": "lumen.rules.v0.4",
        "proposed_correction": "Require one primary document.",
        "severity": "high",
        "reproducible": True,
        **changes,
    }


def decision(status: str = "accepted", reason: str = "The rule is too generous.") -> dict:
    return {"status": status, "reason": reason, "resolver_label": "maintainer"}


def test_challenge_life_cycle_only_ever_adds(store, client, subject):
    created = client.post("/challenges", json=packet(subject, submitted_by_label="publisher_right_of_reply"))
    assert created.status_code == 200, created.text
    record = created.json()
    challenge_id = record["challenge_id"]
    assert record["status"] == "open" and record["submitted_by_label"] == "publisher_right_of_reply"
    before = store.record_sha256("challenge", challenge_id)

    statuses = ["deferred", "needs_human_decision", "accepted", "rejected_with_reason", "accepted"]
    for status in statuses:
        answer = client.post(f"/challenges/{challenge_id}/resolve", json=decision(status))
        assert answer.status_code == 200 and answer.json()["status"] == status
        listed = client.get("/challenges", params={"document_id": subject}).json()
        assert listed["challenges"][0]["effective_status"] == status

    (view,) = listed["challenges"]
    assert view["challenge"] == record and [item["status"] for item in view["resolutions"]] == statuses
    assert len({item["resolution_id"] for item in view["resolutions"]}) == len(statuses)
    assert store.record_sha256("challenge", challenge_id) == before
    assert store.get_record("challenge", challenge_id)["status"] == "open"
    assert operations(store, subject)[-6:] == ["challenge_submitted", *["challenge_resolved"] * 5]
    assert store.verify_ledger().valid


def test_challenges_are_listed_by_document_and_target(store, client, subject):
    client.post("/challenges", json=packet(subject))
    client.post("/challenges", json=packet(target_id="lumen.framing.v0.3"))
    listed = lambda **query: client.get("/challenges", params=query).json()
    assert listed()["total"] == 2 and listed()["limitations"]
    assert [item["challenge"]["target_id"] for item in listed(document_id=subject)["challenges"]] == ["lumen.rules.v0.4"]
    assert [item["challenge"]["subject_document_id"] for item in listed(target_id="lumen.framing.v0.3")["challenges"]] == [None]
    assert listed(document_id=subject, target_id="lumen.framing.v0.3")["total"] == 0
    assert listed(document_id="doc-0000000000000000")["challenges"] == []


def test_repeated_entries_are_not_duplicated(store, client, subject):
    first = client.post("/challenges", json=packet(subject)).json()
    assert client.post("/challenges", json=packet(subject)).json() == first
    url = f"/challenges/{first['challenge_id']}/resolve"
    resolved = client.post(url, json=decision()).json()
    before = len(store.events())
    assert client.post(url, json=decision()).json() == resolved
    assert client.post("/challenges", json=packet(subject)).json() == first
    assert len(store.events()) == before


def test_an_interrupted_challenge_leaves_nothing_behind(store, monkeypatch, subject):
    submission, before = ChallengeSubmission(**packet(subject)), len(store.events())
    with monkeypatch.context() as patch:
        patch.setattr(store, "_insert_event", lambda *given, **details: (_ for _ in ()).throw(RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            submit_challenge(submission, store)
    assert list_challenges(store) == [] and len(store.events()) == before
    record = submit_challenge(submission, store)
    with monkeypatch.context() as patch:
        patch.setattr(store, "_insert_event", lambda *given, **details: (_ for _ in ()).throw(RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            resolve_challenge(record.challenge_id, ResolutionRequest(**decision()), store)
    assert store.list_records("challenge_resolution") == [] and store.verify_ledger().valid


def test_interrupted_challenge_events_are_added_later(store, subject):
    content = packet(subject, submitted_by_label="auditor", audit_ref=None)
    body = {**content, "challenge_id": "chal-0123456789abcdef", "status": "open", "created_at": "2026-01-05T00:00:00Z"}
    store.put_record("challenge", body["challenge_id"], body, subject_id=subject)
    (view,) = list_challenges(store)
    resolve_challenge(view.challenge.challenge_id, ResolutionRequest(**decision()), store)
    assert operations(store, subject)[-2:] == ["challenge_submitted", "challenge_resolved"]
    assert store.verify_ledger().valid


def test_a_late_retry_with_a_key_does_not_undo_a_newer_decision(store, client, subject):
    challenge_id = client.post("/challenges", json=packet(subject)).json()["challenge_id"]
    url = f"/challenges/{challenge_id}/resolve"
    first = client.post(url, json={**decision("accepted"), "idempotency_key": "retry-1"})
    assert first.status_code == 200 and "idempotency_key" not in first.json()
    second = client.post(url, json=decision("rejected_with_reason")).json()
    before = len(store.events())
    again = client.post(url, json={**decision("accepted"), "idempotency_key": "retry-1"})
    assert again.status_code == 200 and again.json() == first.json()
    (view,) = client.get("/challenges").json()["challenges"]
    assert view["effective_status"] == "rejected_with_reason"
    assert view["resolutions"] == [first.json(), second] and len(store.events()) == before
    changed = client.post(url, json={**decision("accepted"), "idempotency_key": "retry-2"}).json()
    assert changed["resolution_id"] != first.json()["resolution_id"]
    assert client.get("/challenges").json()["challenges"][0]["effective_status"] == "accepted"
    assert store.verify_ledger().valid


def test_a_key_cannot_be_reused_for_another_decision(store, client):
    first, other = (client.post("/challenges", json=packet(severity=level)).json()["challenge_id"] for level in ("low", "high"))
    body = {**decision("accepted"), "idempotency_key": "one"}
    assert client.post(f"/challenges/{first}/resolve", json=body).status_code == 200
    refused = client.post(f"/challenges/{first}/resolve", json={**body, "status": "deferred"})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "idempotency_key_reused"
    assert client.post(f"/challenges/{other}/resolve", json={**body, "status": "deferred"}).status_code == 200
    assert len(store.list_records("challenge_resolution")) == 2


@pytest.mark.parametrize("key", [None, "same"], ids=["no_key", "key"])
def test_separate_connections_never_duplicate_an_entry(tmp_path, key):
    submission = ChallengeSubmission(**packet())
    request = ResolutionRequest(**decision(), idempotency_key=key)

    def work(number: int) -> tuple[str, str]:
        with Store(tmp_path / "shared") as opened:
            record = submit_challenge(submission, opened)
            return record.challenge_id, resolve_challenge(record.challenge_id, request, opened).resolution_id

    with Store(tmp_path / "shared") as opened:
        with ThreadPoolExecutor(8) as pool:
            assert len(set(pool.map(work, range(24)))) == 1
        found = [event.operation for event in opened.events() if event.operation.startswith("challenge")]
        assert found == ["challenge_submitted", "challenge_resolved"]
        assert len(opened.list_records("challenge_resolution")) == 1 and opened.verify_ledger().valid


def test_the_api_contract_lists_every_current_rule_version():
    contract = (Path(__file__).resolve().parents[3] / "docs" / "architecture" / "API_CONTRACT.md").read_text(encoding="utf-8")
    line = next(item for item in contract.splitlines() if "A rule version must be one Lumen uses now" in item)
    assert set(re.findall(r"lumen\.[a-z]+\.v[\d.]*\d", line)) == KNOWN_RULE_VERSIONS


def test_rule_versions_must_exist(store, client):
    current = [
        "lumen.rules.v0.2", "lumen.rules.v0.4", "lumen.evidence.v0.5", "lumen.independence.v0.3", "lumen.matrix.v0.2",
        "lumen.framing.v0.3",
    ]
    for version in current:
        assert client.post("/challenges", json=packet(target_id=version)).status_code == 200, version
    for version in ("lumen.nonexistent.v9999", "lumen.framing.v0.1", "lumen.framing.v0.2", "lumen.evidence.v0.2", "lumen.matrix.v0.1", "lumen.rules.v0.43", "LUMEN.RULES.V0.3"):
        refused = client.post("/challenges", json=packet(target_id=version, rule_version_referenced=version))
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "target_not_found"
    store.put_record("framing_run", "old-run", {"rule_version": "lumen.framing.v0.1"})
    assert client.post("/challenges", json=packet(target_id="lumen.framing.v0.1")).status_code == 200


def test_stored_challenges_cannot_be_changed(store, subject):
    record = submit_challenge(ChallengeSubmission(**packet(subject)), store)
    changed = {**record.model_dump(mode="json"), "status": "accepted"}
    with pytest.raises(StorageError, match="different content"):
        store.put_record("challenge", record.challenge_id, changed, subject_id=subject)


def test_every_target_kind_is_checked_against_the_store(store, client, subject):
    quote = "The harbor authority closed the Salt Point ferry terminal on Friday."
    claim = {"paragraph": 1, "quote": quote, "claim": quote, "kind": "factual", "asserted_by": "the article", "checkable": True, "ambiguity_note": ""}
    main.app.dependency_overrides[main.get_llm] = lambda: FakeLLM(lambda call: {"claims": [claim]}, store=store)
    other = ingest_text(f"{quote} The dock log records the time as noon.", store=store).document.document_id
    claims = client.post(f"/documents/{subject}/claims").json()
    coverage = client.post(f"/documents/{subject}/coverage", json={"related_document_ids": [other]}).json()
    evidence = client.post(f"/documents/{subject}/evidence", json={"deterministic_only": True}).json()
    framing = analyze_framing(subject, store, deterministic_only=True)
    briefing = client.get(f"/documents/{subject}/briefing").json()
    targets = {
        "claim": claims["claims"][0]["claim_id"],
        "evidence_edge": evidence["claim_summaries"][0]["supporting_edges"][0]["edge_id"],
        "coverage_report": coverage["report_id"],
        "framing_detection": framing.devices[0].detection_id,
        "briefing": briefing["briefing_id"],
    }
    for kind, target in targets.items():
        assert client.post("/challenges", json=packet(subject, target_kind=kind, target_id=target)).status_code == 200, kind
        refused = client.post("/challenges", json=packet(subject, target_kind=kind, target_id="missing"))
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "target_not_found"
        refused = client.post("/challenges", json=packet(None, target_kind=kind, target_id=target))
        assert refused.json()["detail"]["code"] == "subject_document_required"
    assert len(client.get("/challenges").json()["challenges"]) == 5
    after = client.get(f"/documents/{subject}/briefing").json()
    assert after["scored_claims"] == briefing["scored_claims"] and store.verify_ledger().valid


@pytest.mark.parametrize(
    "change",
    [
        {"quoted_text": "a" * 301},
        {"quoted_text": " \u200b "},
        {"evidence_submitted": "a" * 1001},
        {"failure_mode": ""},
        {"severity": "urgent"},
        {"target_kind": "person"},
        {"submitted_by_label": "verified_publisher"},
        {"status": "accepted"},
        {"target_id": "not a rule"},
        {"subject_document_id": "doc-0000000000000000"},
    ],
)
def test_malformed_challenges_are_refused(store, client, change):
    assert client.post("/challenges", json=packet(**change)).status_code == 422
    assert store.list_records("challenge") == []


def test_unknown_challenges_and_invalid_decisions(store, client):
    answer = client.post("/challenges/chal-0000000000000000/resolve", json=decision())
    assert answer.status_code == 404 and answer.json()["detail"]["code"] == "challenge_not_found"
    with pytest.raises(ChallengeError):
        resolve_challenge("chal-0000000000000000", ResolutionRequest(**decision()), store)
    challenge_id = client.post("/challenges", json=packet()).json()["challenge_id"]
    for body in (decision("open"), decision(reason=" "), {**decision(), "note": "x"}):
        assert client.post(f"/challenges/{challenge_id}/resolve", json=body).status_code == 422
    assert store.list_records("challenge_resolution") == []


def test_new_code_carries_no_comments_or_docstrings():
    new = [*(APP / "screenshots").glob("*.py"), *(APP / "challenges").glob("*.py"), Path(__file__)]
    for path in new:
        source = path.read_text(encoding="utf-8")
        assert not [item for item in tokenize.generate_tokens(io.StringIO(source).readline) if item.type == tokenize.COMMENT]
    for path in new:
        source = path.read_text(encoding="utf-8")
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))]
        assert not any(ast.get_docstring(node) for node in nodes)
