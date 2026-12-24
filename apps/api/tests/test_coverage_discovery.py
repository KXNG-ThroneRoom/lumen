from __future__ import annotations

import json
import threading

import httpx
import pytest

from app.coverage import analyze_coverage
from app.coverage.analyze import ENOUGH_RELATED
from app.coverage.similarity import join_digit_groups
from app.coverage.discovery import MAX_CLAIM_QUERIES, SEARCH_URL_ENV_VAR, discover_urls, plan_searches, read_together
from app.fetch import FetchError, clear_robots_cache
from app.storage import Store
from test_coverage_independence import (
    INDEPENDENT,
    OFF_TOPIC_PAGE,
    RELATED_PAGE,
    add,
    fetch,
    page,
    resolver,
    web,
)

SEARCH_URL = "http://localhost:3002"
TITLE = "Seawall fails at Salt Point"
QUERY = "seawall fails salt point"
WIRE_QUERY = f"{QUERY} (site:reuters.com OR site:apnews.com OR site:afp.com)"
PAGE_TEXT = "PAGE TEXT FROM THE SEARCH ENGINE"


@pytest.fixture()
def store(tmp_path):
    clear_robots_cache()
    with Store(tmp_path / "data") as opened:
        yield opened
    clear_robots_cache()


@pytest.fixture()
def search_url(monkeypatch):
    monkeypatch.setenv(SEARCH_URL_ENV_VAR, SEARCH_URL)


def search(answers, seen=None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(429)
        if request.url.host == "news.google.com":
            return httpx.Response(200, text="<rss><channel/></rss>")
        assert str(request.url) == f"{SEARCH_URL}/v2/search"
        found = answers(json.loads(request.content)["query"]) if callable(answers) else answers
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json={"success": True, "data": found})

    return httpx.Client(transport=httpx.MockTransport(handler))


def hits(*urls: str) -> dict[str, list[dict[str, str]]]:
    return {"web": [{"url": url, "title": "t", "description": "d", "markdown": PAGE_TEXT} for url in urls]}


def discover(store, subject, client, pages, requested=None, **options):
    with client as active:
        return analyze_coverage(
            subject, [], store, discover=True, discovery_client=active, fetch_transport=web(pages, requested),
            fetch_resolver=resolver, **options,
        )


def retold(index: int) -> str:
    return (
        f"Report number {index} from Brindle Harbor. Ines Valmont, Dag Ferreira and Tidewell Lines disagree about Salt "
        f"Point, where the seawall broke. " + " ".join(f"detail{index}x{item}" for item in range(60))
    )


def test_self_hosted_search_is_off_unless_the_operator_names_an_address(monkeypatch):
    monkeypatch.delenv(SEARCH_URL_ENV_VAR, raising=False)
    seen: list[httpx.Request] = []
    with search(hits(), seen) as active:
        found = discover_urls(QUERY, client=active)

    assert [item.url.host for item in seen] == ["api.gdeltproject.org", "news.google.com"]
    assert [item.name for item in found.services] == ["GDELT", "Google News"]


def test_only_search_words_are_sent_and_no_credentials(search_url):
    seen: list[httpx.Request] = []
    with search(hits("https://a.example.com/1"), seen) as active:
        found = discover_urls(QUERY, client=active, extra_queries=["valmont budget request"])

    asked = [item for item in seen if item.url.host == "localhost"]
    sent = [QUERY, WIRE_QUERY, "valmont budget request"]
    assert sorted((json.loads(item.content) for item in asked), key=lambda item: sent.index(item["query"])) == [
        {"query": query, "limit": 10, "sources": [{"type": "news"}, {"type": "web"}]} for query in sent
    ]
    assert not any("authorization" in item.headers for item in asked)
    assert [(item.host, item.outcome, item.sent_queries) for item in found.services] == [
        ("localhost:3002", "answered", sent),
        ("api.gdeltproject.org", "failed", [QUERY]),
        ("news.google.com", "answered", [QUERY]),
    ]
    assert any("may pass them on to outside search engines" in item for item in found.warnings)


