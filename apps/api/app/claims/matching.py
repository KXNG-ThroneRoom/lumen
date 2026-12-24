"""Locate a model-proposed quote in the article text.

Constitution Article XVII, rule 3: a claim is accepted only if its quote is
found in the source text. This module decides that deterministically.

Two passes, both confined to a single paragraph (paragraphs are separated by
"\\n\\n", as produced by app.article):

1. Exact: the quote, as given, is a substring of one paragraph.
2. Tolerant: forgives only typographic differences a model commonly
   introduces: straight vs curly quotes and apostrophes, hyphen and dash
   variants, non-breaking and other space characters, runs of whitespace,
   invisible soft hyphens / zero-width spaces, and leading/trailing
   whitespace or enclosing quotation marks. Words, numbers, letter case and
   all other punctuation must be identical.

Offsets always refer to the ORIGINAL text, so text[start:end] is the stored
quote. Python strings index by code point, so astral characters (emoji) count
as one position; a match is additionally refused if it would cut through a
combining sequence (accent marks, emoji modifiers, zero-width joiners).
"""

from __future__ import annotations

import re
import unicodedata

PARAGRAPH_SEPARATOR = "\n\n"

_SINGLE_QUOTES = "'‘’‚‛′ʼ＇"
_DOUBLE_QUOTES = '"“”„‟″＂«»'
_DASHES = "-‐‑‒–—―−﹘﹣－"
_SPACES = "              　"
_INVISIBLE = "­​⁠﻿"  # dropped entirely; ZWJ (U+200D) is NOT here, it joins emoji

_FOLD: dict[str, str] = {}
_FOLD.update({c: "'" for c in _SINGLE_QUOTES})
_FOLD.update({c: '"' for c in _DOUBLE_QUOTES})
_FOLD.update({c: "-" for c in _DASHES})
_FOLD.update({c: " " for c in _SPACES})
_ENCLOSING = set(_SINGLE_QUOTES) | set(_DOUBLE_QUOTES)
_BLANK_LINE = re.compile(r"\n[^\S\n]*\n")


def paragraph_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) offsets of each paragraph; paragraph number = index + 1."""
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        cut = text.find(PARAGRAPH_SEPARATOR, start)
        if cut == -1:
            spans.append((start, len(text)))
            return spans
        spans.append((start, cut))
        start = cut + len(PARAGRAPH_SEPARATOR)


def paragraph_of(spans: list[tuple[int, int]], offset: int) -> int:
    """1-based paragraph number containing a character offset."""
    for number, (start, end) in enumerate(spans, start=1):
        if start <= offset < end or (offset == end and start == end):
            return number
    raise ValueError(f"offset {offset} is not inside any paragraph")


def _fold_char(ch: str) -> str:
    if ch in _INVISIBLE:
        return ""
    folded = _FOLD.get(ch, ch)
    return " " if folded.isspace() else folded


def _normalize_with_map(s: str) -> tuple[str, list[int], list[int]]:
    """Fold typography and collapse whitespace; map each output char to original [start, end)."""
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for i, ch in enumerate(s):
        folded = _fold_char(ch)
        if not folded:
            continue
        if folded == " " and out and out[-1] == " ":
            ends[-1] = i + 1  # extend the collapsed whitespace run
            continue
        out.append(folded)
        starts.append(i)
        ends.append(i + 1)
    return "".join(out), starts, ends


def tolerant_normalize(s: str) -> str:
    """The normalization under which a tolerant match is judged equal."""
    return _normalize_with_map(unicodedata.normalize("NFC", s))[0].strip(" ")


def _is_attached(ch: str) -> bool:
    """True for code points that belong to the preceding character's cluster."""
    if unicodedata.category(ch) in ("Mn", "Me", "Mc"):
        return True
    cp = ord(ch)
    return (
        ch == "‍"
        or 0xFE00 <= cp <= 0xFE0F  # variation selectors
        or 0x1F3FB <= cp <= 0x1F3FF  # emoji skin-tone modifiers
        or 0xE0020 <= cp <= 0xE007F  # emoji tag sequences
    )


def _clean_boundaries(text: str, start: int, end: int) -> bool:
    if start >= end:
        return False
    if _is_attached(text[start]):
        return False
    if start > 0 and text[start - 1] == "‍":
        return False
    if end < len(text) and _is_attached(text[end]):
        return False
    if text[end - 1] == "‍":
        return False
    return True


def _pick(matches: list[tuple[int, int, int]], hint_paragraph: int | None) -> tuple[int, int] | None:
    if not matches:
        return None
    if hint_paragraph is not None:
        for para, start, end in matches:
            if para == hint_paragraph:
                return start, end
    _, start, end = matches[0]
    return start, end


def _exact_matches(text: str, spans: list[tuple[int, int]], quote: str) -> list[tuple[int, int, int]]:
    found: list[tuple[int, int, int]] = []
    for number, (p_start, p_end) in enumerate(spans, start=1):
        para = text[p_start:p_end]
        pos = para.find(quote)
        while pos != -1:
            start, end = p_start + pos, p_start + pos + len(quote)
            if _clean_boundaries(text, start, end):
                found.append((number, start, end))
            pos = para.find(quote, pos + 1)
    return found


def _strip_enclosing(norm_quote: str) -> str:
    s = norm_quote.strip(" ")
    while s and s[0] in _ENCLOSING:
        s = s[1:].lstrip(" ")
    while s and s[-1] in _ENCLOSING:
        s = s[:-1].rstrip(" ")
    return s


