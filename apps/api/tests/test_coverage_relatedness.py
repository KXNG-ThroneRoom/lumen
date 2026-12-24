from __future__ import annotations

import time
from datetime import datetime, timezone
from html import escape

import httpx
import pytest

from app.briefing_v1 import IndependenceSummary
from app.coverage import analyze_coverage
from app.coverage.analyze import _mentions_search_terms
from app.coverage.discovery import SearchWindow, build_query, discover_urls, parse_feed, plan_searches
from app.coverage.documents import CoverageDocument, share_entities, share_event
from app.coverage.feeds import feed_items
from app.coverage.origin import detect_origins
from app.fetch import clear_robots_cache
from app.storage import Store
from test_coverage_discovery import discover, hits, search
from test_coverage_independence import INDEPENDENT, add, fetch, page

WINDOW = SearchWindow(datetime(2026, 2, 1, tzinfo=timezone.utc), datetime(2026, 4, 1, tzinfo=timezone.utc))

FERRY = (
    "The ferry Morning Star sank off Tarsk in northern Velland on Tuesday, killing at least 14 passengers, the coast guard "
    "said. Rescue boats searched the strait through the night while relatives gathered at the harbour. Captain Oleg Marsh "
    "survived and was questioned by police. The vessel had passed a safety inspection in spring, the Tarsk port authority said. "
    "Shipowner Bram Tolle, lawyer Inga Rusk and engineer Nils Aven of Fjordline Marine declined to speak."
)
FERRY_AGAIN = (
    "Divers in Velland recovered more bodies on Wednesday from a ferry that sank near Tarsk, taking the number of dead "
    "passengers to 17. The coast guard said rescue boats would keep searching the strait. Relatives waited at the harbour "
    "for news. Transport minister Hanna Quill promised an inquiry into the inspection of the vessel, the Morning Star. "
    "Opposition leader Piet Lorne of the Civic League, union chief Ada Brask and Bishop Emil Korr all called for calm. The "
    "Norland government in Osk sent two helicopters, and the Sund Institute in Bervik offered sonar equipment."
)
SAME_COUNTRY = (
    "Farmers in Velland blocked roads near Tarsk on Tuesday over milk prices. Agriculture minister Jon Ferris said talks "
    "with the Dairy Council would resume on Friday. Tractors stood outside parliament while drivers handed out cheese. "
    "The protest is the third this year. Shoppers said butter had become a luxury, and bakeries warned of shortages before "
    "the holidays as deliveries stopped."
)


def document(name: str, text: str, title: str) -> CoverageDocument:
    return CoverageDocument(document_id=name, text=text, title=title)