@pytest.mark.parametrize(
    "value",
    ["localhost:3002", "ftp://localhost", "http://user:hunter2@localhost:3002", "http://localhost:3002/?key=hunter2",
     "http://localhost:99999", "http://", "http://localhost:3002/#x"],
)
def test_a_bad_search_address_is_never_contacted_or_repeated(monkeypatch, value):
    monkeypatch.setenv(SEARCH_URL_ENV_VAR, value)
    seen: list[httpx.Request] = []
    with search(hits(), seen) as active:
        found = discover_urls(QUERY, client=active)

    assert [item.url.host for item in seen] == ["api.gdeltproject.org", "news.google.com"]
    assert any(SEARCH_URL_ENV_VAR in item for item in found.warnings)
    assert not any("hunter2" in item for item in found.warnings)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(429, json={"success": False, "error": "SECRET LINK"}),
        httpx.Response(200, json={"success": False, "error": "SECRET LINK"}),
        httpx.Response(200, json=["SECRET LINK"]),
        httpx.Response(200, json={"success": True, "data": {"web": "SECRET LINK"}}),
        httpx.Response(200, text="[" * 200_000),
        httpx.Response(302, headers={"location": "https://elsewhere.example.com/"}),
    ],
)
def test_a_failing_search_server_is_recorded_and_asked_once(search_url, answer):
    seen: list[httpx.Request] = []
    with search(lambda query: answer, seen) as active:
        found = discover_urls(QUERY, client=active, extra_queries=["valmont budget request"])

    assert sum(item.url.host == "localhost" for item in seen) == 1
    assert not any(item.url.host == "elsewhere.example.com" for item in seen)
    assert (found.services[0].outcome, found.services[0].sent_queries) == ("failed", [QUERY])
    assert any(item.startswith("Self-hosted Firecrawl search failed") for item in found.warnings)
    assert not any("SECRET LINK" in item for item in found.warnings)


def test_silence_from_every_service_is_not_reported_as_an_empty_search(search_url):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as active:
        silent = discover_urls(QUERY, client=active)
    with search(lambda query: hits()) as active:
        empty = discover_urls(QUERY, client=active)

    assert {item.outcome for item in silent.services} == {"failed"}
    assert any(item.startswith("No search service answered") for item in silent.warnings)
    assert not any("found no articles" in item for item in silent.warnings)
    assert any("found no articles" in item for item in empty.warnings)
    assert not any(item.startswith("No search service answered") for item in empty.warnings)


def test_distinct_publishers_come_first_and_non_articles_are_dropped(search_url):
    answer = {
        "news": [{"url": "https://www.one.example.com/a"}, {"url": "https://one.example.com/b"}],
        "web": [
            {"url": "https://two.example.com/"}, {"url": "https://www.youtube.com/watch?v=1"},
            {"url": "https://en.wikipedia.org/wiki/Seawall"}, {"url": "https://own.example.com/other"},
            {"url": "https://own.example.com/story?utm_source=x"}, {"url": "https://two.example.com/c"}, {"title": "none"}, "x",
        ],
    }
    with search(answer) as active:
        found = discover_urls(QUERY, client=active, exclude=["https://own.example.com/story"])

    assert found.urls == [
        "https://www.one.example.com/a", "https://two.example.com/c", "https://one.example.com/b", "https://own.example.com/other",
    ]


def test_title_results_outrank_later_claim_results(search_url):
    answers = {
        QUERY: hits("https://one.example.com/a", "https://two.example.com/b", "https://one.example.com/c"),
        "valmont budget request": hits("https://odd.example.com/x", "https://two.example.com/b", "https://odd2.example.com/y"),
    }
    with search(lambda query: answers.get(query, hits())) as active:
        found = discover_urls(QUERY, client=active, extra_queries=["valmont budget request"])

    assert found.urls == [
        "https://two.example.com/b", "https://one.example.com/a", "https://odd.example.com/x",
        "https://odd2.example.com/y", "https://one.example.com/c",
    ]


