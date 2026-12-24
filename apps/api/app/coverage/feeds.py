from __future__ import annotations

import html
import math
import os
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial
from threading import RLock
from xml.etree import ElementTree

from .similarity import join_digit_groups, split_words

FEEDS_ENV_VAR = "LUMEN_NEWS_FEEDS"
FEEDS_SERVICE = "Public news feeds"
FEED_URLS = tuple(
    """
    https://feeds.bbci.co.uk/news/rss.xml
    https://feeds.bbci.co.uk/news/world/rss.xml
    https://feeds.bbci.co.uk/news/business/rss.xml
    https://feeds.bbci.co.uk/news/politics/rss.xml
    https://feeds.bbci.co.uk/news/technology/rss.xml
    https://feeds.bbci.co.uk/news/science_and_environment/rss.xml
    https://feeds.bbci.co.uk/news/health/rss.xml
    https://www.theguardian.com/world/rss
    https://www.theguardian.com/us-news/rss
    https://www.theguardian.com/uk-news/rss
    https://www.theguardian.com/uk/business/rss
    https://abcnews.com/abcnews/topstories
    https://abcnews.com/abcnews/internationalheadlines
    https://abcnews.com/abcnews/politicsheadlines
    https://www.cbsnews.com/latest/rss/main
    https://www.cbsnews.com/latest/rss/world
    https://feeds.nbcnews.com/nbcnews/public/news
    https://feeds.npr.org/1001/rss.xml
    https://feeds.npr.org/1004/rss.xml
    https://feeds.npr.org/1014/rss.xml
    https://www.pbs.org/newshour/feeds/rss/headlines
    https://www.latimes.com/world-nation/rss2.0.xml
    https://rss.politico.com/politics-news.xml
    https://thehill.com/feed/?feed=partnerfeed-news-feed&format=rss
    https://moxie.foxnews.com/google-publisher/world.xml
    https://moxie.foxnews.com/google-publisher/politics.xml
    https://globalnews.ca/world/feed/
    https://www.cnbc.com/id/100003114/device/rss/rss.html
    https://www.cnbc.com/id/100727362/device/rss/rss.html
    https://rss.dw.com/rdf/rss-en-all
    https://www.france24.com/en/rss
    https://feeds.skynews.com/feeds/rss/world.xml
    https://www.euronews.com/rss
    https://www.independent.co.uk/news/world/rss
    https://www.irishtimes.com/arc/outboundfeeds/rss/
    https://www.rte.ie/feeds/rss/?index=/news/
    https://news.un.org/feed/subscribe/en/news/all/rss.xml
    https://www.africanews.com/feed/rss
    https://www.thehindu.com/news/international/feeder/default.rss
    https://www.straitstimes.com/news/world/rss.xml
    https://www.straitstimes.com/news/singapore/rss.xml
    https://www.scmp.com/rss/91/feed/
    https://www.japantimes.co.jp/feed/
    https://www.koreaherald.com/rss/newsAll
    https://www.abc.net.au/news/feed/51120/rss.xml
    """.split()
)
FEED_TTL_SECONDS = 600.0
FEED_WAIT_SECONDS = 8.0
MAX_FEEDS_AT_ONCE = 12
MAX_ITEMS_PER_FEED = 150
MAX_SUMMARY_CHARS = 1000
MAX_URL_CHARS = 2048
MIN_TERMS_MATCHED = 2
MIN_WEIGHT_MATCHED = 0.45
WIRE_BYLINE = re.compile(
    r"(?i:\b(?:Associated Press|Reuters|Agence France[- ]Presse)\b(?:\s+(?:writers?|staff|reporters?))?(?:\s+in\s+.{1,60})?$)"
    r"|(?:^|\s|[,/|(])(?:AP|AFP)\)?$"
)

_MARKUP = re.compile(r"<[^>]*>")
_VERB_SUFFIXES = ("ing", "ed")


@dataclass(frozen=True)
class FeedItem:
    url: str
    terms: frozenset[str]
    wire: bool = False


