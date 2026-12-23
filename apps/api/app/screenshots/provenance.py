from __future__ import annotations

import io
import struct
import zlib
from dataclasses import dataclass, field

from .types import MAX_DETAIL_CHARS, ContainerFormat, ImageInspection, clean_line

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_DECODED_PIXELS = 40_000_000
MAX_TEXT_CHUNK_BYTES = 64 * 1024
DHASH_PREFIX = "dhash:"
BYTE_BAND_PREFIX = "byteband:"

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
EXIF_HEADER = b"Exif\x00\x00"
XMP_HEADER = b"http://ns.adobe.com/xap/"
MIME_BY_FORMAT: dict[ContainerFormat, str] = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}

_MIME_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-png": "image/png"}
_PNG_CRITICAL = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND"})
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_STANDALONE_MARKERS = frozenset({0x01, *range(0xD0, 0xD8)})
_C2PA_MARKERS = (b"jumb", b"c2pa")
_TAG_MAKE, _TAG_MODEL, _TAG_SOFTWARE = 0x010F, 0x0110, 0x0131
_MAX_IFD_ENTRIES = 512
_SCREEN_SIZES = frozenset(
    {
        (640, 1136), (750, 1334), (828, 1792), (1080, 2340), (1125, 2436), (1170, 2532), (1179, 2556), (1206, 2622),
        (1242, 2208), (1242, 2688), (1260, 2736), (1284, 2778), (1290, 2796), (1320, 2868),
        (720, 1280), (720, 1600), (1008, 2244), (1080, 1920), (1080, 2160), (1080, 2280), (1080, 2400), (1080, 2408),
        (1080, 2520), (1280, 2856), (1344, 2992), (1440, 2560), (1440, 2960), (1440, 3120), (1440, 3200),
        (1488, 2266), (1536, 2048), (1620, 2160), (1640, 2360), (1668, 2388), (2048, 2732),
        (768, 1366), (800, 1280), (864, 1536), (900, 1440), (900, 1600), (1050, 1680), (1200, 1920), (1440, 3440),
        (1600, 2560), (1664, 2560), (1800, 2880), (1864, 2880), (1964, 3024), (2160, 3840), (2234, 3456),
    }
)
_PHONE_RATIOS = (19 / 9, 19.5 / 9, 20 / 9)
_RATIO_TOLERANCE = 0.012
_MIN_PHONE_WIDTH = 320


class ScreenshotError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Found:
    width: int = 0
    height: int = 0
    exif: list[bytes] = field(default_factory=list)
    software: list[str] = field(default_factory=list)
    xmp: bool = False
    c2pa: bool = False


def _corrupt(detail: str) -> ScreenshotError:
    return ScreenshotError("corrupt_image", f"The image file is damaged or incomplete: {detail}.")


def _has_c2pa(data: bytes) -> bool:
    return any(marker in data for marker in _C2PA_MARKERS)


def _inflate(data: bytes) -> bytes:
    try:
        return zlib.decompressobj().decompress(data, MAX_TEXT_CHUNK_BYTES)
    except zlib.error:
        return b""


def _png_text(kind: bytes, data: bytes) -> tuple[bytes, str]:
    keyword, _, rest = data.partition(b"\x00")
    if kind == b"tEXt":
        return keyword, rest[:MAX_TEXT_CHUNK_BYTES].decode("latin-1")
    if kind == b"zTXt":
        return keyword, _inflate(rest[1:]).decode("latin-1")
    compressed = rest[:1] == b"\x01"
    value = rest[2:].partition(b"\x00")[2].partition(b"\x00")[2]
    shown = _inflate(value) if compressed else value[:MAX_TEXT_CHUNK_BYTES]
    return keyword, shown.decode("utf-8", errors="replace")


def _note_png_chunk(found: _Found, kind: bytes, data: bytes) -> None:
    if kind == b"eXIf":
        found.exif.append(data)
    elif kind == b"caBX":
        found.c2pa = True
    elif kind in (b"tEXt", b"zTXt", b"iTXt"):
        keyword, value = _png_text(kind, data)
        if keyword.lower() == b"software":
            found.software.append(value)
        elif keyword == b"XML:com.adobe.xmp":
            found.xmp = True


