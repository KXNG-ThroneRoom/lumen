from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher

from .types import (
    HANDLE_PATTERN,
    MAX_CUES,
    MAX_DETAIL_CHARS,
    MAX_LINK_CHARS,
    ExtractedPostMetadata,
    MissingContext,
    ProvenanceClass,
    clean_line,
    normalize_handle,
)

MAX_CHROME_WORDS = 4
MIN_HEADLINE_WORDS = 2
MAX_HEADLINE_WORDS = 30
MIN_CHART_NUMBERS = 5
MIN_CHART_NUMBER_SHARE = 0.3
MIN_SENTENCE_WORDS = 4
MAX_ORDERED_TOKENS = 1200

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_CLOCK = r"\d{1,2}:\d{2}\s?[ap]\.?m\.?"
_DATE = rf"(?:{_MONTH}\s+\d{{1,2}}(?:,?\s+\d{{4}})?|\d{{1,2}}\s+{_MONTH}(?:\s+\d{{4}})?|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}})"
_TIMESTAMP = re.compile(
    rf"(?<!\w)(?:{_CLOCK}(?:\s*[·•,|-]?\s*{_DATE})?|{_DATE}(?:\s*(?:[·•,|-]|at)?\s*{_CLOCK})?"
    r"|\d{1,2}\s?(?:s|m|h|d|w|min|mins|hr|hrs|minutes?|hours?|days?|weeks?)\s+ago"
    r"|(?<=[·•]\s)\d{1,2}[smhdw]|(?<=[·•])\d{1,2}[smhdw]|^\d{1,2}[smhdw]$|^yesterday$)(?!\w)",
    re.IGNORECASE,
)
_HANDLE = re.compile(rf"(?<![\w@./])@({HANDLE_PATTERN})")
_NOT_AUTHOR = re.compile(r"(?:replying to|\bvia|\brt|\bby|\bcc|\bwith|\bthanks)\s*:?\s*$", re.IGNORECASE)
_LINK = re.compile(
    r"https?://[^\s<>\"']+|(?<![\w@.])(?:[a-z0-9\-]{1,63}\.){1,5}(?:com|org|net|gov|edu|int|news|info|app|social|co|io|uk|de|fr|eu|ca|au|ly)"
    r"(?:/[^\s<>\"']*)?(?![\w@])",
    re.IGNORECASE,
)
_ENGAGEMENT = re.compile(
    r"^[\W\d.,kmb]*(?:(?:re(?:post|tweet|truth)|quote(?: tweet)?|like|repl(?:y|ie)|comment|share|view|bookmark|upvote)s?"
    r"[\W\d.,kmb]*)+$",
    re.IGNORECASE,
)
_NUMBERS_ONLY = re.compile(r"^[\W\d]*\d[\W\dkmb]*$", re.IGNORECASE)
_CUES = re.compile(
    r"(?:\.\.\.|…)\s*(?:see|show|read)?\s*more\b|(?<=\s)(?:See|Show|Read) more(?=\s*$)"
    r"|^\s*(?:see more|show more|read more|continue reading|show this thread)(?=\W*$)",
    re.IGNORECASE | re.MULTILINE,
)
_CASED_MORE = re.compile(r"(?:See|Show|Read) more")
_ELLIPSIS_END = re.compile(r"(?:\.\.\.|…)[\"'”’)\]]*\s*$")
_THREAD = re.compile(r"show this thread|\U0001f9f5|^\s*replying to\b|(?<!\w)a thread\b", re.IGNORECASE | re.MULTILINE)
_THREAD_COUNT = re.compile(r"(?:^|\s)\(?(\d{1,2})/(\d{1,2})\)?\s*$")
_PLATFORMS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE | re.MULTILINE))
    for name, pattern in (
        ("truth_social", r"\bretruths?\b|truthsocial\.com|^\s*truth social\s*$"),
        ("x", r"\btwitter for (?:iphone|ipad|android)\b|\btwitter web app\b|\bretweets?\b|\bquote tweets?\b"
              r"|(?<![\w.])(?:x|twitter)\.com/\w+|^\s*(?:x|twitter)\s*$"),
        ("bluesky", r"bsky\.(?:app|social)|^\s*bluesky\s*$"),
        ("threads", r"threads\.(?:net|com)/|^\s*threads\s*$"),
        ("instagram", r"instagram\.com/|^\s*instagram\s*$"),
        ("facebook", r"(?:facebook|fb)\.com/|^\s*facebook\s*$"),
        ("tiktok", r"tiktok\.com/|^\s*tiktok\s*$"),
        ("reddit", r"reddit\.com/|(?<![\w/])[ru]/\w{3,}|^\s*reddit\s*$"),
        ("linkedin", r"linkedin\.com/|^\s*linkedin\s*$"),
        ("telegram", r"(?<![\w.])t\.me/|^\s*telegram\s*$"),
        ("youtube", r"youtube\.com/|youtu\.be/|^\s*youtube\s*$"),
        ("mastodon", r"mastodon\.\w+/|^\s*mastodon\s*$"),
    )
)
_PLATFORM_NAMES = {name.replace("_", " "): name for name, _ in _PLATFORMS} | {"twitter": "x", "x twitter": "x"}
_SENTENCE_END = re.compile(r"[.!][\"'”’)\]]{0,3}(?=\s|$)")
_ABBREVIATION = re.compile(r"(?:^|[\s(])(?:[A-Za-z]|(?:[A-Za-z]\.)+[A-Za-z]|mr|mrs|ms|dr|st|gov|sen|rep|gen|vs|no|jr|sr|inc|co|corp)$", re.IGNORECASE)
_WORD = re.compile(r"\w+(?:['’]\w+)*")
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
_NEGATION = re.compile(
    r"\b(?:not|no|never|none|nobody|nothing|neither|nor|without|cannot|cant|wont|dont|didnt|isnt|wasnt|\w+n['’]t)\b",
    re.IGNORECASE,
)


