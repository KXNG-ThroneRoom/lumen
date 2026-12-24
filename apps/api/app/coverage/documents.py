from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import cached_property
from html.parser import HTMLParser
from urllib.parse import urlsplit

from trafilatura.utils import decode_file

from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS
from ..fetch.url_guard import canonical_path, strip_tracking_params
from ..storage import StorageError, Store, StoredDocument
from .similarity import Fingerprint, Word, plain_names, split_words

TEXT_URL = re.compile(r"https?://[^\s<>\"'“”‘’)\]}]+")
MIN_SHARED_ENTITIES = 3
MIN_ENTITY_OVERLAP = 0.4
MIN_LINKED_ENTITY_OVERLAP = 0.2
MIN_SHARED_TERMS = 5
MIN_TERM_OVERLAP = 0.3
MIN_LINK_BLOCK_WORDS = 5
MIN_EVENT_ENTITIES = 2
MIN_EVENT_TERMS = 20
MIN_EVENT_TERM_OVERLAP = 0.4
LEAD_WORDS = 150
MIN_COMPARED_WORDS = 600
MAX_LENGTH_RATIO = 3
MIN_LEAD_NAMES = 3
MIN_LEAD_TERMS = 10
MIN_LEAD_TERM_OVERLAP = 0.25
MIN_NAME_STEM = 4

_BLOCK_TAGS = frozenset(
    "address article aside blockquote body dd div dl dt figcaption figure footer form h1 h2 h3 h4 h5 h6 header hr "
    "li main nav ol p pre section table td th tr ul".split()
)
_HIDDEN_TAGS = frozenset({"script", "style", "template"})
NOT_ENTITIES = (
    FUNCTION_WORDS
    | GENERIC_OPENERS
    | frozenset(
        """
        monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
        september october november december associated press reuters agence france presse bloomberg news storyful
        afp pti dpa prnewswire newswire globenewswire wire mr mrs ms dr copyright rights reserved source credit twitter
        truth social bluesky threads mastodon instagram facebook tiktok originally published distributed
        """.split()
    )
)


class CoverageError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PublicationTime:
    moment: datetime | None
    precise: bool

    def within(self, other: "PublicationTime", window: timedelta) -> bool | None:
        if self.moment is None or other.moment is None:
            return None
        return abs(self.moment - other.moment) <= window