def _parse_png(raw: bytes) -> _Found:
    found = _Found()
    position, first, has_pixels = len(PNG_MAGIC), True, False
    while position + 12 <= len(raw):
        (length,) = struct.unpack_from(">I", raw, position)
        kind = raw[position + 4 : position + 8]
        end = position + 8 + length
        if end + 4 > len(raw):
            raise _corrupt("a PNG chunk is cut off")
        data = raw[position + 8 : end]
        if kind in _PNG_CRITICAL and zlib.crc32(kind + data) != struct.unpack_from(">I", raw, end)[0]:
            raise _corrupt("a PNG checksum does not match")
        if first:
            if kind != b"IHDR" or length != 13:
                raise _corrupt("the PNG header is missing")
            found.width, found.height = struct.unpack_from(">II", data)
            first = False
        has_pixels = has_pixels or kind == b"IDAT"
        if kind == b"IEND":
            if not has_pixels:
                raise _corrupt("the PNG holds no image data")
            return found
        _note_png_chunk(found, kind, data)
        position = end + 4
    raise _corrupt("the PNG has no end marker")


def _note_jpeg_segment(found: _Found, marker: int, data: bytes) -> None:
    if marker == 0xE1 and data.startswith(EXIF_HEADER):
        found.exif.append(data[len(EXIF_HEADER) :])
    elif marker == 0xE1 and data.startswith(XMP_HEADER):
        found.xmp = True
    elif marker == 0xEB and _has_c2pa(data):
        found.c2pa = True
    elif marker in _SOF_MARKERS and not found.width:
        if len(data) < 6:
            raise _corrupt("the JPEG frame header is too short")
        found.height, found.width = struct.unpack_from(">HH", data, 1)


def _parse_jpeg(raw: bytes) -> _Found:
    found = _Found()
    position = 2
    while position + 4 <= len(raw):
        if raw[position] != 0xFF:
            raise _corrupt("a JPEG marker is missing")
        marker = raw[position + 1]
        if marker == 0xFF:
            position += 1
            continue
        if marker in _STANDALONE_MARKERS:
            position += 2
            continue
        if marker == 0xD9:
            break
        (length,) = struct.unpack_from(">H", raw, position + 2)
        end = position + 2 + length
        if length < 2 or end > len(raw):
            raise _corrupt("a JPEG segment is cut off")
        if marker == 0xDA:
            if not found.width:
                raise _corrupt("the JPEG frame header is missing")
            if raw.find(b"\xff\xd9", end) < 0:
                raise _corrupt("the JPEG has no end marker")
            return found
        _note_jpeg_segment(found, marker, raw[position + 4 : end])
        position = end
    raise _corrupt("the JPEG holds no image data")


def _webp_frame_size(kind: bytes, data: bytes) -> tuple[int, int]:
    if kind == b"VP8 ":
        if len(data) < 10 or data[3:6] != b"\x9d\x01\x2a":
            raise _corrupt("the WebP frame header is not valid")
        width, height = struct.unpack_from("<HH", data, 6)
        return width & 0x3FFF, height & 0x3FFF
    if len(data) < 5 or data[0] != 0x2F:
        raise _corrupt("the WebP frame header is not valid")
    (bits,) = struct.unpack_from("<I", data, 1)
    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1


def _parse_webp(raw: bytes) -> _Found:
    found = _Found()
    limit = 8 + struct.unpack_from("<I", raw, 4)[0]
    if limit > len(raw):
        raise _corrupt("the WebP file is cut off")
    position, has_pixels = 12, False
    while position + 8 <= limit:
        kind = raw[position : position + 4]
        (length,) = struct.unpack_from("<I", raw, position + 4)
        end = position + 8 + length
        if end > limit:
            raise _corrupt("a WebP chunk is cut off")
        data = raw[position + 8 : end]
        if kind == b"VP8X":
            if len(data) < 10:
                raise _corrupt("the WebP header is too short")
            found.width = int.from_bytes(data[4:7], "little") + 1
            found.height = int.from_bytes(data[7:10], "little") + 1
        elif kind in (b"VP8 ", b"VP8L"):
            size = _webp_frame_size(kind, data)
            has_pixels = True
            if not found.width:
                found.width, found.height = size
        elif kind == b"ANMF":
            has_pixels = True
        elif kind == b"EXIF":
            found.exif.append(data.removeprefix(EXIF_HEADER))
        elif kind == b"XMP ":
            found.xmp = True
        elif kind == b"C2PA":
            found.c2pa = True
        position = end + (length & 1)
    if not has_pixels:
        raise _corrupt("the WebP holds no image data")
    return found