def _without(pattern: re.Pattern[str], line: str) -> str:
    return pattern.sub(" ", line)


def _label_words(line: str) -> int:
    return sum(not word[0].isdigit() for word in _WORD.findall(line))


def _has_body_sentence(text: str) -> bool:
    flat = " ".join(text.split())
    start = 0
    for match in _SENTENCE_END.finditer(flat):
        if _ABBREVIATION.search(flat[max(start, match.start() - 12) : match.start()]):
            continue
        if len(_WORD.findall(flat, start, match.start())) >= MIN_SENTENCE_WORDS and not flat[start : match.end()].endswith("..."):
            return True
        start = match.end()
    return False


def _is_chrome(line: str) -> bool:
    if _ENGAGEMENT.match(line) or _NUMBERS_ONLY.match(line) or _CUES.fullmatch(line.strip()):
        return True
    if any(pattern.search(line) for _, pattern in _PLATFORMS) and _label_words(_without(_TIMESTAMP, line)) <= MAX_CHROME_WORDS:
        return True
    left = _without(_LINK, _without(_HANDLE, _without(_TIMESTAMP, line)))
    return left != line and _label_words(left) <= MAX_CHROME_WORDS and not left.rstrip().endswith((".", "!", "?"))


def _visible_handle(lines: list[str]) -> str | None:
    for line in lines:
        match = _HANDLE.search(line)
        if match is None or _NOT_AUTHOR.search(line[: match.start()]):
            continue
        if not line[: match.start()].strip(" \t·•|\"'“”(") or _is_chrome(line):
            return normalize_handle("@" + match.group(1))
    return None


def _timestamp(lines: list[str]) -> str | None:
    for line in lines:
        match = _TIMESTAMP.search(line)
        if match is not None and _is_chrome(line):
            return clean_line(match.group(), MAX_DETAIL_CHARS)
    return None


def _platform(lines: list[str]) -> str | None:
    labels = "\n".join(line for line in lines if _is_chrome(line))
    return next((name for name, pattern in _PLATFORMS if pattern.search(labels)), None)


def _known_platform(value: str | None) -> str | None:
    words = " ".join(_WORD.findall((value or "").replace("_", " ").casefold()))
    return _PLATFORM_NAMES.get(words)


def truncation_cues(text: str) -> list[str]:
    found = []
    for match in _CUES.finditer(text):
        shown = match.group().strip()
        bare = not shown.startswith((".", "…"))
        mid_line = bare and text[: match.start()].rpartition("\n")[2].strip()
        if mid_line and not _CASED_MORE.fullmatch(shown):
            continue
        found.append(" ".join(shown.casefold().split()))
    if _ELLIPSIS_END.search(text):
        found.append("...")
    return list(dict.fromkeys(found))[:MAX_CUES]


def content_text(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if line.strip() and not _is_chrome(line))


def read_post(text: str) -> ExtractedPostMetadata:
    lines = [line for line in text.splitlines() if line.strip()]
    link = _LINK.search(text)
    return ExtractedPostMetadata(
        platform_guess=_platform(lines),
        visible_handle=_visible_handle(lines),
        timestamp_text=_timestamp(lines),
        body_text=text,
        link_text=clean_line(link.group().rstrip(".,;:!?…)"), MAX_LINK_CHARS) if link else None,
        truncation_cues=truncation_cues(text),
    )


