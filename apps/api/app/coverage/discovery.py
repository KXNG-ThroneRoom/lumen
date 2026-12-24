from __future__ import annotations

import base64
import binascii
import json
import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import chain, zip_longest
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree
from xml.parsers import expat

import httpx

from ..claims.grounding import FUNCTION_WORDS
from ..fetch import USER_AGENT, FetchError, FetchResult
from ..ingest import IngestError, UrlIngestResponse
from . import feeds
from .documents import url_host, url_key
from .similarity import join_digit_groups, split_words
from .types import ClaimSearch, DiscoveryService, FailedUrl

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"
SEARCH_URL_ENV_VAR = "LUMEN_SEARCH_URL"
SEARCH_PATH = "/v2/search"
SEARCH_SERVICE = "Self-hosted Firecrawl"
DEFAULT_MAX_CANDIDATES = 10
MAX_CANDIDATES = 10
MAX_QUERY_TERMS = 6
MAX_CLAIM_QUERIES = 6
MAX_SEARCHES_AT_ONCE = 4
MAX_FETCHES_AT_ONCE = 6
MAX_REPEATED_TERMS = 0.6
RANK_OFFSET = 3
CLAIM_QUERY_WEIGHT = 0.6
REPEATED_PUBLISHER_WEIGHT = 0.5
SEARCH_RESULTS = 25
SELF_HOSTED_RESULTS = 10
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_URL_CHARS = 2048

WIRE_SITES = ("reuters.com", "apnews.com", "afp.com")
_WIRE_FILTER = f"({' OR '.join(f'site:{site}' for site in WIRE_SITES)})"
_WIRE_COPY_PATH = re.compile(r"/wire-?story/", re.I)
_NOT_ARTICLE_HOSTS = frozenset(
    "youtube.com youtu.be facebook.com x.com twitter.com instagram.com tiktok.com reddit.com linkedin.com threads.net "
    "threads.com bsky.app truthsocial.com wikipedia.org".split()
)
_EMBEDDED_URL = re.compile(rb"https?://[\x21-\x7e]+")


_fetch_pool = ThreadPoolExecutor(max_workers=MAX_FETCHES_AT_ONCE, thread_name_prefix="lumen-discovery")


class DiscoveryError(Exception):
    pass


@dataclass(frozen=True)
class SearchPlan:
    query: str
    claims: list[ClaimSearch]

    @property
    def queries(self) -> list[str]:
        return list(dict.fromkeys(filter(None, (self.query, *(item.query for item in self.claims)))))


@dataclass(frozen=True)
class DiscoveryResult:
    query: str
    queries: list[str]
    urls: list[str]
    warnings: list[str]
    services: list[DiscoveryService]


@dataclass(frozen=True)
class IngestedCandidates:
    document_ids: list[str]
    failed: list[FailedUrl]


def _search_terms(source: str) -> dict[str, bool]:
    terms: dict[str, bool] = {}
    source = join_digit_groups(source)
    for word in split_words(source):
        if len(word.value) >= 3 and word.value.isalnum() and word.value not in FUNCTION_WORDS:
            first = source[word.start]
            terms[word.value] = terms.get(word.value, False) or first.isupper() or first.isdigit()
    return terms


def build_query(title: str | None, claims: Iterable[str] = ()) -> str:
    for source in (title, *claims):
        terms = _search_terms(source or "")
        if len(terms) >= 2:
            return " ".join(list(terms)[:MAX_QUERY_TERMS])
    return ""


def _claim_query(claim: str) -> str:
    terms = _search_terms(claim)
    if len(terms) < 2:
        return ""
    chosen = set(sorted(terms, key=lambda term: not terms[term])[:MAX_QUERY_TERMS])
    return " ".join(term for term in terms if term in chosen)


def plan_searches(title: str | None, claims: Iterable[tuple[str, str]] = ()) -> SearchPlan:
    listed = list(claims)
    query = build_query(title, [text for _, text in listed])
    asked = [set(query.split())] if query else []
    chosen: list[ClaimSearch] = []
    for claim_id, text in listed:
        if len(chosen) >= MAX_CLAIM_QUERIES:
            break
        found = _claim_query(text)
        terms = set(found.split())
        if found and all(len(terms & earlier) < MAX_REPEATED_TERMS * len(terms) for earlier in asked):
            asked.append(terms)
            chosen.append(ClaimSearch(claim_id=claim_id, query=found))
    return SearchPlan(query, chosen)


def configured_search_url() -> str | None:
    value = (os.environ.get(SEARCH_URL_ENV_VAR) or "").strip().rstrip("/")
    if not value:
        return None
    try:
        parts = urlsplit(value)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and (parts.port is None or parts.port > 0)
        extra = parts.username is not None or parts.password is not None or bool(parts.query or parts.fragment)
    except ValueError:
        valid, extra = False, False
    if not valid or extra or not value.isprintable():
        raise DiscoveryError(
            f"is not set up correctly: {SEARCH_URL_ENV_VAR} must be an http or https address without a login, a query "
            "string or a fragment"
        )
    return value