def _exif_text(tiff: bytes) -> dict[int, str]:
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None or len(tiff) < 8:
        return {}
    (offset,) = struct.unpack_from(order + "I", tiff, 4)
    if offset + 2 > len(tiff):
        return {}
    (count,) = struct.unpack_from(order + "H", tiff, offset)
    values: dict[int, str] = {}
    for index in range(min(count, _MAX_IFD_ENTRIES)):
        entry = offset + 2 + index * 12
        if entry + 12 > len(tiff):
            break
        tag, kind, size = struct.unpack_from(order + "HHI", tiff, entry)
        if tag not in (_TAG_MAKE, _TAG_MODEL, _TAG_SOFTWARE) or kind != 2:
            continue
        start = entry + 8 if size <= 4 else struct.unpack_from(order + "I", tiff, entry + 8)[0]
        text = tiff[start : start + min(size, 1024)].partition(b"\x00")[0].decode("utf-8", errors="replace")
        if text.strip():
            values[tag] = text
    return values


def detect_container(raw: bytes) -> ContainerFormat | None:
    if raw.startswith(PNG_MAGIC):
        return "png"
    if raw.startswith(JPEG_MAGIC):
        return "jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def matches_screen_geometry(width: int, height: int, has_camera_exif: bool) -> bool:
    if has_camera_exif:
        return False
    short, long = sorted((width, height))
    if (short, long) in _SCREEN_SIZES:
        return True
    return short >= _MIN_PHONE_WIDTH and any(abs(long / short - ratio) <= _RATIO_TOLERANCE for ratio in _PHONE_RATIOS)


def _pillow_dhash(raw: bytes) -> str | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > MAX_DECODED_PIXELS:
                return None
            pixels = image.convert("L").resize((9, 8)).tobytes()
    except Exception:
        return None
    bits = 0
    for row in range(8):
        for column in range(8):
            bits = (bits << 1) | (pixels[row * 9 + column] > pixels[row * 9 + column + 1])
    return f"{bits:016x}"


def _byte_band_hash(raw: bytes) -> str:
    edges = [len(raw) * index // 65 for index in range(66)]
    bands = [sum(raw[start:end]) / max(1, end - start) for start, end in zip(edges, edges[1:])]
    bits = 0
    for left, right in zip(bands, bands[1:]):
        bits = (bits << 1) | (left > right)
    return f"{bits:016x}"


def dhash_hex(raw: bytes) -> str:
    pixels = _pillow_dhash(raw)
    return DHASH_PREFIX + pixels if pixels is not None else BYTE_BAND_PREFIX + _byte_band_hash(raw)


def _normalize_mime(declared: str | None) -> str | None:
    cleaned = clean_line(declared, 100)
    if cleaned is None:
        return None
    return cleaned.partition(";")[0].strip().lower() or None


def inspect_image_bytes(raw_bytes: bytes, declared_mime: str | None = None) -> ImageInspection:
    if not raw_bytes:
        raise ScreenshotError("empty_image", "The image is empty.")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ScreenshotError("image_too_large", f"The image is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
    container = detect_container(raw_bytes)
    if container is None:
        raise ScreenshotError("unsupported_image", "The file is not a PNG, JPEG or WebP image.")
    parse = {"png": _parse_png, "jpeg": _parse_jpeg, "webp": _parse_webp}[container]
    try:
        found = parse(raw_bytes)
    except struct.error:
        raise _corrupt("a header is cut off") from None
    if found.width < 1 or found.height < 1:
        raise _corrupt("the image size is zero")
    tags: dict[int, str] = {}
    for block in found.exif:
        tags = {**_exif_text(block), **tags}
    camera = _TAG_MAKE in tags or _TAG_MODEL in tags
    software = next(
        (shown for text in [tags.get(_TAG_SOFTWARE), *found.software] if (shown := clean_line(text, MAX_DETAIL_CHARS))), None
    )
    declared = _normalize_mime(declared_mime)
    return ImageInspection(
        container_format=container,
        declared_mime=declared,
        mime_mismatch=declared is not None and _MIME_ALIASES.get(declared, declared) != MIME_BY_FORMAT[container],
        byte_size=len(raw_bytes),
        width=found.width,
        height=found.height,
        has_exif=bool(found.exif),
        exif_software=software,
        has_camera_exif=camera,
        has_xmp=found.xmp,
        c2pa_present=found.c2pa,
        screen_geometry_match=matches_screen_geometry(found.width, found.height, camera),
        perceptual_hash=dhash_hex(raw_bytes),
    )