def merge_posts(ocr: ExtractedPostMetadata | None, vlm: ExtractedPostMetadata | None) -> ExtractedPostMetadata | None:
    if vlm is None:
        return ocr
    read = read_post(vlm.body_text)
    first = ocr or read
    cues = [*first.truncation_cues, *read.truncation_cues, *(clean_line(item, MAX_DETAIL_CHARS) for item in vlm.truncation_cues)]
    return ExtractedPostMetadata(
        platform_guess=first.platform_guess or _known_platform(vlm.platform_guess),
        visible_handle=first.visible_handle or vlm.visible_handle or read.visible_handle,
        timestamp_text=first.timestamp_text or clean_line(vlm.timestamp_text, MAX_DETAIL_CHARS),
        body_text=first.body_text,
        quoted_post_text=vlm.quoted_post_text,
        link_text=first.link_text or clean_line(vlm.link_text, MAX_LINK_CHARS),
        truncation_cues=list(dict.fromkeys(item for item in cues if item))[:MAX_CUES],
    )


def _is_chart(text: str) -> bool:
    if _has_body_sentence(text):
        return False
    words = text.split()
    numbers = sum(any(ch.isdigit() for ch in word) for word in words)
    return numbers >= MIN_CHART_NUMBERS and numbers >= MIN_CHART_NUMBER_SHARE * len(words)


def classify_text(text: str, post: ExtractedPostMetadata) -> ProvenanceClass:
    engagement = any(_ENGAGEMENT.match(line) and _WORD.search(line) for line in text.splitlines())
    if post.platform_guess or post.visible_handle or engagement:
        return ProvenanceClass.SCREENSHOT_OF_POST
    if _is_chart(text):
        return ProvenanceClass.CHART_OR_GRAPHIC
    body = content_text(text) or text
    words = _label_words(body)
    if words < MIN_HEADLINE_WORDS:
        return ProvenanceClass.UNKNOWN_IMAGE
    if words <= MAX_HEADLINE_WORDS and not _has_body_sentence(body) and not post.truncation_cues:
        return ProvenanceClass.SCREENSHOT_OF_HEADLINE
    return ProvenanceClass.SCREENSHOT_OF_ARTICLE_EXCERPT


def missing_context(kind: ProvenanceClass, post: ExtractedPostMetadata | None) -> list[MissingContext]:
    if post is None:
        return ["missing_url", "missing_timestamp"]
    found: list[MissingContext] = []
    if post.link_text is None:
        found.append("missing_url")
    if post.timestamp_text is None:
        found.append("missing_timestamp")
    if kind is ProvenanceClass.SCREENSHOT_OF_HEADLINE:
        found.append("headline_only")
    if post.truncation_cues:
        found.append("possible_crop")
    if kind is ProvenanceClass.SCREENSHOT_OF_POST and _looks_threaded(post):
        found.append("missing_full_thread")
    return found


def _looks_threaded(post: ExtractedPostMetadata) -> bool:
    if "show this thread" in post.truncation_cues or _THREAD.search(post.body_text):
        return True
    lines = content_text(post.body_text).splitlines()
    match = _THREAD_COUNT.search(lines[-1]) if lines else None
    return match is not None and 1 <= int(match[1]) <= int(match[2]) and int(match[2]) > 1


def _tokens(text: str) -> list[str]:
    return [word.replace("’", "'") for word in _WORD.findall(text.casefold())]


def text_similarity(left: str, right: str) -> float:
    first, second = _tokens(left), _tokens(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    jaccard = len(set(first) & set(second)) / len(set(first) | set(second))
    ordered = SequenceMatcher(None, first[:MAX_ORDERED_TOKENS], second[:MAX_ORDERED_TOKENS], autojunk=False).ratio()
    return min(jaccard, ordered)


def compare_readings(ocr_text: str, vlm: ExtractedPostMetadata) -> float:
    known = {
        " ".join(_tokens(value))
        for value in (*(vlm.quoted_post_text or "").splitlines(), vlm.timestamp_text, vlm.link_text)
        if value and value.strip()
    }
    kept = [line for line in ocr_text.splitlines() if " ".join(_tokens(line)) not in known]
    whole = "\n".join(kept)
    return max(text_similarity(reading, vlm.body_text) for reading in (whole, content_text(whole)))


def changed_figures_or_negation(ocr_text: str, vlm: ExtractedPostMetadata) -> bool:
    seen = Counter(item.replace(",", "") for item in _FIGURE.findall(ocr_text))
    proposed = Counter(item.replace(",", "") for item in _FIGURE.findall(vlm.body_text))
    if proposed - seen:
        return True
    model_text = f"{vlm.body_text}\n{vlm.quoted_post_text or ''}"
    return len(_NEGATION.findall(ocr_text)) != len(_NEGATION.findall(model_text))