def test_a_report_with_few_names_counts_when_most_longer_words_match(store, search_url):
    first = (
        "A runaway delivery lorry crashed through barriers beside the Westbrook market on Thursday, injuring twelve "
        "shoppers. Firefighters freed the trapped driver while paramedics treated casualties outside a nearby bakery. "
        "Police closed several streets and asked witnesses to share photographs. Investigators believe the brakes "
        "failed on the steep hill above the square. Traders swept broken glass and promised to reopen before Christmas. "
        "The Harlow family runs the bakery."
    )
    second = (
        "Twelve shoppers were injured when a delivery lorry crashed into the Westbrook market, police said. Paramedics "
        "treated casualties beside the bakery and firefighters freed the driver, who was trapped. Several streets were "
        "closed. Witnesses described broken glass across the square after the brakes failed on the steep hill. "
        "Investigators want photographs from witnesses. Mr Harlow, a baker, handed out blankets and hot tea. "
        "Officials will inspect the lorry and its brakes next week, and the market hopes to welcome shoppers again soon "
        "after a cleaning crew has finished its work on the square and the damaged barriers are replaced."
    )
    subject = add(store, first, title="Lorry crashes through Westbrook market")

    report = discover(store, subject, search(hits("https://b.example.com/x")), {"b.example.com/x": page("Market crash", second)})

    assert report.total_articles == 2
    assert not any("may cover a different event" in item for item in report.warnings)


def test_each_different_claim_gets_its_own_search_up_to_a_cap():
    claims = [
        ("c1", "The seawall at Salt Point fails."),
        ("c2", "the city had asked twice for repair money, Mayor Ines Valmont told Calder Hall residents"),
        ("c3", "Tidewell Lines pumped water from 400 basements."),
    ]
    plan = plan_searches(TITLE, claims)
    many = plan_searches(TITLE, [(f"c{index}", f"alpha{index} beta{index} gamma{index}") for index in range(20)])

    assert plan.query == QUERY
    assert [(item.claim_id, item.query) for item in plan.claims] == [
        ("c2", "city mayor ines valmont calder hall"), ("c3", "tidewell lines pumped water 400 basements"),
    ]
    assert len(many.claims) == MAX_CLAIM_QUERIES
    assert plan_searches(None, []).queries == []


def test_claim_searches_are_recorded_with_their_claims_and_opinions_are_not_searched(store, search_url):
    subject = add(store, INDEPENDENT[0], title=TITLE)
    claims = [
        {"claim_id": "c1", "text": "Critics call the mayor careless.", "checkable": False},
        {"claim_id": "c2", "text": "Valmont said money was requested twice.", "checkable": True, "attributed": True},
        {"claim_id": "c3", "text": "Crews pumped forty flooded basements.", "checkable": True, "attributed": False},
    ]
    store.put_record("extraction_run", "run-1", {"claims": claims}, subject_id=subject)

    search_record = discover(store, subject, search(hits()), {}).metadata.discovery

    assert [(item.claim_id, item.query) for item in search_record.claim_searches] == [
        ("c3", "salt point crews pumped forty flooded"), ("c2", "valmont said money requested twice"),
    ]
    assert search_record.services[0].sent_queries == [
        QUERY, WIRE_QUERY, "salt point crews pumped forty flooded", "valmont said money requested twice",
    ]


def test_wire_reports_and_wire_copy_are_read_first(search_url):
    answers = {
        QUERY: hits("https://one.example.com/a", "https://two.example.com/b", "https://two.example.com/wireStory/c"),
        WIRE_QUERY: hits("https://www.reuters.com/world/x", "https://www.reuters.com/world/y", "https://notreuters.com/z"),
    }
    with search(lambda query: answers[query]) as active:
        found = discover_urls(QUERY, client=active)

    assert set(found.urls[:2]) == {"https://www.reuters.com/world/x", "https://two.example.com/wireStory/c"}
    assert found.urls[2] == "https://one.example.com/a"