def _tolerant_matches(text: str, spans: list[tuple[int, int]], needle: str) -> list[tuple[int, int, int]]:
    found: list[tuple[int, int, int]] = []
    if not needle:
        return found
    for number, (p_start, p_end) in enumerate(spans, start=1):
        norm, starts, ends = _normalize_with_map(text[p_start:p_end])
        pos = norm.find(needle)
        while pos != -1:
            last = pos + len(needle) - 1
            start, end = p_start + starts[pos], p_start + ends[last]
            if _clean_boundaries(text, start, end):
                found.append((number, start, end))
            pos = norm.find(needle, pos + 1)
    return found


# A sentence ends at . ! or ?, optionally followed by closing quotes/brackets, then whitespace and
# the capital letter or digit (optionally after an opening quote) that starts the next sentence.
_BOUNDARY = re.compile(r"[.!?][\"'”’)\]]*\s+(?=[\"'“‘(\[]?[A-Z0-9])")
_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "st", "no", "nos", "inc", "ltd", "co", "corp", "jr", "sr",
    "gen", "gov", "sen", "rep", "rev", "lt", "col", "capt", "sgt", "vs", "etc", "approx", "dept", "est", "fig",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "a.m", "p.m", "e.g", "i.e", "u.s", "u.k", "u.n", "e.u",
}  # fmt: skip
_LAST_WORD = re.compile(r"(\S+)$")
_CONTEXT_CHARS = 80
_LETTERED = re.compile(
    r"\b(?:(?:Part(?:y|ies)|Compan(?:y|ies)|Countr(?:y|ies)|Cit(?:y|ies)|(?:Firm|Bank|Union|Team|Group|State|Town|Bloc|Coalition|"
    r"Faction|Side|Outlet|School|Hospital|Building|Terminal|Site|Region|Area|Product|Drug|Vaccine)s?)"
    r"|(?i:(?:plan|option|proposal|proposition|section|part|phase|stage|grade|type|tier|level|exhibit|annex|schedule|zone|"
    r"block|ward|unit|gate|platform|route|war|vitamin)s?|hepatitis|influenza|appendix|categor(?:y|ies)|class(?:es)?|series))"
    r"\s+(?:[A-Z](?:,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+))*[A-Z]\Z"
)
_INITIAL_NEXT = re.compile(r"[A-Z]\.")


def _ends_sentence(text: str, boundary: re.Match[str]) -> bool:
    if text[boundary.start()] != ".":
        return True
    before = text[max(0, boundary.start() - _CONTEXT_CHARS) : boundary.start()]
    last = _LAST_WORD.search(before)
    word = last.group(1).lstrip("\"'“‘([") if last else ""
    if word.casefold() in _ABBREVIATIONS:
        return False
    if _LETTERED.search(before) and not _INITIAL_NEXT.match(text, boundary.end()):
        return True
    if re.fullmatch(r"[A-Za-z]", word) or re.fullmatch(r"(?:[A-Za-z]\.)+[A-Za-z]", word):
        return False  # an initial ("J.") or dotted acronym ("U.S.")
    return True


def spans_multiple_sentences(quote: str) -> bool:
    """True when `quote` contains a sentence boundary before its end.

    Conservative: a period after a known abbreviation (Mr., U.S., Jan.), a single
    initial (J. K. Rowling) or a dotted acronym is not treated as a boundary, and
    decimals never are (no whitespace after the point). Errs toward "one sentence".
    """
    q = quote.strip()
    for m in _BOUNDARY.finditer(q):
        if m.end() >= len(q):
            break
        if not _ends_sentence(q, m):
            continue
        return True
    return False


def locate_quote(text: str, quote: str, *, hint_paragraph: int | None) -> tuple[int, int] | None:
    """Return (start, end) offsets of `quote` in `text`, or None if it is not there.

    Exact matches win over tolerant ones; among several matches of the same
    kind, the one in `hint_paragraph` (1-based) is preferred, else the first.
    """
    if not quote or not quote.strip():
        return None
    spans = paragraph_spans(text)

    for candidate in (quote, quote.strip()):
        hit = _pick(_exact_matches(text, spans, candidate), hint_paragraph)
        if hit:
            return hit

    if _BLANK_LINE.search(quote.strip()):
        return None  # a quote that spans a paragraph break is never accepted

    norm_quote = tolerant_normalize(quote)
    for needle in (norm_quote, _strip_enclosing(norm_quote)):
        hit = _pick(_tolerant_matches(text, spans, needle), hint_paragraph)
        if hit:
            return hit
    return None


def sentence_containing(paragraph: str, start: int, end: int) -> str:
    first, cut = 0, len(paragraph)
    for match in _BOUNDARY.finditer(paragraph):
        if not _ends_sentence(paragraph, match):
            continue
        if match.end() <= start:
            first = match.end()
        elif match.end() >= end:
            cut = match.end()
            break
    return paragraph[first:cut].strip()


def sentence_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for paragraph_start, paragraph_end in paragraph_spans(text):
        paragraph = text[paragraph_start:paragraph_end]
        cuts = [0]
        for match in _BOUNDARY.finditer(paragraph):
            if _ends_sentence(paragraph, match):
                cuts.append(match.end())
        for start, end in zip(cuts, [*cuts[1:], len(paragraph)], strict=True):
            sentence = paragraph[start:end]
            if sentence.strip():
                lead = len(sentence) - len(sentence.lstrip())
                spans.append((paragraph_start + start + lead, paragraph_start + start + len(sentence.rstrip())))
    return spans
