from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from functools import lru_cache
from threading import BoundedSemaphore, Event, Timer
from typing import IO

from .layout import parse_words, read_layout
from .provenance import MAX_IMAGE_BYTES, ScreenshotError, inspect_image_bytes
from .types import MAX_BODY_CHARS, MAX_DETAIL_CHARS, DroppedText, ReadingStatus, clean_line

ENGINE = "tesseract"
LANGUAGE = "eng"
MODE_ENV_VAR = "LUMEN_OCR"
BINARY_ENV_VAR = "LUMEN_TESSERACT_PATH"
READ_TIMEOUT_SECONDS = 20.0
VERSION_TIMEOUT_SECONDS = 5.0
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_PARALLEL_READS = 2
UNKNOWN_VERSION = "unknown"

_OFF = frozenset({"0", "off", "false", "no", "none", "disabled"})
_USUAL_PLACES = ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/usr/bin/tesseract")
_KEPT_ENVIRONMENT = ("PATH", "TESSDATA_PREFIX", "TMPDIR")
_ARGUMENTS = ("stdin", "stdout", "-l", LANGUAGE, "--psm", "3", "-c", "tessedit_create_tsv=1")
_VERSION = re.compile(r"^tesseract\s+v?(\S{1,40})", re.IGNORECASE | re.MULTILINE)
_slots = BoundedSemaphore(MAX_PARALLEL_READS)

MESSAGES: dict[ReadingStatus, str] = {
    "no_text": "Lumen looked for words in this image and found none it could read.",
    "not_installed": (
        "Lumen could not read the words in this image, because the text reader Tesseract is not installed where Lumen runs."
    ),
    "turned_off": "Reading words from images is turned off where Lumen runs.",
    "timed_out": "Reading the words in this image took too long, so Lumen stopped.",
    "failed": "The text reader could not process this image.",
}


@dataclass(frozen=True)
class OcrResult:
    status: ReadingStatus
    text: str | None = None
    context: str | None = None
    engine: str | None = None
    engine_version: str | None = None
    language: str | None = None
    headline: str | None = None
    outlet: str | None = None
    dropped: list[DroppedText] = field(default_factory=list)
    uncertain_words: list[str] = field(default_factory=list)
    possible_gaps: list[str] = field(default_factory=list)


class _ReadFailed(Exception):
    def __init__(self, status: ReadingStatus) -> None:
        super().__init__(status)
        self.status = status


def is_turned_off() -> bool:
    return os.environ.get(MODE_ENV_VAR, "").strip().casefold() in _OFF


def find_binary() -> str | None:
    chosen = os.environ.get(BINARY_ENV_VAR, "").strip()
    candidates = (chosen,) if chosen else (shutil.which(ENGINE), *_USUAL_PLACES)
    for path in candidates:
        if path and os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _environment() -> dict[str, str]:
    kept = {name: os.environ[name] for name in _KEPT_ENVIRONMENT if name in os.environ}
    return {**kept, "LC_ALL": "C", "OMP_THREAD_LIMIT": "1"}


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


def _image_file(raw: bytes) -> IO[bytes]:
    try:
        source = tempfile.TemporaryFile(prefix="lumen-ocr-")
    except OSError:
        raise _ReadFailed("failed") from None
    try:
        source.write(raw)
        source.seek(0)
    except OSError:
        with suppress(OSError):
            source.close()
        raise _ReadFailed("failed") from None
    return source


def _run(command: list[str], raw: bytes, timeout: float, limit: int) -> bytes:
    expired = Event()
    with _image_file(raw) as source:
        try:
            process = subprocess.Popen(
                command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_environment(), start_new_session=True
            )
        except OSError:
            raise _ReadFailed("failed") from None

        def expire() -> None:
            expired.set()
            _stop(process)

        timer = Timer(max(0.0, timeout), expire)
        timer.daemon = True
        timer.start()
        try:
            with process.stdout as output:
                body = output.read(limit + 1)
            if len(body) > limit:
                _stop(process)
            code = process.wait()
        finally:
            timer.cancel()
            if process.poll() is None:
                _stop(process)
                process.wait()
    if expired.is_set():
        raise _ReadFailed("timed_out")
    if code != 0 or len(body) > limit:
        raise _ReadFailed("failed")
    return body


@lru_cache(maxsize=8)
def _version_of(path: str, modified: int) -> str:
    try:
        completed = subprocess.run(
            [path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            env=_environment(), timeout=VERSION_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN_VERSION
    match = _VERSION.search(completed.stdout[:2000].decode("utf-8", errors="replace"))
    return (clean_line(match[1], MAX_DETAIL_CHARS) if match else None) or UNKNOWN_VERSION


def engine_version(path: str) -> str:
    try:
        return _version_of(path, os.stat(path).st_mtime_ns)
    except OSError:
        return UNKNOWN_VERSION


def tesseract_extractor(path: str, timeout: float = READ_TIMEOUT_SECONDS) -> Callable[[bytes, str], OcrResult]:
    def extract(raw: bytes, mime: str) -> OcrResult:
        details = {"engine": ENGINE, "engine_version": engine_version(path), "language": LANGUAGE}
        if len(raw) > MAX_IMAGE_BYTES:
            return OcrResult("failed", **details)
        deadline = time.monotonic() + timeout
        if not _slots.acquire(timeout=timeout):
            return OcrResult("timed_out", **details)
        try:
            image = inspect_image_bytes(raw, mime)
            table = _run([path, *_ARGUMENTS], raw, deadline - time.monotonic(), MAX_OUTPUT_BYTES)
            layout = read_layout(parse_words(table.decode("utf-8", errors="replace")), image.width, image.height)
        except ScreenshotError:
            return OcrResult("failed", **details)
        except _ReadFailed as exc:
            return OcrResult(exc.status, **details)
        finally:
            _slots.release()
        if layout is None:
            return OcrResult("no_text", **details)
        if len(layout.text) > MAX_BODY_CHARS:
            return OcrResult("failed", **details)
        return OcrResult(
            "read",
            text=layout.text,
            context=layout.context,
            headline=layout.headline,
            outlet=layout.outlet,
            dropped=layout.dropped,
            uncertain_words=layout.uncertain_words,
            possible_gaps=layout.possible_gaps,
            **details,
        )

    return extract


def default_ocr_extractor() -> Callable[[bytes, str], OcrResult]:
    if is_turned_off():
        return lambda raw, mime: OcrResult("turned_off")
    path = find_binary()
    if path is None:
        return lambda raw, mime: OcrResult("not_installed")
    return tesseract_extractor(path)