def test_streams_name_the_wire_services_their_articles_credit(store):
    ids = [add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}"), add(store, INDEPENDENT[1])]
    report = analyze_coverage(ids[0], ids[1:], store)

    assert {item.root_document_id: item.wire_services for item in report.clusters} == {
        ids[0]: ["Associated Press"], ids[1]: [],
    }


def test_different_publishers_are_read_together_and_one_publisher_one_page_at_a_time():
    guard, together = threading.Lock(), threading.Barrier(3, timeout=10)
    active: list[str] = []
    overlaps: list[str] = []

    def read(url: str) -> FetchError:
        host = url.split("/")[2]
        with guard:
            if host in active:
                overlaps.append(host)
            active.append(host)
        if url.endswith("/1"):
            together.wait()
        with guard:
            active.remove(host)
        return FetchError("timeout", "Slow.")

    urls = [f"https://{name}.example.com/{number}" for number in (1, 2) for name in "abc"]
    pages = read_together(urls, read)

    assert overlaps == []
    assert set(pages) == set(urls)


def test_article_text_comes_from_our_own_fetch_and_never_from_the_search_server(store, search_url):
    subject = add(store, INDEPENDENT[0], title=TITLE)
    requested: list[str] = []
    found = hits("https://internal.example.com/x", "https://gone.example.com/x", "https://news.example.com/files")

    report = discover(store, subject, search(found), {"news.example.com/files": RELATED_PAGE}, requested)

    assert report.total_articles == 2
    assert "news.example.com/files" in requested
    assert not any(item.startswith("internal.example.com") for item in requested)
    texts = [store.get_blob(store.get_document(item).text_sha256).decode() for item in report.analyzed_document_ids]
    assert not any(PAGE_TEXT in item for item in texts)
    recorded = store.head().metadata["discovery"]
    assert recorded == report.metadata.discovery.model_dump(mode="json")
    assert recorded["services"][0]["sent_queries"] == [QUERY, WIRE_QUERY]
    assert store.verify_ledger().valid is True


def test_failed_and_unrelated_results_are_passed_over_until_enough_are_read(store, search_url):
    subject = add(store, INDEPENDENT[0], title=TITLE)
    pages = {f"good{index}.example.com/x": page(f"Report {index}", retold(index)) for index in range(8)}
    pages["chess.example.com/x"] = OFF_TOPIC_PAGE
    order = ["gone0", "chess", "gone1", *(f"good{index}" for index in range(8))]

    report = discover(store, subject, search(hits(*(f"https://{name}.example.com/x" for name in order))), pages)

    assert report.total_articles == 1 + ENOUGH_RELATED
    assert len(report.metadata.discovery.selected_urls) == 3 + ENOUGH_RELATED
    assert any("share few names with the subject" in item for item in report.warnings)


def test_pages_that_copy_narration_do_not_end_the_search_early(store, search_url):
    subject = add(store, INDEPENDENT[0], title=TITLE)
    narration = " ".join(retold(0).split()[:48])
    longer = " ".join(f"other{item}" for item in range(120))
    pages = {f"good{index}.example.com/x": page(f"Report {index}", retold(index)) for index in range(6)}
    pages["copy.example.com/x"] = page("A longer report", f"{narration}\n\n{longer}")
    order = ["good0", "copy", *(f"good{index}" for index in range(1, 6))]

    report = discover(store, subject, search(hits(*(f"https://{name}.example.com/x" for name in order))), pages)

    copied = [item for cluster in report.clusters for item in cluster.overlap_receipts if item.match_kind == "shared_narration"]
    assert copied
    assert report.total_articles == 2 + ENOUGH_RELATED