def _read(client: httpx.Client, method: str, url: str, **details: Any) -> bytes:
    body = bytearray()
    try:
        with client.stream(method, url, follow_redirects=False, **details) as response:
            if response.status_code != 200:
                raise DiscoveryError(f"answered with status {response.status_code}")
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise DiscoveryError("sent a response that is too large")
    except httpx.HTTPError as exc:
        raise DiscoveryError(f"could not be reached ({type(exc).__name__})") from None
    return bytes(body)


def _read_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8", errors="replace"), strict=False)
    except (ValueError, RecursionError):
        raise DiscoveryError("sent a response that is not valid JSON") from None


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
    payload = _read_json(_read(client, "GET", GDELT_URL, params=params))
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
    root = parse_feed(_read(client, "GET", GOOGLE_NEWS_URL, params=params))
    links = [(item.findtext("link") or "").strip() for item in root.iterfind("./channel/item")][:SEARCH_RESULTS]
    urls = [publisher_url(link) for link in links if link]
    return [url for url in urls if url and _usable(url)], sum(url is None for url in urls)


def _search_self_hosted(client: httpx.Client, address: str, query: str) -> tuple[list[str], int]:
    request = {"query": query, "limit": SELF_HOSTED_RESULTS, "sources": [{"type": "news"}, {"type": "web"}]}
    payload = _read_json(_read(client, "POST", address, json=request))
    data = payload.get("data") if isinstance(payload, dict) and payload.get("success") is not False else None
    if not isinstance(data, dict):
        raise DiscoveryError("sent a response in an unexpected format")
    groups = []
    for source in ("news", "web"):
        items = data.get(source) or []
        if not isinstance(items, list):
            raise DiscoveryError("sent a response in an unexpected format")
        groups.append([item["url"] for item in items if isinstance(item, dict) and isinstance(item.get("url"), str)])
    urls = [url for url in chain.from_iterable(zip_longest(*groups)) if url and _usable(url)]
    return list(dict.fromkeys(urls))[:SEARCH_RESULTS], 0


@dataclass(frozen=True)
class _Service:
    name: str
    address: str
    search: Callable[[httpx.Client, str], tuple[list[str], int]]


_PUBLIC_SERVICES = (
    _Service("GDELT", GDELT_URL, _search_gdelt),
    _Service("Google News", GOOGLE_NEWS_URL, _search_google_news),
)


def _self_hosted(base_url: str) -> _Service:
    address = base_url + SEARCH_PATH
    return _Service(SEARCH_SERVICE, address, lambda client, query: _search_self_hosted(client, address, query))


def _ask_feeds(client: httpx.Client, queries: list[tuple[str, float]]) -> _Answer:
    def read(url: str) -> tuple[feeds.FeedItem, ...]:
        return feeds.feed_items(parse_feed(_read(client, "GET", url)))

    index = feeds.load_index(read)
    results = [RankedList(feeds.match(index, query, SEARCH_RESULTS), weight) for query, weight in queries]
    total = index.read + index.unread
    warnings = (
        [f"{index.unread} of {total} news feeds could not be read, so some coverage may be missing."]
        if index.unread
        else []
    )
    record = DiscoveryService(
        name=feeds.FEEDS_SERVICE,
        host=f"{total} publisher feeds",
        outcome="answered" if index.read else "failed",
        returned_urls=list(dict.fromkeys(chain.from_iterable(item.urls for item in results))),
        hidden_links=0,
    )
    return _Answer(record, results, warnings)


def default_client() -> httpx.Client:
    return httpx.Client(timeout=10.0, trust_env=False, follow_redirects=False, headers={"User-Agent": USER_AGENT})


@dataclass(frozen=True)
class RankedList:
    urls: list[str]
    weight: float


@dataclass(frozen=True)
class _Answer:
    record: DiscoveryService
    results: list[RankedList]
    warnings: list[str]


def _ask(service: _Service, client: httpx.Client, queries: list[tuple[str, float]]) -> _Answer:
    def ask(item: tuple[str, float]) -> tuple[RankedList, int] | DiscoveryError:
        try:
            urls, unreadable = service.search(client, item[0])
        except DiscoveryError as exc:
            return exc
        return RankedList(urls, item[1]), unreadable

    outcomes = [ask(queries[0])]
    if len(queries) > 1 and not isinstance(outcomes[0], DiscoveryError):
        with ThreadPoolExecutor(MAX_SEARCHES_AT_ONCE) as pool:
            outcomes.extend(pool.map(ask, queries[1:]))
    answered = [item for item in outcomes if not isinstance(item, DiscoveryError)]
    problems = [item for item in outcomes if isinstance(item, DiscoveryError)]
    warnings = [
        f"{service.name} search failed: the service {problem}. Coverage found this way is missing."
        for problem in dict.fromkeys(map(str, problems))
    ]
    hidden = sum(unreadable for _, unreadable in answered)
    if hidden:
        warnings.append(
            f"{service.name} returned {hidden} links that do not reveal the publisher's address. They were not opened."
        )
    results = [ranked for ranked, _ in answered]
    record = DiscoveryService(
        name=service.name,
        host=urlsplit(service.address).netloc,
        outcome="answered" if answered else "failed",
        sent_queries=[query for query, _ in queries[: len(outcomes)]],
        returned_urls=list(dict.fromkeys(chain.from_iterable(item.urls for item in results))),
        hidden_links=hidden,
    )
    return _Answer(record, results, warnings)


