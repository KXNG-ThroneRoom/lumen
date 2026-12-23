from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import chain, zip_longest
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree
from xml.parsers import expat

import httpx

from ..claims.grounding import FUNCTION_WORDS
from ..fetch import USER_AGENT
from ..ingest import IngestError, UrlIngestResponse
from .documents import url_host, url_key
from .similarity import split_words
from .types import DiscoveryService, FailedUrl

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"
DEFAULT_MAX_CANDIDATES = 5
MAX_CANDIDATES = 10
MAX_QUERY_TERMS = 6
SEARCH_RESULTS = 25
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_URL_CHARS = 2048

_EMBEDDED_URL = re.compile(rb"https?://[\x21-\x7e]+")


class DiscoveryError(Exception):
    pass


@dataclass(frozen=True)
class DiscoveryResult:
    query: str
    urls: list[str]
    warnings: list[str]
    services: list[DiscoveryService]


@dataclass(frozen=True)
class IngestedCandidates:
    document_ids: list[str]
    failed: list[FailedUrl]


def build_query(title: str | None, claims: Iterable[str] = ()) -> str:
    for source in (title, *claims):
        terms: dict[str, None] = {}
        for word in split_words(source or ""):
            if len(word.value) >= 3 and word.value.isalnum() and word.value not in FUNCTION_WORDS:
                terms.setdefault(word.value, None)
        if len(terms) >= 2:
            return " ".join(list(terms)[:MAX_QUERY_TERMS])
    return ""


def _get(client: httpx.Client, url: str, params: dict[str, str]) -> bytes:
    body = bytearray()
    try:
        with client.stream("GET", url, params=params, follow_redirects=False) as response:
            if response.status_code != 200:
                raise DiscoveryError(f"answered with status {response.status_code}")
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise DiscoveryError("sent a response that is too large")
    except httpx.HTTPError as exc:
        raise DiscoveryError(f"could not be reached ({type(exc).__name__})") from None
    return bytes(body)


def _usable(url: str) -> bool:
    return 0 < len(url) <= MAX_URL_CHARS and url.isprintable()


def _search_gdelt(client: httpx.Client, query: str) -> tuple[list[str], int]:
    params = {
        "query": query,
        "mode": "ArtList",
        "format": "json",
        "maxrecords": str(SEARCH_RESULTS),
        "sort": "HybridRel",
    }
    try:
        payload: Any = json.loads(_get(client, GDELT_URL, params).decode("utf-8", errors="replace"), strict=False)
    except ValueError:
        raise DiscoveryError("sent a response that is not valid JSON") from None
    articles = payload.get("articles", []) if isinstance(payload, dict) else []
    if not isinstance(articles, list):
        raise DiscoveryError("sent a response in an unexpected format")
    urls = [item["url"] for item in articles if isinstance(item, dict) and isinstance(item.get("url"), str)]
    return [url for url in urls if _usable(url)][:SEARCH_RESULTS], 0


def publisher_url(link: str) -> str | None:
    if url_host(link) != "news.google.com":
        return link
    encoded = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1]
    try:
        decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except (binascii.Error, ValueError):
        return None
    match = _EMBEDDED_URL.search(decoded)
    return match.group().decode("ascii") if match else None


def _refuse_declaration(*_: object) -> None:
    raise DiscoveryError("sent a feed with a document type or entity declaration, which is refused")


def parse_feed(body: bytes) -> ElementTree.Element:
    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = _refuse_declaration
    guard.EntityDeclHandler = _refuse_declaration
    guard.UnparsedEntityDeclHandler = _refuse_declaration
    guard.ExternalEntityRefHandler = _refuse_declaration
    try:
        guard.Parse(body, True)
        return ElementTree.fromstring(body)
    except (expat.ExpatError, ElementTree.ParseError, LookupError, ValueError):
        raise DiscoveryError("sent a feed that is not valid XML") from None


def _search_google_news(client: httpx.Client, query: str) -> tuple[list[str], int]:
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    root = parse_feed(_get(client, GOOGLE_NEWS_URL, params))
    links = [(item.findtext("link") or "").strip() for item in root.iterfind("./channel/item")][:SEARCH_RESULTS]
    urls = [publisher_url(link) for link in links if link]
    return [url for url in urls if url and _usable(url)], sum(url is None for url in urls)


_SEARCHES: tuple[tuple[str, str, Callable[[httpx.Client, str], tuple[list[str], int]]], ...] = (
    ("GDELT", GDELT_URL, _search_gdelt),
    ("Google News", GOOGLE_NEWS_URL, _search_google_news),
)


def default_client() -> httpx.Client:
    return httpx.Client(timeout=10.0, trust_env=False, follow_redirects=False, headers={"User-Agent": USER_AGENT})


def discover_urls(
    query: str,
    *,
    client: httpx.Client,
    exclude: Iterable[str] = (),
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
) -> DiscoveryResult:
    if not 1 <= max_candidates <= MAX_CANDIDATES:
        raise ValueError(f"max_candidates must be between 1 and {MAX_CANDIDATES}")
    if not query:
        return DiscoveryResult(
            query="",
            urls=[],
            warnings=["Related coverage was not searched: the document has no title or claims to search for."],
            services=[],
        )
    warnings: list[str] = []
    results: list[list[str]] = []
    services: list[DiscoveryService] = []
    for name, address, search in _SEARCHES:
        host = urlsplit(address).netloc
        try:
            urls, hidden = search(client, query)
        except DiscoveryError as exc:
            warnings.append(f"{name} search failed: the service {exc}. Coverage found this way is missing.")
            services.append(DiscoveryService(name=name, host=host, outcome="failed", returned_urls=[], hidden_links=0))
            continue
        results.append(urls)
        services.append(
            DiscoveryService(name=name, host=host, outcome="answered", returned_urls=urls, hidden_links=hidden)
        )
        if hidden:
            warnings.append(
                f"{name} returned {hidden} links that do not reveal the publisher's address. They were not opened."
            )
    seen = {key for key in map(url_key, exclude) if key}
    chosen: list[str] = []
    for url in chain.from_iterable(zip_longest(*results)):
        if url is None:
            continue
        key = url_key(url) or url
        if key not in seen and len(chosen) < max_candidates:
            seen.add(key)
            chosen.append(url)
    if not chosen:
        warnings.append("The search for related coverage found no articles that could be opened.")
    return DiscoveryResult(query=query, urls=chosen, warnings=warnings, services=services)


def ingest_candidates(urls: Iterable[str], ingest: Callable[[str], UrlIngestResponse]) -> IngestedCandidates:
    document_ids: dict[str, None] = {}
    failed: list[FailedUrl] = []
    for url in dict.fromkeys(urls):
        try:
            document_ids.setdefault(ingest(url).document.document_id, None)
        except IngestError as exc:
            failed.append(FailedUrl(url=url, code=exc.code, stage=exc.stage, message=exc.message))
    return IngestedCandidates(document_ids=list(document_ids), failed=failed)


def failure_warnings(failed: Iterable[FailedUrl]) -> list[str]:
    return sorted(f"Could not read {item.url} ({item.code}): {item.message}" for item in failed)