def test_the_same_story_from_another_time_is_left_out(store, search_url):
    subject = fetch(store, "https://own.example.com/story", page(TITLE, INDEPENDENT[0], published="2026-03-13T09:00:00Z"))
    pages = {
        "old.example.com/x": page("Earlier files", INDEPENDENT[1], published="2024-03-14T09:00:00Z"),
        "new.example.com/x": page("New radar", INDEPENDENT[2], published="2026-03-15T09:00:00Z"),
    }

    report = discover(store, subject, search(hits("https://old.example.com/x", "https://new.example.com/x")), pages)

    hosts = {store.get_document(item).final_url for item in report.analyzed_document_ids}
    assert hosts == {"https://own.example.com/story", "https://new.example.com/x"}
    assert any("published more than 30 days" in item for item in report.warnings)


def test_shared_names_are_not_enough_without_the_words_searched_for(store, search_url):
    subject = add(store, INDEPENDENT[0], title=TITLE)
    other = (
        "Ines Valmont opened a garden in Brindle Harbor. Tidewell Lines paid for the roses and Calder Hall lent chairs. "
        "Visitors ate cake, sang songs and listened to a brass band until the evening grew cold and everyone walked home "
        "along the river, talking about flowers, music and the long summer still ahead of them all. "
        "Children planted bulbs beside a new fountain while volunteers served lemonade under striped tents, and a local "
        "painter showed watercolours of birds, boats and orchards near the gate."
    )

    report = discover(store, subject, search(hits("https://garden.example.com/x")), {"garden.example.com/x": page("Garden opens", other)})

    assert report.total_articles == 1
    assert any("few of the words searched for" in item for item in report.warnings)


def test_the_article_under_a_second_address_is_not_added(store, search_url):
    own = "https://own.example.com/story"
    subject = fetch(store, own, page(TITLE, INDEPENDENT[0]))
    pages = {
        "mirror.example.com/x": page(TITLE, INDEPENDENT[0] + " Updated.", canonical=own),
        "own.example.com/story-2": page(TITLE, INDEPENDENT[0] + " Corrected."),
    }

    report = discover(store, subject, search(hits("https://mirror.example.com/x", "https://own.example.com/story-2")), pages)

    assert report.analyzed_document_ids == [subject]
    assert any("the same article as one already included" in item for item in report.warnings)


QUOTING = 'Bessent posted on X that the relationship with Beijing was "the strongest it has ever been". '


def quoting(store: Store, name: str, body: str) -> str:
    return fetch(store, f"https://{name}.example.com/a", page("Truce extended", QUOTING + body, site=name.title()))


def test_one_quoted_post_does_not_rename_an_article_after_the_platform(store):
    report = analyze_coverage(quoting(store, "courier", INDEPENDENT[0]), [], store)

    assert [item.origin_label for item in report.dependency_signals] == ["X post"]
    assert report.clusters[0].root_origin_label == "Courier"


def test_a_post_still_names_the_stream_it_joins(store):
    ids = [quoting(store, name, text) for name, text in zip(("courier", "herald"), INDEPENDENT)]
    report = analyze_coverage(ids[0], ids[1:], store)

    assert [item.root_origin_label for item in report.clusters] == ["X post"]
    assert report.independent_evidence_streams == 1


def test_search_words_keep_numbers_whole():
    claims = [
        ("c1", "Nearly 275,000 Indians are facing removal from Canada."),
        ("c2", "The 1,370-page legislation was signed by the president."),
    ]
    assert join_digit_groups("in 2024,500 people and 2,75,000 more") == "in 2024,500 people and 275000 more"
    queries = [item.query for item in plan_searches("Removals rise", claims).claims]

    assert "275000 indians" in queries[0] and "1370 page legislation" in queries[1]
    assert not any(word in {"000", "370"} for query in queries for word in query.split())
