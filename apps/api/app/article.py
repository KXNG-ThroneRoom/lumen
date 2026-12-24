"""Extract clean article text and metadata from raw news-article HTML.

Pure function module: no network, no global state, no logging of article text.
The text is normalized deterministically so later steps can match exact quotes.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from itertools import islice
from typing import Any

import trafilatura
from lxml import etree
from lxml import html as lxml_html
from pydantic import BaseModel, ConfigDict
from trafilatura.utils import decode_file

EXTRACTOR_NAME = "trafilatura"
ARTICLE_LD_TYPES = {"newsarticle", "article", "reportagenewsarticle"}
_SENTENCE_GOES_ON = re.compile(r"""\s*(?:[a-z]|[,.;!?)'"’”])""")
_CLOSING_MARKS = "\"'’”)]"
_MID_SENTENCE_ENDINGS = frozenset("a an the of to in on at for by with from and or that his her their its".split())
_SENTENCE_WORDS = 5
_SENTENCE_BLOCKS = frozenset({"p", "li", "blockquote"})
_LINK_CONTENT_TAGS = frozenset({"a", "abbr", "b", "br", "cite", "em", "i", "img", "mark", "small", "span", "strong", "sub", "sup", "svg", "u"})
_MAX_LINK_ELEMENTS = 20
_TAIL_CHARS = 40
_HIDING_STYLE = re.compile(r"display:none|visibility:(?:hidden|collapse)|(?:opacity|font-size):0(?![\d.]*[1-9])")
_HIDING_CLASS = re.compile(
    r"(?<!overflow-)(?<![a-z])(?:hidden|hide|invisible|offscreen|d-none|sr-only|visually-?hidden|screen-?reader)(?![a-z])"
)
_HTMLISH = re.compile(r"<\s*(!doctype|html|head|body|article|main|div|p|h1|h2|span|section|title)\b", re.I)
_PAYWALL_PHRASES = (
    "subscribe to continue reading",
    "subscribe to read",
    "subscribers only",
    "for subscribers",
    "already a subscriber",
    "sign in to continue reading",
    "log in to continue reading",
    "create a free account to continue",
    "become a subscriber",
    "subscribe now to read",
)


class ArticleExtractionError(Exception):
    """Raised when no usable article text can be extracted."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ExtractedArticle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None
    authors: list[str]
    published_at: str | None
    site_name: str | None
    language: str | None
    canonical_url: str | None
    text: str
    text_sha256: str
    word_count: int
    extractor: str
    extractor_version: str
    metadata_sources: dict[str, str]
    warnings: list[str]


def _decode(html: bytes | str, charset: str | None) -> str:
    if isinstance(html, str):
        return html
    if charset:
        try:
            return html.decode(charset, errors="replace")
        except (LookupError, TypeError):
            pass
    try:
        return decode_file(html)
    except Exception:  # never crash on bad bytes
        return html.decode("utf-8", errors="replace")


def _clean(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()
    return cleaned or None


def _normalize_text(raw: str) -> str:
    paragraphs = []
    for para in unicodedata.normalize("NFC", raw).replace("\r", "\n").split("\n"):
        para = re.sub(r"[ \t ]+", " ", para).strip()
        if para:
            paragraphs.append(para)
    return "\n\n".join(paragraphs)


def _is_hidden(element: Any) -> bool:
    if element.get("hidden") is not None or (element.get("aria-hidden") or "").strip().lower() == "true":
        return True
    if element.tag in ("template", "noscript") or (element.tag == "dialog" and element.get("open") is None):
        return True
    style = re.sub(r"\s+", "", element.get("style") or "").lower()
    return bool(_HIDING_STYLE.search(style) or _HIDING_CLASS.search((element.get("class") or "").lower()))


def _is_plain_link_wrapper(element: Any) -> bool:
    return element.tag == "span" and element.get("class", "").split() == ["link"] and set(element.attrib) <= {"class", "id"}


def _holds_only_shown_link_text(element: Any) -> bool:
    inside = list(islice(element.iterdescendants(), _MAX_LINK_ELEMENTS + 1))
    return len(inside) <= _MAX_LINK_ELEMENTS and all(
        item.tag in _LINK_CONTENT_TAGS
        and not _is_hidden(item)
        and item.get("style") is None
        and (item.tag != "span" or item.get("class") is None or _is_plain_link_wrapper(item))
        for item in inside
    )


def _continues_a_sentence(before: tuple[int, str], after: str) -> bool:
    words, last = before
    if last.endswith(":"):
        return False
    if _SENTENCE_GOES_ON.match(after):
        return True
    open_sentence = not last.rstrip(_CLOSING_MARKS).endswith((".", "!", "?"))
    return open_sentence and (words >= _SENTENCE_WORDS or last.lower() in _MID_SENTENCE_ENDINGS)


def _read_on(before: tuple[int, str], text: str | None) -> tuple[int, str]:
    words, last = before
    for word in (text or "").split():
        ended = word.rstrip(_CLOSING_MARKS).endswith((".", "!", "?"))
        words, last = 0 if ended else words + 1, word[-_TAIL_CHARS:]
    return words, last


def _link_wrappers_in_sentences(page: Any) -> list[Any]:
    found: list[Any] = []
    before = (0, "")
    blocks = hidden = 0
    links: list[tuple[Any, tuple[int, str]]] = []
    for event, element in etree.iterwalk(page, events=("start", "end")):
        if event == "start":
            if element.tag in _SENTENCE_BLOCKS:
                blocks += 1
                before = (0, "")
            hidden += _is_hidden(element)
            if element.tag == "a":
                links.append((element, before))
            if blocks and not hidden and _is_plain_link_wrapper(element):
                link, start = links[-1] if links else (None, before)
                node = element if link is None else link
                if (
                    _holds_only_shown_link_text(element)
                    and (link is not None or element.find(".//a") is not None)
                    and _continues_a_sentence(start, (node.tail or "")[:_TAIL_CHARS])
                ):
                    found.append(element)
            if not _is_hidden(element):
                before = _read_on(before, element.text)
        else:
            hidden -= _is_hidden(element)
            if element.tag == "a" and links:
                links.pop()
            if element.tag in _SENTENCE_BLOCKS:
                blocks -= 1
                before = (0, "")
            before = _read_on(before, element.tail)
    return found


def _keeping_linked_words(decoded: str) -> Any:
    page = trafilatura.load_html(decoded)
    if page is None:
        return decoded
    wrappers = _link_wrappers_in_sentences(page)
    if not wrappers:
        return decoded
    for element in wrappers:
        element.attrib.clear()
    return page


def _ld_nodes(tree: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def walk(item: Any) -> None:
        if isinstance(item, list):
            for sub in item:
                walk(sub)
        elif isinstance(item, dict):
            nodes.append(item)
            if "@graph" in item:
                walk(item["@graph"])

    for script in tree.xpath('//script[@type="application/ld+json"]'):
        try:
            walk(json.loads(script.text_content()))
        except (ValueError, TypeError):
            continue
    return nodes


def _ld_types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return {v.lower() for v in values if isinstance(v, str)}


def _ld_names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [n for n in (_clean(p) for p in re.split(r"\s*;\s*", value)) if n]
    if isinstance(value, dict):
        return _ld_names(value.get("name"))
    if isinstance(value, list):
        return [n for item in value for n in _ld_names(item)]
    return []


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _meta(tree: Any, *names: str) -> list[str]:
    out = []
    for el in tree.xpath("//meta[@content]"):
        key = (el.get("property") or el.get("name") or "").strip().lower()
        if key in names:
            val = _clean(el.get("content"))
            if val:
                out.append(val)
    return out


def _json_ld_metadata(tree: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    publisher_name = None
    for node in _ld_nodes(tree):
        if _ld_types(node) & ARTICLE_LD_TYPES:
            result.setdefault("title", _clean(node.get("headline")) or _clean(node.get("name")))
            result.setdefault("published_at", _clean(node.get("datePublished")))
            authors = _dedupe(_ld_names(node.get("author")))
            if authors:
                result.setdefault("authors", authors)
            names = _ld_names(node.get("publisher"))
            if names:
                publisher_name = publisher_name or names[0]
            lang = _clean(node.get("inLanguage"))
            if lang:
                result.setdefault("language", lang)
            url = _clean(node.get("mainEntityOfPage")) if isinstance(node.get("mainEntityOfPage"), str) else None
            if url:
                result.setdefault("canonical_url", url)
        elif "organization" in _ld_types(node) or "newsmediaorganization" in _ld_types(node):
            names = _ld_names(node.get("name"))
            if names:
                publisher_name = publisher_name or names[0]
    if publisher_name:
        result["site_name"] = publisher_name
    return {k: v for k, v in result.items() if v}


def _meta_tag_metadata(tree: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    title = _meta(tree, "og:title")
    if title:
        result["title"] = title[0]
    site = _meta(tree, "og:site_name", "application-name")
    if site:
        result["site_name"] = site[0]
    published = _meta(tree, "article:published_time", "og:article:published_time", "date", "datepublished", "pubdate")
    if published:
        result["published_at"] = published[0]
    authors = _dedupe(_meta(tree, "author", "article:author", "byl"))
    authors = [a for a in authors if not a.lower().startswith(("http://", "https://"))]
    if authors:
        result["authors"] = authors
    lang = tree.xpath("string(/html/@lang)")
    lang = _clean(lang) or (_meta(tree, "og:locale") or [None])[0]
    if lang:
        result["language"] = lang
    return result


def _canonical_url(tree: Any) -> tuple[str | None, str | None]:
    for href in tree.xpath('//link[@rel="canonical"]/@href'):
        val = _clean(href)
        if val:
            return val, "meta_tag"
    og = _meta(tree, "og:url")
    if og:
        return og[0], "meta_tag"
    return None, None


def _looks_like_html(text: str) -> bool:
    if "\x00" in text[:2000]:
        return False
    return bool(_HTMLISH.search(text))


def extract_article(
    html: bytes | str,
    *,
    url: str | None = None,
    charset: str | None = None,
    min_words: int = 80,
) -> ExtractedArticle:
    """Extract main text and metadata from article HTML. See module docstring."""

    not_html = ArticleExtractionError(
        "not_html", "This does not look like a web page (HTML). Please check the link or paste the article text instead."
    )
    if not html:
        raise not_html
    decoded = _decode(html, charset)
    if not _looks_like_html(decoded):
        raise not_html

    try:
        tree = lxml_html.fromstring(decoded)
    except Exception:
        raise not_html from None

    doc = None
    try:
        doc = trafilatura.bare_extraction(
            _keeping_linked_words(decoded),
            url=url,
            favor_precision=True,
            include_comments=False,
            include_tables=False,
            include_images=False,
            include_links=False,
            with_metadata=True,
            deduplicate=False,
        )
    except Exception:
        doc = None
    raw_text = getattr(doc, "text", None) if doc is not None else None
    text = _normalize_text(raw_text or "")
    if not text:
        raise ArticleExtractionError(
            "no_main_text",
            "We could not find the main article text on this page. It may be blocked, empty or not an article. "
            "You can paste the article text instead.",
        )
    word_count = len(text.split())
    if word_count < min_words:
        raise ArticleExtractionError(
            "too_short",
            f"Only {word_count} words of article text were found (at least {min_words} are needed). "
            "The page may be paywalled or blocked. You can paste the article text instead.",
        )

    ld = _json_ld_metadata(tree)
    mt = _meta_tag_metadata(tree)
    ex: dict[str, Any] = {}
    if doc is not None:
        ex = {
            "title": _clean(doc.title),
            "authors": _dedupe([n for n in (_clean(a) for a in re.split(r"\s*;\s*", doc.author or "")) if n]),
            "published_at": _clean(doc.date),
            "site_name": _clean(doc.sitename),
            "language": _clean(doc.language),
        }

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for field, empty in (
        ("title", None),
        ("authors", []),
        ("published_at", None),
        ("site_name", None),
        ("language", None),
    ):
        for label, src in (("json_ld", ld), ("meta_tag", mt), ("extractor", ex)):
            if src.get(field):
                values[field] = src[field]
                sources[field] = label
                break
        else:
            values[field] = empty
    canonical, canon_src = _canonical_url(tree)
    if not canonical and ld.get("canonical_url"):
        canonical, canon_src = ld["canonical_url"], "json_ld"
    if canonical:
        sources["canonical_url"] = canon_src or "meta_tag"

    warnings: list[str] = []
    if not values["published_at"]:
        warnings.append("No publication date found")
    if not values["authors"]:
        warnings.append("No author found")
    if word_count < 300 and any(p in decoded.lower() for p in _PAYWALL_PHRASES):
        warnings.append("Possible paywall: text is very short and the page mentions a subscription")

    return ExtractedArticle(
        title=values["title"],
        authors=values["authors"],
        published_at=values["published_at"],
        site_name=values["site_name"],
        language=values["language"],
        canonical_url=canonical,
        text=text,
        text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        word_count=word_count,
        extractor=EXTRACTOR_NAME,
        extractor_version=trafilatura.__version__,
        metadata_sources=sources,
        warnings=warnings,
    )