def transcript(words: int) -> str:
    opening = "DATE Wednesday CALL PARTICIPANTS Chief Executive Officer - Oleg Trant. Head of Investors - Ruth Vane. "
    names = {"Morning", "Star", "Tarsk", "Velland", "Oleg", "Marsh"}
    common = " ".join(word.lower() for word in FERRY.split() if word.strip(".,") not in names)
    filler = " ".join(f"segment{index} margin{index} Client{index}" for index in range(words // 3))
    return f"{opening}{filler} {common} We also serve Velland, Tarsk and Oleg Marsh in the northern region."


@pytest.fixture()
def store(tmp_path):
    clear_robots_cache()
    with Store(tmp_path / "data") as opened:
        yield opened
    clear_robots_cache()


def test_two_reports_that_open_on_the_same_people_and_places_are_related():
    left, right = document("a", FERRY, "Ferry sinks off Velland"), document("b", FERRY_AGAIN, "Velland ferry toll rises")

    assert not share_entities(left, right)
    assert share_event(left, right) and share_event(right, left)


def test_a_short_follow_up_that_shares_names_from_deep_in_the_article_is_related():
    subject = FERRY.replace("Shipowner", "The weather was calm and the water was cold that night. " * 20 + "Shipowner")
    follow_up = (
        "Fjordline Marine said lawyer Inga Rusk and engineer Nils Aven would not comment. Police questioned Captain Oleg "
        "Marsh, and shipowner Bram Tolle has not spoken."
    )
    left, right = document("a", subject, "Ferry sinks off coast"), document("b", follow_up, "Fjordline Marine silent")

    assert share_event(left, right) and share_event(right, left)


def test_a_follow_up_about_the_end_of_an_ordinary_long_article_is_related():
    subject = " ".join(f"word{index} other{index} thing{index}" for index in range(400)) + " " + FERRY
    follow_up = "Fjordline Marine said lawyer Inga Rusk and engineer Nils Aven would not comment about Captain Oleg Marsh."

    assert share_event(document("a", subject, "Ferry sinks"), document("b", follow_up, "Fjordline Marine silent"))


def test_the_name_of_an_agency_does_not_make_two_of_its_stories_one(store):
    opening = "The Press Trust of India reported from New Delhi that"
    first = add(store, f"{opening} floods hit Assam on Monday, killing three people.\n\nPTI")
    second = add(store, f"{opening} a court convicted a businessman in Mumbai on Tuesday.\n\nPTI")

    assert analyze_coverage(first, [second], store).independent_evidence_streams == 2


def test_another_story_from_the_same_place_is_not_related():
    left, right = document("a", FERRY, "Ferry sinks off Velland"), document("b", SAME_COUNTRY, "Velland farmers block roads")

    assert not share_event(left, right) and not share_event(right, left)


@pytest.mark.parametrize("words", [3000, 9000])
def test_a_very_long_document_is_not_related_because_it_contains_common_words(words):
    left, right = document("a", FERRY, "Ferry sinks off Velland"), document("b", transcript(words), "Trant Q3 call transcript")

    assert len(left.entities & right.entities) >= 3
    assert len(left.terms & right.terms) >= 20
    assert not share_event(left, right) and not share_event(right, left)


def test_two_long_documents_are_not_related_by_names_at_the_very_end():
    left = FERRY + " " + " ".join(f"detail{index} shore{index} report{index}" for index in range(600))
    right = " ".join(f"council{index} meeting{index} agenda{index}" for index in range(700)) + (
        " A Tarsk committee reviewed the Velland ferry terminal and the Morning Star berth."
    )

    assert not share_event(document("a", left, "Ferry sinks off Velland"), document("b", right, "Council meets"))


def test_a_report_that_spells_out_a_short_name_still_has_the_words_searched_for():
    candidate = document("b", "The U.S. and Britain agreed on artificial intelligence rules on Monday.", "Two powers agree")

    assert _mentions_search_terms(candidate, ["us uk ai pact signed"])
    assert not _mentions_search_terms(candidate, ["us eu un pact signed"])
    long_forms = document("c", "The United States and the United Kingdom met on Monday.", "Talks")
    assert _mentions_search_terms(long_forms, ["us uk pact signed"])
    assert not _mentions_search_terms(document("d", "Island nations agreed a ban.", "Ban"), ["un vehicle ban"])


def test_a_long_report_that_opens_on_the_story_is_still_related():
    longer = FERRY_AGAIN + " " + " ".join(f"background{index} Person{index}" for index in range(2000))

    assert share_event(document("a", FERRY, "Ferry sinks off Velland"), document("b", longer, "Velland ferry toll rises"))


@pytest.mark.parametrize(
    ("title", "query"),
    [
        ("EU fines chip maker over prices", "eu fines chip maker prices"),
        ("U.S. and U.K. sign fishing pact", "us uk sign fishing pact"),
        ("UN says AI needs rules", "un says ai needs rules"),
        ("WHO declares outbreak over", "who declares outbreak"),
        ("Norway's minister resigns", "norway minister resigns"),
        ("Tell us who won at 5 PM", "tell won"),
        ("COUNCIL TOLD US IT IS SAFE", "council told safe"),
        ("Who told us to go home", "told home"),
    ],
)
def test_short_names_are_searched_for_and_short_words_are_not(title, query):
    assert build_query(title) == query


def test_a_claim_without_a_name_is_searched_with_the_names_in_the_headline():
    names = ["tarsk", "velland", "marsh", "sund", "institute"]
    claims = [
        ("c1", "The death toll rose overnight."),
        ("c2", "Captain Marsh was questioned."),
        ("c3", "GDP growth was the fastest in years."),
        ("c5", "The Navy cancelled its autumn exercise."),
        ("c4", "Rescuers from the Sund Institute brought sonar equipment."),
    ]
    found = {item.claim_id: item.query for item in plan_searches("Ferry sinks off Velland", claims, names).claims}

    assert found == {
        "c1": "velland death toll rose overnight",
        "c2": "captain marsh questioned",
        "c3": "velland gdp growth fastest years",
        "c5": "velland navy cancelled autumn exercise",
        "c4": "rescuers sund institute brought sonar equipment",
    }


def test_a_headline_without_names_borrows_the_most_used_names_of_the_article():
    plan = plan_searches("Ferry sinks in storm", [("c1", "The death toll rose overnight.")], ["tarsk", "velland", "marsh"])

    assert plan.claims[0].query == "tarsk velland death toll rose overnight"


def test_a_name_only_the_headline_gives_is_still_used():
    claims = [("c1", "The death toll rose overnight.")]

    assert plan_searches("Ferry sinks off Velland", claims, ["rescue"]).claims[0].query == "velland death toll rose overnight"
    assert plan_searches("Ferry sinks off Velland", claims, ["rose", "velland"]).claims[0].query == "velland death toll rose overnight"
    assert plan_searches("Ferry sinks off Velland on Tuesday", claims, ["rescue"]).claims[0].query == "velland death toll rose overnight"
    assert plan_searches("Ferry Sinks During Heavy Storm", claims, ["tarsk"]).claims[0].query == "tarsk death toll rose overnight"


def news(*items: tuple[str, str, str, str]) -> str:
    listed = "".join(
        f'<item><title>{escape(title)}</title><link>https://news.google.com/rss/articles/{index}</link>'
        f'<pubDate>{date}</pubDate><source url="{url}">{escape(name)}</source></item>'
        for index, (title, name, url, date) in enumerate(items)
    )
    return f"<rss><channel>{listed}</channel></rss>"


def public_search(gdelt: httpx.Response, google: str, seen: list[httpx.Request]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return gdelt if request.url.host == "api.gdeltproject.org" else httpx.Response(200, text=google)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_reports_that_cannot_be_opened_are_named_with_wire_services_first():
    near, far = "Thu, 05 Mar 2026 08:00:00 GMT", "Thu, 05 Nov 2025 08:00:00 GMT"
    google = news(
        ("Seawall fails at Salt Point - Harbor Post", "Harbor Post", "https://harbor.example.com", near),
        ("Salt Point seawall fails, city floods - Own", "Own Paper", "https://news.own-paper.co.uk", near),
        ("Salt Point seawall fails - Facebook", "Facebook", "https://www.facebook.com", near),
        ("Salt Point seawall fails - Reuters", "Reuters", "https://www.reuters.com", near),
        ("Salt Point seawall fails - Late", "Late Paper", "https://late.example.com", far),
        ("Chess final at Salt Lake - Chess", "Chess Weekly", "https://chess.example.com", near),
    )
    with public_search(httpx.Response(429), google, []) as active:
        found = discover_urls(
            "seawall fails salt point", client=active, exclude=["https://www.own-paper.co.uk/story"], window=WINDOW
        )

    assert found.urls == []
    assert found.services[1].unopened_outlets == ["Reuters", "Harbor Post"]
    assert any("similar headlines from Reuters, Harbor Post. Lumen could not open those links" in item for item in found.warnings)


def test_gdelt_gets_dates_and_long_forms_of_names_it_refuses_as_too_short():
    seen: list[httpx.Request] = []
    with public_search(httpx.Response(200, json={"articles": []}), news(), seen) as active:
        found = discover_urls("ai uk economy hq grows", client=active, window=WINDOW)

    sent = seen[0].url.params
    assert sent["query"] == '"artificial intelligence" (britain OR british OR "united kingdom") economy grows'
    assert (sent["startdatetime"], sent["enddatetime"]) == ("20260201000000", "20260401000000")
    assert found.services[0].sent_queries == [sent["query"]]
    assert found.services[1].sent_queries == ["ai uk economy hq grows"]


def test_feed_items_by_a_wire_service_are_marked():
    def marked(author: str) -> bool:
        body = f"<rss xmlns:dc='urn:dc'><channel><item><title>Wall</title><link>https://a.example.com/x</link><dc:creator>{author}</dc:creator></item></channel></rss>"
        return feed_items(parse_feed(body.encode()))[0].wire

    assert all(map(marked, ("Associated Press", "Jo Marsh, Associated Press", "Agence France-Presse in Oslo", "Reuters", "AFP", "REUTERS", "Reuters Staff", "Jo Marsh AP")))
    assert not any(map(marked, ("Jo Marsh", "Jo Marsh, former Reuters editor", "Staff", "")))


def test_the_reader_is_told_plainly_when_nothing_related_was_found(store, monkeypatch):
    monkeypatch.setenv("LUMEN_SEARCH_URL", "http://localhost:3002")
    subject = add(store, FERRY, title="Ferry sinks off Velland")
    other = {"farm.example.com/x": page("Velland farmers block roads", SAME_COUNTRY + " " + SAME_COUNTRY)}

    empty = discover(store, subject, search(hits("https://farm.example.com/x")), other)

    assert empty.total_articles == 1
    assert empty.warnings[0].startswith("The search found no other report on this story that Lumen could open.")


BODY = "The vote passed late on Friday after a long debate."


@pytest.mark.parametrize(
    ("ending", "labels"),
    [
        ("AP/Reuters", {"Associated Press", "Reuters"}),
        ("Reuters, AFP and AP", {"Reuters", "Agence France-Presse", "Associated Press"}),
        ("(Harbor TV with AFP)", {"Agence France-Presse"}),
        ("(Harbor TV with Reuters and AP)", {"Reuters", "Associated Press"}),
        ("(Harbor TV with AP, AFP and Reuters)", {"Associated Press", "Agence France-Presse", "Reuters"}),
        ("(AP, AFP and dpa)", {"Associated Press", "Agence France-Presse", "Deutsche Presse-Agentur"}),
        ("(AP, dpa)", {"Associated Press", "Deutsche Presse-Agentur"}),
        ("AFP", {"Agence France-Presse"}),
        ("PTI\n\nPublished - March 3, 2026 02:04 pm IST", {"Press Trust of India"}),
        ("With Reuters", {"Reuters"}),
        ("She spoke to reporters (with AFP)", {"Agence France-Presse"}),
        ("(With inputs from PTI)", {"Press Trust of India"}),
        ("With agency inputs from Reuters and AFP", {"Reuters", "Agence France-Presse"}),
    ],
)
def test_short_closing_credits_are_recognized(store, ending, labels):
    found = detect_origins(CoverageDocument(document_id="a", text=f"{BODY}\n\n{ending}"))

    assert {item.origin_label for item in found if item.signal_kind == "wire_credit"} == labels


def test_a_capital_agency_name_after_the_last_sentence_is_a_credit():
    found = detect_origins(CoverageDocument(document_id="a", text=f"{BODY} REUTERS"))

    assert [item.origin_label for item in found] == ["Reuters"]


@pytest.mark.parametrize(
    "text",
    [
        f"{BODY}\n\nPhoto: AP/Reuters",
        f"{BODY}\n\n(Photos with AFP)",
        f"{BODY}\n\n(She works with Reuters)",
        f"{BODY}\n\n(Jane Doe/Reuters)",
        f"{BODY}\n\nReuters journalists confirmed the minister contributed to the campaign.",
        f"{BODY}\n\n(Harbor TV video and graphics with Reuters)",
        f"{BODY}\n\nShe left with Reuters to cover the war",
        f"{BODY}\n\nFollow the AP exam timetable (students with AP classes)",
        f"{BODY}\n\nThe app maker said it would appeal (more on this with our reporter)",
        f"AP/Reuters\n\n{BODY}\n\nOur reporter was in the hall.",
    ],
)
def test_other_closing_lines_are_not_credits(text):
    assert not [item for item in detect_origins(CoverageDocument(document_id="a", text=text)) if item.signal_kind == "wire_credit"]


@pytest.mark.parametrize(
    ("author", "label"),
    [
        ("JO MARSH Associated Press", "Associated Press"),
        ("Jo Marsh, Reuters", "Reuters"),
        ("Jo Marsh AP", "Associated Press"),
        ("By Jo Marsh and Kim Lee, Associated Press writers", "Associated Press"),
        ("Agence France-Presse in Oslo", "Agence France-Presse"),
        ("Reuters Staff", "Reuters"),
        ("PTI", "Press Trust of India"),
        ("Michael Bloomberg", None),
        ("Jo Marsh, former Reuters editor", None),
        ("Pat Knapp", None),
        ("Jo Marsh, former AP", None),
        ("Reuters Institute fellow Jo Marsh", None),
    ],
)
def test_an_author_field_can_name_a_person_and_an_agency(author, label):
    found = detect_origins(CoverageDocument(document_id="a", text=BODY, authors=(author,)))

    assert [item.origin_label for item in found] == ([label] if label else [])


def test_the_line_naming_agency_writers_is_a_credit():
    text = f"{BODY}\n\n___\n\nAssociated Press writers Kim Lee in Oslo and Jo Marsh in Bergen contributed to this report."

    assert [item.origin_label for item in detect_origins(CoverageDocument(document_id="a", text=text))] == ["Associated Press"]


def test_a_report_built_from_two_agencies_does_not_join_them_into_one(store):
    first = fetch(store, "https://a.example.com/1", page("Wall", f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}", published="2026-03-14T09:00:00Z"))
    second = fetch(store, "https://b.example.com/1", page("Files", f"BRINDLE HARBOR (Reuters) - {INDEPENDENT[1]}", published="2026-03-14T10:00:00Z"))
    both = fetch(store, "https://c.example.com/1", page("Radar", f"{INDEPENDENT[2]}\n\nAP/Reuters", published="2026-03-14T11:00:00Z"))

    report = analyze_coverage(first, [second, both], store)

    assert report.independent_evidence_streams == 2
    members = next(item.member_document_ids for item in report.clusters if both in item.member_document_ids)
    assert members == [first, both]


def test_a_second_agency_in_the_closing_line_does_not_join_the_story_of_the_first(store):
    first = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}")
    second = add(store, f"BRINDLE HARBOR (Reuters) - {INDEPENDENT[1]}")
    for ending in ("With Reuters", "AP/Reuters", "Reuters", "(Reporting by Kim Lee; editing by Jo Marsh for Reuters)"):
        both = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[2]}\n\n{ending}")
        report = analyze_coverage(first, [second, both], store)

        assert report.independent_evidence_streams == 2
        assert sorted(len(item.member_document_ids) for item in report.clusters) == [1, 2]


def test_the_count_says_up_to_only_when_it_may_be_too_high(store):
    wire = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}")
    apart = add(store, "OSLO (AP) — Chess champion Magnus Lindqvist beat Priya Raman in Bergen, and Norway will host Iceland in the spring final.")
    copy = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]} It was updated later.")
    plain = add(store, INDEPENDENT[1])

    unsure = analyze_coverage(wire, [apart, copy], store)
    sure = analyze_coverage(wire, [plain, copy], store)
    single = analyze_coverage(wire, [copy], store)

    assert (unsure.independent_evidence_streams, unsure.streams_may_be_too_high) == (2, True)
    assert unsure.warnings[0].startswith("3 articles analyzed across up to 2 independent evidence streams")
    assert (sure.independent_evidence_streams, sure.streams_may_be_too_high) == (2, False)
    assert sure.warnings[0].startswith("3 articles analyzed across 2 independent evidence streams")
    assert (single.independent_evidence_streams, single.streams_may_be_too_high) == (1, False)
    assert "streams_may_be_too_high" in IndependenceSummary.model_fields


@pytest.mark.parametrize(
    "ending",
    ["(AP, " * 20_000 + "AP and Reuters " * 5_000]
    + [f"{opening}{f'{name}, ' * 3_000}{name} x" for name in ("Reuters", "Storyful", "AP", "dpa") for opening in ("", "(", "with ")],
)
def test_long_repetitive_endings_are_read_quickly(ending):
    text = f"{BODY}\n\n{ending}"
    started = time.perf_counter()
    detect_origins(CoverageDocument(document_id="a", text=text))

    assert time.perf_counter() - started < 5