@dataclass(frozen=True)
class FeedIndex:
    items: tuple[FeedItem, ...]
    term_counts: Counter[str]
    read: int
    unread: int


_cache: dict[str, tuple[float, tuple[FeedItem, ...]]] = {}
_inflight: dict[str, Future[tuple[FeedItem, ...]]] = {}
_lock = RLock()
_pool = ThreadPoolExecutor(MAX_FEEDS_AT_ONCE, thread_name_prefix="lumen-feeds")


def feeds_enabled() -> bool:
    return (os.environ.get(FEEDS_ENV_VAR) or "").strip().lower() not in ("off", "0", "false", "no")


def clear_feed_cache() -> None:
    with _lock:
        _cache.clear()
        _inflight.clear()


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in _VERB_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


def _words(text: str) -> frozenset[str]:
    return frozenset(stem(word.value) for word in split_words(join_digit_groups(text)))


def feed_items(root: ElementTree.Element) -> tuple[FeedItem, ...]:
    items: list[FeedItem] = []
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "item":
            continue
        fields: dict[str, str] = {}
        for child in element:
            fields.setdefault(child.tag.rsplit("}", 1)[-1], (child.text or "").strip())
        url = fields.get("link", "")
        summary = _MARKUP.sub(" ", html.unescape(fields.get("description", "")))[:MAX_SUMMARY_CHARS]
        terms = _words(f"{fields.get('title', '')} {summary}")
        if url.startswith(("http://", "https://")) and len(url) <= MAX_URL_CHARS and url.isprintable() and terms:
            byline = fields.get("creator") or fields.get("author") or ""
            items.append(FeedItem(url, terms, bool(WIRE_BYLINE.search(byline))))
        if len(items) >= MAX_ITEMS_PER_FEED:
            break
    return tuple(items)


def _finished(url: str, future: Future[tuple[FeedItem, ...]]) -> None:
    with _lock:
        if _inflight.get(url) is future:
            del _inflight[url]
        if not future.cancelled() and future.exception() is None:
            _cache[url] = (time.monotonic() + FEED_TTL_SECONDS, future.result())


def load_index(read: Callable[[str], tuple[FeedItem, ...]], urls: Iterable[str] = FEED_URLS) -> FeedIndex:
    listed = list(urls)
    fresh: dict[str, tuple[FeedItem, ...]] = {}
    pending: dict[Future[tuple[FeedItem, ...]], str] = {}
    with _lock:
        now = time.monotonic()
        for url in listed:
            entry = _cache.get(url)
            if entry and entry[0] > now:
                fresh[url] = entry[1]
                continue
            future = _inflight.get(url)
            if future is None:
                future = _inflight[url] = _pool.submit(read, url)
                future.add_done_callback(partial(_finished, url))
            pending[future] = url
    done, _ = wait(pending, timeout=FEED_WAIT_SECONDS)
    for future in done:
        if future.exception() is None:
            fresh[pending[future]] = future.result()
    unique: dict[str, FeedItem] = {}
    for url in listed:
        for item in fresh.get(url, ()):
            unique.setdefault(item.url, item)
    items = tuple(unique.values())
    counts = Counter(term for item in items for term in item.terms)
    return FeedIndex(items, counts, read=len(fresh), unread=len(listed) - len(fresh))


def match(index: FeedIndex, query: str, limit: int) -> list[str]:
    wanted = _words(query)
    if len(wanted) < MIN_TERMS_MATCHED:
        return []
    total = len(index.items)
    weights = {
        term: math.log((total + 1) / (index.term_counts[term] + 1)) + 1 for term in wanted if index.term_counts[term]
    }
    needed = MIN_WEIGHT_MATCHED * sum(weights.values())
    scored = []
    for position, item in enumerate(index.items):
        shared = weights.keys() & item.terms
        score = sum(weights[term] for term in shared)
        if len(shared) >= MIN_TERMS_MATCHED and score >= needed:
            scored.append((-score, position, item.url))
    return [url for _, _, url in sorted(scored)[:limit]]
