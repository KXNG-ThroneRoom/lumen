from __future__ import annotations

import time

import httpx
import pytest

from app.coverage import feeds
from app.coverage.discovery import discover_urls, parse_feed

QUERY = "seawall fails salt point"
FIRST = "https://feeds.bbci.co.uk/news/rss.xml"


def rss(*items: tuple[str, str, str]) -> str:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link><description>{summary}</description></item>"
        for title, link, summary in items
    )
    return f"<rss><channel>{body}</channel></rss>"


@pytest.fixture()
def feeds_on(monkeypatch):
    monkeypatch.delenv(feeds.FEEDS_ENV_VAR, raising=False)
    monkeypatch.delenv("LUMEN_SEARCH_URL", raising=False)


def client(answer, seen=None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(429)
        if request.url.host == "news.google.com":
            return httpx.Response(200, text="<rss><channel/></rss>")
        if seen is not None:
            seen.append(request)
        return answer(str(request.url))

    return httpx.Client(transport=httpx.MockTransport(handler))


def one_feed(*items):
    return lambda url: httpx.Response(200, text=rss(*items) if url == FIRST else rss())


def test_feeds_find_matching_articles_without_sending_the_words_anywhere(feeds_on):
    seen: list[httpx.Request] = []
    answer = one_feed(
        ("Seawall failed at Salt Point", "https://a.example.com/wall", "Crews arrived."),
        ("Chess final ends in a draw", "https://b.example.com/chess", "A long game."),
        ("Point of view: salt in cooking", "https://c.example.com/salt", "Recipes."),
    )
    with client(answer, seen) as active:
        found = discover_urls(QUERY, client=active)

    assert found.urls == ["https://a.example.com/wall"]
    record = found.services[-1]
    assert (record.name, record.outcome, record.sent_queries) == (feeds.FEEDS_SERVICE, "answered", [])
    assert sorted(str(item.url) for item in seen) == sorted(feeds.FEED_URLS)
    assert not any("seawall" in str(item.url) or item.content for item in seen)


def test_feeds_are_read_once_until_they_go_stale(feeds_on, monkeypatch):
    seen: list[httpx.Request] = []
    with client(one_feed(("Seawall fails at Salt Point", "https://a.example.com/wall", "")), seen) as active:
        discover_urls(QUERY, client=active)
        discover_urls(QUERY, client=active)
        assert len(seen) == len(feeds.FEED_URLS)
        later = time.monotonic() + feeds.FEED_TTL_SECONDS + 1
        monkeypatch.setattr(feeds.time, "monotonic", lambda: later)
        discover_urls(QUERY, client=active)

    assert len(seen) == 2 * len(feeds.FEED_URLS)


def test_a_feed_that_fails_is_counted_and_the_others_still_answer(feeds_on):
    def answer(url: str) -> httpx.Response:
        if url == FIRST:
            return httpx.Response(200, text=rss(("Seawall fails at Salt Point", "https://a.example.com/wall", "")))
        if url.endswith("world/rss"):
            return httpx.Response(302, headers={"location": "http://169.254.169.254/"})
        return httpx.Response(200, text=rss())

    seen: list[httpx.Request] = []
    with client(answer, seen) as active:
        found = discover_urls(QUERY, client=active)

    broken = sum(url.endswith("world/rss") for url in feeds.FEED_URLS)
    assert found.urls == ["https://a.example.com/wall"]
    assert any(item.startswith(f"{broken} of {len(feeds.FEED_URLS)} news feeds") for item in found.warnings)
    assert not any(item.url.host == "169.254.169.254" for item in seen)


def test_every_feed_failing_is_recorded_as_no_answer(feeds_on):
    with client(lambda url: httpx.Response(503)) as active:
        found = discover_urls(QUERY, client=active)

    assert found.services[-1].outcome == "failed"
    assert not found.urls


def test_feeds_can_be_turned_off(monkeypatch):
    seen: list[httpx.Request] = []
    with client(lambda url: httpx.Response(503), seen) as active:
        found = discover_urls(QUERY, client=active)

    assert not seen
    assert feeds.FEEDS_SERVICE not in [item.name for item in found.services]


def test_entries_without_a_web_address_or_words_are_skipped():
    root = parse_feed(
        rss(("", "https://a.example.com/empty", ""), ("Seawall", "javascript:alert(1)", ""), ("Seawall", "/relative", ""),
            ("Seawall &amp;amp; harbour", "https://a.example.com/ok", "&lt;p>Salt Point&lt;/p>")).encode()
    )

    (item,) = feeds.feed_items(root)
    assert item.url == "https://a.example.com/ok"
    assert {"seawall", "harbour", "salt", "point"} <= item.terms
    assert "p" not in item.terms


def test_a_slow_feed_does_not_hold_up_the_search(monkeypatch):
    monkeypatch.setattr(feeds, "FEED_WAIT_SECONDS", 0.2)

    def read(url: str):
        if url == "slow":
            time.sleep(1.5)
        return (feeds.FeedItem(f"https://{url}.example.com/", frozenset({"seawall", "salt"})),)

    started = time.monotonic()
    index = feeds.load_index(read, ["slow", "quick"])

    assert time.monotonic() - started < 1.2
    assert (index.read, index.unread) == (1, 1)
    assert feeds.match(index, "seawall salt", 5) == ["https://quick.example.com/"]


def one_item(*words: str) -> feeds.FeedIndex:
    item = feeds.FeedItem("https://a.example.com/", frozenset(feeds.stem(word) for word in words))
    return feeds.FeedIndex((item,), feeds.Counter(item.terms), read=1, unread=0)


@pytest.mark.parametrize(
    "forms",
    [("state", "states"), ("fire", "fires", "fired"), ("rate", "rates"), ("business", "businesses"),
     ("raise", "raises", "raised", "raising"), ("kill", "kills", "killed", "killings"), ("policy", "policies")],
)
def test_word_forms_share_one_stem(forms):
    assert len({feeds.stem(word) for word in forms}) == 1


def test_a_word_no_feed_uses_does_not_hide_a_match():
    index = one_item("seawall", "salt")

    assert feeds.match(index, "seawall salt zzyone zzytwo", 5) == ["https://a.example.com/"]
    assert feeds.match(index, "seawall zzyone zzytwo", 5) == []


def test_a_feed_that_answers_late_is_kept_for_the_next_search(monkeypatch):
    monkeypatch.setattr(feeds, "FEED_WAIT_SECONDS", 0.05)
    reads: list[str] = []

    def read(url: str):
        reads.append(url)
        time.sleep(0.3)
        return (feeds.FeedItem(f"https://{url}.example.com/", frozenset({"seawall"})),)

    assert feeds.load_index(read, ["late"]).read == 0
    assert feeds.load_index(read, ["late"]).read == 0
    time.sleep(0.5)
    assert feeds.load_index(read, ["late"]).read == 1
    assert reads == ["late"]


@pytest.mark.parametrize("written", ["11,000", "11000"])
def test_a_grouped_number_matches_however_it_is_written(written):
    root = parse_feed(
        f"<rss><channel><item><title>Nearly {written} Indians face removal</title>"
        "<link>https://a.example.com/</link></item></channel></rss>".encode()
    )
    index = feeds.load_index(lambda url: feeds.feed_items(root), ["https://a.example.com/feed"])

    assert feeds.match(index, "11000 removal", 5) == ["https://a.example.com/"]
    assert feeds.match(index, "000 removal", 5) == []