def parse_publication_time(value: str | None, fetched_at: datetime) -> PublicationTime:
    unknown = PublicationTime(moment=None, precise=False)
    if not value:
        return unknown
    try:
        parsed = datetime.fromisoformat(value.strip())
        moment = (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        if moment.year <= 1970 or moment > fetched_at + timedelta(days=1):
            return unknown
    except (ValueError, OverflowError):
        return unknown
    return PublicationTime(moment=moment, precise=parsed.tzinfo is not None and len(value.strip()) > 10)


def url_host(url: str | None) -> str | None:
    try:
        host = (urlsplit(url or "").hostname or "").rstrip(".")
    except ValueError:
        return None
    for prefix in ("www.", "m.", "amp.", "mobile."):
        host = host.removeprefix(prefix)
    return host or None


def url_key(url: str | None) -> str | None:
    host = url_host(url)
    if host is None or url is None:
        return None
    try:
        parts = urlsplit(url)
        path = canonical_path(parts.path).rstrip("/")
        query = strip_tracking_params(parts.query)
    except (ValueError, UnicodeError):
        return None
    if not path and not query:
        return None
    return f"{host}{path}" + (f"?{query}" if query else "")


def text_urls(text: str) -> list[str]:
    return [match.group().rstrip(".,;:!?…") for match in TEXT_URL.finditer(text)]


class _ArticleLinks(HTMLParser):
    def __init__(self, article_text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self._article = f" {' '.join(word.value for word in split_words(article_text))} "
        self._pieces: list[str] = []
        self._pending: list[str] = []
        self._hidden = 0
        self._quoted_post = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in _HIDDEN_TAGS:
            self._hidden += 1
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag == "blockquote" and (self._quoted_post or "twitter-tweet" in (values.get("class") or "").split()):
            self._quoted_post += 1
        href = (values.get("href") or "").strip()
        if tag == "a" and href.lower().startswith(("http://", "https://")):
            (self.links if self._quoted_post else self._pending).append(href)

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN_TAGS and self._hidden:
            self._hidden -= 1
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag == "blockquote" and self._quoted_post:
            self._quoted_post -= 1

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._pieces.append(data)

    def close(self) -> None:
        super().close()
        self._flush()

    def _flush(self) -> None:
        if self._pending:
            words = [word.value for word in split_words("".join(self._pieces))]
            if len(words) >= MIN_LINK_BLOCK_WORDS and f" {' '.join(words)} " in self._article:
                self.links.extend(self._pending)
        self._pieces = []
        self._pending = []


def article_links(raw: bytes, article_text: str) -> list[str]:
    parser = _ArticleLinks(article_text)
    parser.feed(decode_file(raw))
    parser.close()
    return parser.links


@dataclass(frozen=True)
class CoverageDocument:
    document_id: str
    text: str
    title: str | None = None
    site_name: str | None = None
    source_label: str | None = None
    authors: tuple[str, ...] = ()
    final_url: str | None = None
    canonical_url: str | None = None
    other_urls: tuple[str, ...] = ()
    body_links: tuple[str, ...] = ()
    published: PublicationTime = field(default_factory=lambda: PublicationTime(None, False))

    @cached_property
    def fingerprint(self) -> Fingerprint:
        return Fingerprint(self.text)

    @cached_property
    def host(self) -> str | None:
        return url_host(self.final_url)

    @cached_property
    def links(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.body_links, *text_urls(self.text))))

    @cached_property
    def page_urls(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for url in (self.canonical_url, self.final_url, *self.other_urls):
            key = url_key(url)
            if key is not None and url is not None:
                found.setdefault(key, url)
        return found

    @cached_property
    def prose_words(self) -> tuple[Word, ...]:
        inside = {at for match in TEXT_URL.finditer(self.text) for at in range(match.start(), match.end())}
        return tuple(word for word in self.fingerprint.words if word.start not in inside)

    @cached_property
    def terms(self) -> frozenset[str]:
        return frozenset(
            word.value
            for word in self.prose_words
            if len(word.value) >= 4 and word.value.isalpha() and word.value not in NOT_ENTITIES
        )

    @cached_property
    def entities(self) -> frozenset[str]:
        lowercase: set[str] = set()
        capitalized: set[str] = set()
        for word in self.prose_words:
            raw = self.text[word.start : word.end]
            if not raw[0].isupper():
                lowercase.add(word.value)
            elif len(word.value) >= 3 or (len(word.value) == 2 and raw.isupper()):
                capitalized.add(word.value)
        return frozenset(capitalized - lowercase - NOT_ENTITIES)

    def opening(self, words: int) -> "CoverageDocument":
        if words >= len(self.fingerprint.words):
            return self
        return replace(self, text=self.text[: self.fingerprint.words[words].start])

    @cached_property
    def lead_names(self) -> frozenset[str]:
        lead = split_words(plain_names(f"{self.title or ''}\n{self.opening(LEAD_WORDS).text}"))
        return frozenset(word.value for word in lead) & self.names

    @cached_property
    def title_names(self) -> frozenset[str]:
        return frozenset(word.value for word in split_words(plain_names(self.title or ""))) & self.names

    @cached_property
    def names(self) -> frozenset[str]:
        plain = replace(self, text=plain_names(TEXT_URL.sub(" ", self.text)))
        return plain.entities

    @property
    def ranked_names(self) -> list[str]:
        counts = Counter(word.value for word in split_words(plain_names(self.text)))
        return sorted(self.names, key=lambda name: (-counts[name], name))

    @property
    def order_key(self) -> tuple[bool, datetime, str]:
        moment = self.published.moment
        return moment is None, moment or datetime.max.replace(tzinfo=timezone.utc), self.document_id

    @property
    def outlet(self) -> str:
        return self.site_name or self.host or self.source_label or self.title or self.document_id


def _overlaps(left: frozenset[str], right: frozenset[str], least: int, ratio: float) -> bool:
    shared = len(left & right)
    return shared >= least and shared >= ratio * min(len(left), len(right))


def share_entities(left: CoverageDocument, right: CoverageDocument) -> bool:
    return _overlaps(left.entities, right.entities, MIN_SHARED_ENTITIES, MIN_ENTITY_OVERLAP)


def _distinct_names(names: frozenset[str]) -> frozenset[str]:
    kept: list[str] = []
    for name in sorted(names):
        if not any(len(item) >= MIN_NAME_STEM and name.startswith(item) for item in kept):
            kept.append(name)
    return frozenset(kept)


def _same_opening(left: CoverageDocument, right: CoverageDocument) -> bool:
    shared = left.lead_names & right.lead_names
    return (
        len(_distinct_names(shared)) >= MIN_LEAD_NAMES
        and bool(shared & (left.title_names | right.title_names))
        and _overlaps(left.terms, right.terms, MIN_LEAD_TERMS, MIN_LEAD_TERM_OVERLAP)
    )


def share_event(left: CoverageDocument, right: CoverageDocument) -> bool:
    if left.lead_names and right.lead_names and not left.lead_names & right.lead_names:
        return False
    shorter = min(len(left.fingerprint.words), len(right.fingerprint.words))
    compared = max(MIN_COMPARED_WORDS, MAX_LENGTH_RATIO * shorter)
    left, right = left.opening(compared), right.opening(compared)
    return (
        share_entities(left, right)
        or (
            len(left.entities & right.entities) >= MIN_EVENT_ENTITIES
            and _overlaps(left.terms, right.terms, MIN_EVENT_TERMS, MIN_EVENT_TERM_OVERLAP)
        )
        or _same_opening(left, right)
    )


def share_subject(left: CoverageDocument, right: CoverageDocument) -> bool:
    return _overlaps(left.entities, right.entities, MIN_SHARED_ENTITIES, MIN_LINKED_ENTITY_OVERLAP) or _overlaps(
        left.terms, right.terms, MIN_SHARED_TERMS, MIN_TERM_OVERLAP
    )


def _from_stored(stored: StoredDocument, store: Store) -> CoverageDocument:
    if stored.text_sha256 is None:
        raise CoverageError("no_text", f"Document {stored.document_id} has no stored text to compare.")
    fetched_html = stored.input_method == "url" and stored.raw_content_type != "text/plain"
    try:
        text = store.get_blob(stored.text_sha256).decode("utf-8")
        links = article_links(store.get_blob(stored.raw_sha256), text) if fetched_html else []
    except StorageError as exc:
        raise CoverageError(
            "stored_text_unavailable", f"The stored text of document {stored.document_id} is missing or damaged."
        ) from exc
    return CoverageDocument(
        document_id=stored.document_id,
        text=text,
        title=stored.title,
        site_name=stored.site_name,
        source_label=stored.metadata.get("source_label"),
        authors=tuple(stored.authors),
        final_url=stored.final_url,
        canonical_url=stored.metadata.get("canonical_url"),
        other_urls=(stored.requested_url,) if stored.requested_url else (),
        body_links=tuple(links),
        published=parse_publication_time(stored.published_at, stored.fetched_at),
    )


def load_document(document_id: str, store: Store) -> CoverageDocument:
    stored = store.get_document(document_id)
    if stored is None:
        raise CoverageError("document_not_found", f"No stored document has the ID {document_id}.")
    return _from_stored(stored, store)