def _is_article_address(url: str) -> bool:
    host = url_host(url) or ""
    return not any(host == item or host.endswith(f".{item}") for item in _NOT_ARTICLE_HOSTS)


def _is_wire(url: str) -> bool:
    host = url_host(url) or ""
    return any(host == site or host.endswith(f".{site}") for site in WIRE_SITES) or bool(
        _WIRE_COPY_PATH.search(urlsplit(url).path)
    )


def rank_candidates(results: Iterable[RankedList], exclude: Iterable[str]) -> list[str]:
    known = list(exclude)
    seen = {key for key in map(url_key, known) if key}
    used = Counter({host: 1 for host in map(url_host, known) if host})
    scores: dict[str, float] = defaultdict(float)
    addresses: dict[str, str] = {}
    for result in results:
        usable: dict[str, str] = {}
        for url in result.urls:
            key = url_key(url)
            if key is not None and key not in seen and _is_article_address(url):
                usable.setdefault(key, url)
        for position, (key, url) in enumerate(usable.items()):
            scores[key] += result.weight / (RANK_OFFSET + position)
            addresses.setdefault(key, url)
    ranked: list[str] = []
    while scores:
        best = max(scores, key=lambda key: scores[key] * REPEATED_PUBLISHER_WEIGHT ** used[url_host(addresses[key]) or ""])
        del scores[best]
        ranked.append(addresses[best])
        used[url_host(addresses[best]) or ""] += 1
    first: dict[str, str] = {}
    for url in ranked:
        if _is_wire(url):
            first.setdefault(url_host(url) or "", url)
    return list(dict.fromkeys((*first.values(), *ranked)))


def discover_urls(
    query: str,
    *,
    client: httpx.Client,
    exclude: Iterable[str] = (),
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    extra_queries: Iterable[str] = (),
) -> DiscoveryResult:
    if not 1 <= max_candidates <= MAX_CANDIDATES:
        raise ValueError(f"max_candidates must be between 1 and {MAX_CANDIDATES}")
    if not query:
        return DiscoveryResult(
            query="",
            queries=[],
            urls=[],
            warnings=["Related coverage was not searched: the document has no title or claims to search for."],
            services=[],
        )
    queries = list(dict.fromkeys((query, *extra_queries)))[: MAX_CLAIM_QUERIES + 1]
    warnings: list[str] = []
    try:
        search_url = configured_search_url()
    except DiscoveryError as exc:
        search_url = None
        warnings.append(f"{SEARCH_SERVICE} was not used: it {exc}.")

    def ask_public() -> list[_Answer]:
        return [_ask(service, client, [(query, 1.0)]) for service in _PUBLIC_SERVICES]

    claim_queries = [(item, CLAIM_QUERY_WEIGHT) for item in queries[1:]]
    with ThreadPoolExecutor(2) as pool:
        public = pool.submit(ask_public)
        local = pool.submit(_ask_feeds, client, [(query, 1.0), *claim_queries]) if feeds.feeds_enabled() else None
        own = []
        if search_url:
            wanted = [(query, 1.0), (f"{query} {_WIRE_FILTER}", 1.0), *claim_queries]
            own = [_ask(_self_hosted(search_url), client, wanted)]
        answers = [*own, *public.result(), *([local.result()] if local else [])]
    if own:
        warnings.append(
            f"Search words were sent to the search server at {own[0].record.host}, which may pass them on to outside "
            "search engines."
        )
    services = [answer.record for answer in answers]
    results = [item for answer in answers for item in answer.results]
    warnings.extend(chain.from_iterable(answer.warnings for answer in answers))
    chosen = rank_candidates(results, exclude)[:max_candidates]
    if not chosen:
        warnings.append(
            "The search for related coverage found no articles that could be opened."
            if any(service.outcome == "answered" for service in services)
            else "No search service answered, so related coverage could not be looked for. Other coverage may exist."
        )
    return DiscoveryResult(query=query, queries=queries, urls=chosen, warnings=warnings, services=services)


def read_together(urls: Iterable[str], read: Callable[[str], FetchResult | FetchError]) -> dict[str, FetchResult | FetchError]:
    publishers: dict[str, list[str]] = defaultdict(list)
    for url in dict.fromkeys(urls):
        publishers[url_host(url) or url].append(url)
    pages: dict[str, FetchResult | FetchError] = {}
    for group in _fetch_pool.map(lambda group: {url: read(url) for url in group}, publishers.values()):
        pages.update(group)
    return pages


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
