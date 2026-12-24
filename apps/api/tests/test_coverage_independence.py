from __future__ import annotations

import ast
import base64
import io
import json
import time
import tokenize
from datetime import datetime, timezone
from html import escape
from itertools import permutations
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.claims import extract_claims
from app.coverage import COVERAGE_LIMITATIONS, CoverageError, IndependenceReport, analyze_coverage
from app.coverage.discovery import MAX_CANDIDATES, build_query, discover_urls, publisher_url
from app.coverage.documents import article_links, load_document, parse_publication_time, url_key
from app.coverage.origin import detect_origins
from app.coverage.publisher import publisher_domain
from app.coverage.similarity import (
    CONTAINMENT_THRESHOLD,
    EXACT_JACCARD,
    MIN_OVERLAP_WORDS,
    NEAR_DUP_JACCARD,
    Fingerprint,
    compare,
    estimate_jaccard,
    jaccard,
    longest_shared_run,
    minhash_signature,
)
from app.evidence import check_evidence
from app.fetch import clear_robots_cache
from app.ingest import ingest_text, ingest_url
from app.llm import FakeLLM
from app.storage import Store

PUBLIC_IP = "93.184.216.34"
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)

SUBJECTS = ("The council", "A spokesperson", "The harbor authority", "One resident", "The engineering team", "A union leader")
VERBS = ("reviewed", "questioned", "approved", "delayed", "described", "defended", "rejected", "measured")
OBJECTS = ("the flood barrier", "a repair budget", "the inspection record", "an evacuation route", "the tidal survey", "a loan request")
PLACES = ("near Salt Point", "beside Brindle Quay", "outside Calder Hall", "along Wexford Road", "at Marlow Bridge")
TIMES = ("before dawn", "after the vote", "during heavy rain", "over the weekend", "within the hour", "last spring", "by nightfall")


def story_words(count: int, seed: int = 0) -> str:
    sentences: list[str] = []
    total = index = 0
    while total < count:
        step = index * 7 + seed * 13
        sentence = (
            f"{SUBJECTS[(step + index // 5) % 6]} {VERBS[(step * 3 + index // 3) % 8]} {OBJECTS[(step + index // 2) % 6]} "
            f"{PLACES[(step * 2 + index // 7) % 5]} {TIMES[(step + index // 4) % 7]}, citing figure {seed * 1000 + index}."
        )
        sentences.append(sentence)
        total += len(sentence.split())
        index += 1
    return "\n\n".join(" ".join(sentences[i : i + 4]) for i in range(0, len(sentences), 4))


WIRE_BODY = story_words(400, seed=1)
WIRE_STORY = f"BRINDLE HARBOR (AP) — {WIRE_BODY}"

INDEPENDENT = (
    "Mayor Ines Valmont told residents of Brindle Harbor on Monday that the seawall at Salt Point failed at two in the "
    "morning. Our reporter watched crews from Tidewell Lines pump water out of forty basements while families waited in "
    "Calder Hall. Valmont said the city had asked for money twice. Bakers on the waterfront threw away flour, a school "
    "moved its lessons to a church, and two ferries stayed tied up because their crews could not reach the dock. By "
    "sunset the water had dropped to ankle height on most streets.",
    "Inspection files obtained by this newspaper show that engineers warned about cracks in the Salt Point seawall eleven "
    "months before Brindle Harbor flooded. The files, signed by Dag Ferreira, list nine leaks. Neither Tidewell Lines nor "
    "Mayor Ines Valmont answered written questions about why repairs were postponed. A budget table attached to the last "
    "file moves the repair money into road works, with a handwritten note reading only: agreed, revisit next year. Four "
    "former inspectors confirmed that the handwriting and the stamps are genuine.",
    "Satellite radar processed by hydrologists at Marlow University puts the flooded area of Brindle Harbor at six square "
    "kilometres. The Marlow group compared river gauges with tide tables and concluded the Salt Point wall gave way after "
    "the peak. Dag Ferreira and Ines Valmont have both been sent the data set, along with Tidewell Lines. Uncertainty "
    "remains large: cloud hid part of the coast, and one gauge stopped recording shortly after midnight, so the timing "
    "could be wrong by up to fifty minutes in either direction.",
)

COMMENTARY = (
    "Traders laughed first and sold second. The message at {url} moved copper prices for about nine minutes.",
    "Constitutional scholars were less amused. Having read {url} several times, three of them reached opposite views.",
    "In the capital, ministers cancelled lunch. Nobody would confirm whether {url} reflected agreed policy.",
    "What does a joke cost? Our columnist looks at {url} and wonders who approves these things.",
    "Schools reopened quietly while phones buzzed about {url}, a post few parents had time to open.",
)


@pytest.fixture()
def store(tmp_path):
    clear_robots_cache()
    with Store(tmp_path / "data") as opened:
        yield opened
    clear_robots_cache()


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def resolver(host: str, port: int) -> list[str]:
    return ["10.0.0.7"] if host == "internal.example.com" else [PUBLIC_IP]


def add(store: Store, text: str, **details) -> str:
    return ingest_text(text, store=store, **details).document.document_id


def page(title: str, text: str, *, published: str | None = None, author: str | None = None, site: str | None = None,
         canonical: str | None = None, extra: str = "") -> bytes:
    data = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": title}
    if published:
        data["datePublished"] = published
    if author:
        data["author"] = {"@type": "Person", "name": author}
    if site:
        data["publisher"] = {"@type": "Organization", "name": site}
    link = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    paragraphs = "".join(f"<p>{escape(part)}</p>" for part in text.split("\n\n"))
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title>{link}'
        f'<script type="application/ld+json">{json.dumps(data)}</script></head>'
        f"<body><article><h1>{escape(title)}</h1>{paragraphs}{extra}</article></body></html>"
    ).encode("utf-8")


def web(pages: dict[str, bytes], requested: list[str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        address = f"{request.headers['host']}{request.url.path}"
        if requested is not None:
            requested.append(address)
        if address in pages:
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=pages[address])
        return httpx.Response(404, headers={"content-type": "text/plain"}, content=b"not found")

    return httpx.MockTransport(handler)


def fetch(store: Store, url: str, body: bytes) -> str:
    address = url.removeprefix("https://")
    return ingest_url(url, store=store, transport=web({address: body}), resolver=resolver).document.document_id


def kinds(report: IndependenceReport) -> set[str]:
    return {item.signal_kind for item in report.dependency_signals}


def shape(report: IndependenceReport) -> list[int]:
    return sorted(len(cluster.member_document_ids) for cluster in report.clusters)


def test_five_outlets_republishing_one_wire_story_are_one_stream(store):
    ids = [
        add(store, f"{WIRE_STORY}\n\n{outlet} serves readers in the {outlet} area.", source_label=outlet,
            published_at=f"2026-03-14T0{hour}:00:00Z")
        for hour, outlet in enumerate(("Alder Post", "Birch Times", "Cedar News", "Dune Herald", "Elm Gazette"), start=1)
    ]

    report = analyze_coverage(ids[0], ids[1:], store)

    assert report.total_articles == 5
    assert report.independent_evidence_streams == 1
    assert "5 articles analyzed across 1 independent evidence streams; article count is not proof of independence." in report.warnings
    cluster = report.clusters[0]
    assert cluster.root_document_id == ids[0]
    assert cluster.root_origin_label == "Associated Press"
    assert len(cluster.overlap_receipts) == 10
    assert all(0 < len(item.shared_excerpt) <= 240 and item.shared_excerpt in WIRE_STORY for item in cluster.overlap_receipts)
    credits = [item for item in report.dependency_signals if item.signal_kind == "wire_credit"]
    assert {item.document_id for item in credits} == set(ids)
    assert all("(AP)" in item.matched_text for item in credits)
    assert report.rule_version == "lumen.independence.v0.3"


def test_trimmed_reprint_of_long_wire_story_is_one_stream_even_without_a_credit(store):
    full = story_words(1200, seed=2)
    trimmed = " ".join(full.split()[:250])
    original = add(store, full, published_at="2026-03-14T08:00:00Z")
    reprint = add(store, trimmed, published_at="2026-03-14T11:00:00Z")

    report = analyze_coverage(reprint, [original], store)

    assert report.independent_evidence_streams == 1
    receipt = report.clusters[0].overlap_receipts[0]
    assert receipt.match_kind == "trimmed_reprint"
    assert receipt.shingle_jaccard < NEAR_DUP_JACCARD
    assert receipt.containment_ratio >= CONTAINMENT_THRESHOLD
    assert (receipt.source_doc_id, receipt.target_doc_id) == (original, reprint)
    assert report.clusters[0].root_document_id == original


def test_five_articles_built_on_one_post_are_one_stream(store):
    urls = (
        "https://x.com/example/status/12345",
        "https://twitter.com/Example/status/12345?ref_src=twsrc",
        "x.com/example/status/12345",
        "https://www.x.com/example/status/12345",
        "https://mobile.twitter.com/example/status/12345",
    )
    ids = [add(store, text.format(url=url)) for text, url in zip(COMMENTARY, urls, strict=True)]

    report = analyze_coverage(ids[0], ids[1:], store)

    assert (report.total_articles, report.independent_evidence_streams) == (5, 1)
    assert report.clusters[0].overlap_receipts == []
    assert report.clusters[0].root_origin_label == "@example"
    social = [item for item in report.dependency_signals if item.signal_kind == "single_social_origin"]
    assert {item.document_id for item in social} == set(ids)
    assert all("12345" in item.matched_text for item in social)


def test_different_posts_by_one_account_are_not_one_stream(store):
    first = add(store, COMMENTARY[0].format(url="https://x.com/example/status/12345"))
    second = add(store, COMMENTARY[1].format(url="https://x.com/example/status/99999"))

    assert analyze_coverage(first, [second], store).independent_evidence_streams == 2


def test_quoted_handle_without_a_link_joins_the_stream_of_that_post(store):
    body = "Tidewell Lines and Ines Valmont were named, as was Dag Ferreira."
    linked = add(store, f"The claim began at https://truthsocial.com/@harborwatch/posts/777 this week. {body}")
    quoted = add(store, f"Critics called it careless. In a Truth Social message, @harborwatch blamed everyone. {body} Nothing else is known.")

    report = analyze_coverage(linked, [quoted], store)

    assert report.independent_evidence_streams == 1
    assert "@harborwatch" in next(item.matched_text for item in report.dependency_signals if item.document_id == quoted)


@pytest.mark.parametrize("size", [2, 3])
def test_circular_reporting_collapses_to_one_stream_and_terminates(store, size):
    sites = [f"outlet{index}.example.com" for index in range(size)]
    ids = []
    for index in range(size):
        cited = f"https://{sites[(index + 1) % size]}/story"
        text = f"{INDEPENDENT[index]}\n\nThe account was first set out in full by another outlet at {cited} earlier on."
        ids.append(fetch(store, f"https://{sites[index]}/story", page(f"Story {index}", text, published=f"2026-03-1{index + 1}T08:00:00Z")))

    report = analyze_coverage(ids[0], ids[1:], store)

    assert report.independent_evidence_streams == 1
    loops = [item for item in report.dependency_signals if item.signal_kind == "circular_reference"]
    assert {item.document_id for item in loops} == set(ids)
    assert all(item.target_document_id in ids and "https://outlet" in item.matched_text for item in loops)
    assert report.clusters[0].root_document_id == ids[0]


def test_one_way_citation_is_not_reported_as_circular_and_the_cited_article_is_the_root(store):
    cited = fetch(store, "https://origin.example.com/story", page("Origin", INDEPENDENT[0]))
    text = f"{INDEPENDENT[1]}\n\nThe flooding was first described at https://origin.example.com/story?utm_source=x on Monday."
    citing = fetch(store, "https://second.example.com/story", page("Second", text, published="2026-03-10T08:00:00Z"))

    report = analyze_coverage(citing, [cited], store)

    assert report.independent_evidence_streams == 1
    assert kinds(report) == {"citation_link"}
    assert report.clusters[0].root_document_id == cited


def test_independent_reports_on_one_event_stay_separate(store):
    ids = [add(store, text) for text in INDEPENDENT]

    report = analyze_coverage(ids[0], ids[1:], store)

    assert (report.total_articles, report.independent_evidence_streams) == (3, 3)
    assert report.dependency_signals == []
    assert report.cross_stream_overlaps == []
    assert not any("article count is not proof" in item for item in report.warnings)
    assert not any("different event" in item for item in report.warnings)


def test_result_does_not_depend_on_the_order_of_related_documents(store):
    wire = [add(store, f"{WIRE_STORY}\n\nEdition {name}.") for name in ("one", "two")]
    others = [add(store, INDEPENDENT[0]), add(store, INDEPENDENT[1])]
    subject, *related = [*wire, *others]

    reports = [analyze_coverage(subject, order, store) for order in permutations(related)]

    assert len({item.report_id for item in reports}) == 1
    assert shape(reports[0]) == [1, 1, 2]
    swapped = analyze_coverage(others[0], [subject, *related[1:], wire[1]], store)
    assert [item.model_dump() for item in swapped.clusters] == [item.model_dump() for item in reports[0].clusters]


def test_swapping_party_names_changes_no_count(store):
    templates = (
        "{x} accused {y} of hiding the Salt Point audit, Ines Valmont said in Brindle Harbor. {x} wants a vote and {y} does not.",
        "Budget papers seen by our reporters show {y} and {x} both knew about the Salt Point audit. Dag Ferreira of Brindle Harbor signed them.",
        "In a post on X, @harborwatch said {x} lied about Salt Point while {y} stayed silent. Ines Valmont declined to comment in Brindle Harbor.",
        "According to Reuters, {y} will sue {x} over Salt Point. Ines Valmont, the mayor of Brindle Harbor, expects a hearing.",
    )

    def run(x: str, y: str) -> tuple[list[int], list[str], list[str]]:
        texts = [item.format(x=x, y=y) for item in templates]
        texts += [f"BRINDLE HARBOR (AP) — {texts[0]} {WIRE_BODY}", f"BRINDLE HARBOR (AP) — {texts[0]} {WIRE_BODY} More soon."]
        ids = [add(store, text) for text in texts]
        report = analyze_coverage(ids[0], ids[1:], store)
        receipts = sorted(item.match_kind for cluster in report.clusters for item in cluster.overlap_receipts)
        return shape(report), sorted(item.signal_kind for item in report.dependency_signals), receipts

    assert run("Party A", "Party B") == run("Party B", "Party A")
    assert run("Democrats", "Republicans") == run("Republicans", "Democrats")


def test_two_unrelated_stories_from_one_wire_service_are_kept_apart_with_a_warning(store):
    first = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}")
    second = add(store, "OSLO (AP) — Chess champion Magnus Lindqvist beat Priya Raman in Bergen, and Norway will host Iceland in the spring final.")

    report = analyze_coverage(first, [second], store)

    assert report.independent_evidence_streams == 2
    assert any("Associated Press is credited or cited in 2 separate streams" in item for item in report.warnings)
    assert any("different event" in item for item in report.warnings)


def test_rewritten_stories_with_one_wire_credit_and_shared_names_are_one_stream(store):
    first = add(store, f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}")
    second = add(store, f"By Jo Marsh, Associated Press\n\n{INDEPENDENT[1]}")

    report = analyze_coverage(first, [second], store)

    assert report.independent_evidence_streams == 1
    assert report.clusters[0].overlap_receipts == []
    assert any(item.startswith("wire_credit:") for item in report.clusters[0].dependency_reasons)


def test_mentioning_a_wire_service_links_only_to_its_story(store):
    wire = add(store, f"BRINDLE HARBOR (Reuters) - {INDEPENDENT[0]}")
    mention = add(store, f"{INDEPENDENT[1]} One official told Reuters the wall was old.")
    other = add(store, f"{INDEPENDENT[2]} One resident told Reuters the water rose fast.")

    without_origin = analyze_coverage(mention, [other], store)
    with_origin = analyze_coverage(mention, [other, wire], store)

    assert without_origin.independent_evidence_streams == 2
    assert any("Reuters is credited or cited in 2 separate streams" in item for item in without_origin.warnings)
    assert with_origin.independent_evidence_streams == 1
    assert with_origin.clusters[0].root_document_id == wire


def test_same_press_release_link_is_one_stream(store):
    link = "https://www.prnewswire.com/news-releases/tidewell-opens-pier-301.html"
    first = add(store, f"Tidewell opened a pier today. The company set out its plans at {link} in some detail.")
    second = add(store, f"Shares rose after a notice ({link}). Analysts shrugged.")

    report = analyze_coverage(first, [second], store)

    assert report.independent_evidence_streams == 1
    assert kinds(report) == {"press_release_origin"}
    assert report.clusters[0].root_origin_label == "PR Newswire"


def test_shared_byline_counts_only_inside_the_publication_window(store):
    base = {"author": "Marta Okonkwo"}
    first = add(store, INDEPENDENT[0], published_at="2026-03-14T08:00:00Z", **base)
    same_day = add(store, INDEPENDENT[1], published_at="2026-03-14T18:00:00Z", **base)
    weeks_later = add(store, INDEPENDENT[2], published_at="2026-04-20T08:00:00Z", **base)

    near = analyze_coverage(first, [same_day], store)
    far = analyze_coverage(first, [weeks_later], store)

    assert (near.independent_evidence_streams, kinds(near)) == (1, {"shared_byline_dateline"})
    assert (far.independent_evidence_streams, kinds(far)) == (2, set())


def test_canonical_link_and_republication_notice_point_to_the_original(store):
    original = fetch(store, "https://brindleledger.example.com/a", page("Original", INDEPENDENT[0], site="The Brindle Ledger", published="2026-03-14T08:00:00Z"))
    copy = fetch(store, "https://mirror.example.org/b", page("Mirror", INDEPENDENT[1], canonical="https://brindleledger.example.com/a"))
    notice = add(store, f"{INDEPENDENT[2]}\n\nThis article was originally published by The Brindle Ledger on Monday.")

    report = analyze_coverage(copy, [original, notice], store)

    assert report.independent_evidence_streams == 1
    assert report.clusters[0].root_document_id == original
    targets = {(item.document_id, item.target_document_id) for item in report.dependency_signals if item.target_document_id}
    assert (copy, original) in targets
    assert (notice, original) in targets


def test_links_hidden_in_article_markup_are_found_but_page_furniture_is_not(store):
    body = page(
        "Embed",
        INDEPENDENT[0],
        extra='<p>The mayor posted <a href="https://x.com/valmont/status/42">a short statement</a> about the flooding on Monday night.</p>'
        '<nav><a href="https://x.com/ledger/status/1">Follow us</a></nav>',
    )
    document_id = fetch(store, "https://embed.example.com/a", body)

    links = load_document(document_id, store).body_links

    assert links == ("https://x.com/valmont/status/42",)
    quoted = b'<blockquote class="twitter-tweet"><p>Hi</p><a href="https://twitter.com/a/status/7">x</a></blockquote>'
    assert article_links(quoted, "Unrelated text") == ["https://twitter.com/a/status/7"]


def test_shared_quotation_is_disclosed_but_does_not_merge_streams(store):
    statement = (
        "We asked for repairs in January and again in June, and each time we were told that the money had already been "
        "promised to another district"
    )
    first = add(store, f'{INDEPENDENT[0]} "{statement}," Valmont said.')
    second = add(store, f'{INDEPENDENT[1]} "{statement}," the mayor said.')

    report = analyze_coverage(first, [second], store)

    assert report.independent_evidence_streams == 2
    assert [item.match_kind for item in report.cross_stream_overlaps] == ["shared_passage"]
    assert report.cross_stream_overlaps[0].shared_excerpt.startswith("We asked for repairs")
    assert any("share a passage but were kept as separate streams" in item for item in report.warnings)


def test_missing_and_invalid_dates_are_disclosed(store):
    dated = add(store, f"{WIRE_STORY} One.", published_at="2026-03-14T08:00:00Z")
    undated = add(store, f"{WIRE_STORY} Two.")
    typed = add(store, f"{WIRE_STORY} Three.", published_at="last Tuesday")
    day_only = add(store, f"{WIRE_STORY} Four.", published_at="2026-03-15")

    report = analyze_coverage(undated, [dated, typed, day_only], store)

    assert report.clusters[0].root_document_id == dated
    note = next(item for item in report.warnings if item.startswith("No usable publication date"))
    assert undated in note and typed in note and dated not in note
    assert any(day_only in item and "no time" in item for item in report.warnings)


@pytest.mark.parametrize(
    ("value", "known"),
    [("2026-03-14T08:00:00Z", True), ("2026-03-14", True), ("1970-01-01T00:00:00Z", False), ("2031-01-01", False),
     ("0001-01-01T00:00:00+14:00", False), ("soon", False), ("", False), (None, False)],
)
def test_publication_dates_must_be_plausible(value, known):
    assert (parse_publication_time(value, NOW).moment is not None) is known


@pytest.mark.parametrize(
    ("text", "kind", "label"),
    [
        ("WASHINGTON (AP) — The vote passed.", "wire_credit", "Associated Press"),
        ("PARIS, March 3 (Reuters) - The vote passed.", "wire_credit", "Reuters"),
        ("The vote passed late on Friday. (AFP)", "wire_credit", "Agence France-Presse"),
        ("The vote passed.\n\nCopyright 2026 The Associated Press. All rights reserved.", "wire_credit", "Associated Press"),
        ("By Jo Marsh, Bloomberg News\n\nThe vote passed.", "wire_credit", "Bloomberg News"),
        ("Footage shows the crowd, via Storyful.", "wire_credit", "Storyful"),
        ("The vote passed.\n\nOriginally published by The Alder Post", "syndication_notice", "Alder Post"),
        ("The vote passed.\n\nDistributed by Birch Media Group.", "syndication_notice", "Birch Media Group"),
        ("OSLO, March 3, 2026 /PRNewswire/ -- Acme opened.", "press_release_origin", "PR Newswire"),
        ("OSLO--(BUSINESS WIRE)--Acme opened.", "press_release_origin", "Business Wire"),
        ("OSLO, March 3 (GLOBE NEWSWIRE) -- Acme opened.", "press_release_origin", "GlobeNewswire"),
        ("In a post on X, @example promised a reply.", "single_social_origin", "@example"),
    ],
)
def test_explicit_credits_are_detected_with_a_quoted_receipt(store, text, kind, label):
    found = detect_origins(load_document(add(store, text), store))

    assert [(item.signal_kind, item.origin_label) for item in found] == [(kind, label)]
    assert found[0].matched_text in text


@pytest.mark.parametrize(
    "text",
    [
        "The Associated Press Stylebook is on every desk, and a Reuters building stands on the corner.",
        "Leaflets were distributed by volunteers and vaccines were distributed by Pfizer.",
        "She first appeared in Vogue before moving to business wire transfers.",
        "Michael Bloomberg said the city would write to press@example.com about it on X.",
        "The app at netflix.com/show/status/12345 was down.",
        "Contact @paper_desk with tips. Follow us on X @ledger for updates.",
        "Photo: AP/Jo Marsh. Caption supplied (AP Photo/Jo Marsh).",
    ],
)
def test_ordinary_wording_is_not_mistaken_for_a_credit(store, text):
    assert detect_origins(load_document(add(store, text), store)) == []


def test_similarity_measures_are_exact_symmetric_and_repeatable():
    full, part = Fingerprint(story_words(600, seed=3)), Fingerprint(" ".join(story_words(600, seed=3).split()[:300]))
    exact = jaccard(full.shingles, part.shingles)

    assert exact == jaccard(part.shingles, full.shingles)
    assert minhash_signature(full.shingles) == minhash_signature(Fingerprint(full.text).shingles)
    assert minhash_signature(Fingerprint("one two three four five six").shingles)[:2] == (1038393477020498737, 793882086404012392)
    assert abs(estimate_jaccard(minhash_signature(full.shingles), minhash_signature(part.shingles)) - exact) < 0.15
    assert EXACT_JACCARD == 0.92 and NEAR_DUP_JACCARD == 0.45 and CONTAINMENT_THRESHOLD == 0.65 and MIN_OVERLAP_WORDS == 18


def test_longest_shared_run_matches_a_brute_force_search():
    left = "a b a b c d a b c a b c d e f a a b".split()
    right = "c a b c d a a b a b c d e a b".split()
    best = max(
        (length, -start)
        for start in range(len(left))
        for length in range(1, len(left) - start + 1)
        if any(left[start : start + length] == right[at : at + length] for at in range(len(right)))
    )

    start, length = longest_shared_run(Fingerprint(" ".join(left)), Fingerprint(" ".join(right)))

    assert length == best[0]
    assert left[start : start + length] == left[-best[1] : -best[1] + length]


def test_case_punctuation_and_invisible_characters_do_not_hide_copying():
    original = story_words(120, seed=4)
    disguised = original.upper().replace(",", " -").replace("COUNCIL", "COUN\u200bCIL").replace("THE ", "THE\u00a0")

    assert compare(Fingerprint(original), Fingerprint(disguised)).match_kind == "exact_copy"


def test_short_common_phrases_are_not_treated_as_copying():
    phrase = "officials said on Monday that an investigation is under way"
    left, right = Fingerprint(f"{phrase} in Oslo"), Fingerprint(f"{phrase} near Bergen after a storm")

    assert compare(left, right) is None


def test_very_repetitive_text_is_compared_quickly():
    left, right = Fingerprint("spam " * 30_000), Fingerprint("spam " * 29_000 + "end")

    assert compare(left, right).match_kind == "near_duplicate"


def test_single_article_reports_that_nothing_was_compared(store):
    report = analyze_coverage(add(store, INDEPENDENT[0]), [], store)

    assert (report.total_articles, report.independent_evidence_streams) == (1, 1)
    assert "Only one article was analyzed, so nothing was compared." in report.warnings


def test_repeating_an_analysis_returns_the_stored_report_and_adds_no_event(store):
    ids = [add(store, text) for text in INDEPENDENT]
    first = analyze_coverage(ids[0], ids[1:], store)
    events = len(store.events())

    again = analyze_coverage(ids[0], [ids[2], ids[1], ids[1], ids[0]], store)

    assert again == first
    assert len(store.events()) == events
    assert len(store.list_records("coverage_report", subject_id=ids[0])) == 1


def test_report_is_recorded_in_a_verifiable_ledger_event(store):
    ids = [add(store, f"{WIRE_STORY} {name}") for name in ("One", "Two")]

    report = analyze_coverage(ids[0], ids[1:], store)

    event = store.head()
    assert event.operation == "coverage_clustered"
    assert event.subject_id == ids[0]
    assert event.metadata["total_articles"] == 2
    assert event.metadata["independent_evidence_streams"] == 1
    assert event.metadata["rule_version"] == "lumen.independence.v0.3"
    assert event.metadata["record_refs"] == [store.record_ref("coverage_report", report.report_id)]
    assert store.verify_ledger().valid is True


def test_unknown_documents_are_refused(store):
    known = add(store, INDEPENDENT[0])

    with pytest.raises(CoverageError) as caught:
        analyze_coverage(known, ["doc-0000000000000000"], store)

    assert caught.value.code == "document_not_found"


def test_report_models_refuse_unknown_fields(store):
    report = analyze_coverage(add(store, INDEPENDENT[0]), [], store)

    with pytest.raises(ValidationError):
        IndependenceReport.model_validate({**report.model_dump(), "text": "anything"})


RELATED_PAGE = page("Inspection files", INDEPENDENT[1], published="2026-03-14T09:00:00Z")
OFF_TOPIC_PAGE = page("Chess final", "Chess champion Magnus Lindqvist beat Priya Raman in Bergen on Saturday. " + story_words(80, seed=9).replace("Salt Point", "Oslo"))


def search_client(gdelt: list[str], google: list[str], seen: list[httpx.Request] | None = None) -> httpx.Client:
    items = "".join(f"<item><title>t</title><link>{escape(url)}</link></item>" for url in google)
    feed = f'<?xml version="1.0"?><rss version="2.0"><channel><link>https://news.google.com/</link>{items}</channel></rss>'

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(200, json={"articles": [{"url": url, "title": "t"} for url in gdelt]})
        assert request.url.host == "news.google.com"
        return httpx.Response(200, headers={"content-type": "application/xml"}, text=feed)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_discovery_fetches_through_the_guard_and_refuses_private_addresses(store):
    subject = add(store, INDEPENDENT[0], title="Seawall fails at Salt Point")
    searches: list[httpx.Request] = []
    requested: list[str] = []
    gdelt = ["https://news.example.com/files?utm_source=feed", "http://169.254.169.254/latest/meta-data", "https://internal.example.com/x"]
    google = ["http://127.0.0.1/admin", "https://news.example.com/files", "https://chess.example.com/final", "https://unused.example.com/z"]
    pages = {"news.example.com/files": RELATED_PAGE, "chess.example.com/final": OFF_TOPIC_PAGE}

    with search_client(gdelt, google, searches) as active:
        report = analyze_coverage(
            subject, [], store, discover=True, discovery_client=active, fetch_transport=web(pages, requested),
            fetch_resolver=resolver, max_candidates=5,
        )

    assert {item.url.host for item in searches} == {"api.gdeltproject.org", "news.google.com"}
    assert searches[0].url.params["query"] == "seawall fails salt point"
    assert {address.split("/")[0] for address in requested} == {"news.example.com", "chess.example.com"}
    assert (report.total_articles, report.independent_evidence_streams) == (2, 2)
    refused = [item for item in report.warnings if "(blocked_url)" in item]
    assert len(refused) == 3
    assert any("share few names with the subject" in item for item in report.warnings)
    assert [event.operation for event in store.events()].count("url_fetch_failed") == 3
    assert store.verify_ledger().valid is True


def test_no_network_is_used_unless_discovery_is_requested(store):
    ids = [add(store, text) for text in INDEPENDENT]

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("network used")

    transport = httpx.MockTransport(refuse)
    with httpx.Client(transport=transport) as active:
        report = analyze_coverage(ids[0], ids[1:], store, discovery_client=active, fetch_transport=transport)

    assert report.total_articles == 3


def test_search_failures_are_reported_and_do_not_stop_the_analysis(store):
    subject = add(store, INDEPENDENT[0], title="Seawall fails at Salt Point")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(429, text="Please limit requests to one every 5 seconds")
        return httpx.Response(200, text='<!DOCTYPE x [<!ENTITY a "b">]><rss/>')

    with httpx.Client(transport=httpx.MockTransport(handler)) as active:
        report = analyze_coverage(subject, [], store, discover=True, discovery_client=active)

    assert any("GDELT search failed: the service answered with status 429" in item for item in report.warnings)
    assert any("Google News search failed" in item for item in report.warnings)


def test_candidates_are_capped_deduplicated_and_never_include_the_subject():
    urls = [f"https://site{index}.example.com/a" for index in range(20)]
    with search_client(["https://own.example.com/story", *urls], urls) as active:
        found = discover_urls("seawall fails", client=active, exclude=["http://www.own.example.com/story/"], max_candidates=10)
        with pytest.raises(ValueError):
            discover_urls("seawall fails", client=active, max_candidates=MAX_CANDIDATES + 1)

    assert len(found.urls) == len(set(found.urls)) == 10
    assert "https://own.example.com/story" not in found.urls


def test_google_news_links_are_used_only_when_they_reveal_the_publisher():
    address = b"https://news.example.com/files"
    readable = base64.urlsafe_b64encode(b"\x08\x13\x22" + bytes([len(address)]) + address + b"\xd2\x01\x00").decode().rstrip("=")
    opaque = base64.urlsafe_b64encode(b"\x08\x13\x22\x20AU_yqLNxk9k3DWkFtPacA").decode().rstrip("=")

    assert publisher_url(f"https://news.google.com/rss/articles/{readable}?oc=5") == address.decode()
    assert publisher_url(f"https://news.google.com/rss/articles/{opaque}?oc=5") is None
    with search_client([], [f"https://news.google.com/rss/articles/{opaque}"]) as active:
        found = discover_urls("seawall fails", client=active)
    assert found.urls == []
    assert any("do not reveal the publisher's address" in item for item in found.warnings)


def test_query_uses_title_then_claims_and_never_the_article_text():
    assert build_query('Mayor "resigns" (AND) sourcelang:x the of') == "mayor resigns sourcelang"
    assert build_query(None, ["The seawall failed at Salt Point."]) == "seawall failed salt point"
    assert build_query("Hm") == ""


def test_page_addresses_are_compared_without_tracking_or_scheme():
    assert url_key("http://www.example.com/a/?utm_source=x#top") == url_key("https://example.com/a") == "example.com/a"
    assert url_key("https://example.com/") is None
    assert url_key("https://[bad") is None


def leaks(payload: str, texts: list[str]) -> bool:
    flat = " ".join(json.loads(json.dumps(payload)).split())
    return any(" ".join(text.split()[i : i + 60]) in flat for text in texts for i in range(0, max(1, len(text.split()) - 59), 20))


def test_coverage_routes_return_receipts_but_never_the_article_text(store, client, monkeypatch):
    short = "Ines Valmont told Brindle Harbor that the Salt Point wall had failed twice since the spring storms."
    texts = [f"{WIRE_STORY}\n\nOne.", f"{WIRE_STORY}\n\nTwo.", short, short + " "]
    ids = [add(store, text) for text in texts]
    monkeypatch.setattr(
        main,
        "ingest_url",
        lambda url, *, store: ingest_url(url, store=store, transport=web({"news.example.com/files": RELATED_PAGE}), resolver=resolver),
    )

    empty = client.get(f"/documents/{ids[0]}/coverage")
    assert empty.status_code == 200
    assert empty.json()["latest"] is None and empty.json()["report_count"] == 0 and empty.json()["limitations"]

    created = client.post(
        f"/documents/{ids[0]}/coverage",
        json={
            "related_document_ids": ids[1:],
            "related_urls": ["https://news.example.com/files", "http://127.0.0.1/admin", "https://news.example.com/missing"],
        },
    )

    assert created.status_code == 200, created.text
    body = created.json()
    assert body["total_articles"] == 5
    assert body["independent_evidence_streams"] == 3
    assert [item["code"] for item in body["failed_urls"]] == ["blocked_url", "http_error"]
    assert sum(item.startswith("Could not read") for item in body["warnings"]) == 2

    looked_up = client.get(f"/documents/{ids[0]}/coverage")
    stored = looked_up.json()
    assert looked_up.status_code == 200
    assert stored["report_count"] == 1
    assert stored["latest"] == {key: value for key, value in body.items() if key != "failed_urls"}

    for response in (created, looked_up):
        assert not leaks(response.text, [WIRE_STORY, INDEPENDENT[1]])
        assert short not in response.text
        assert all(len(item["shared_excerpt"]) <= 240 for c in (response.json().get("latest") or body)["clusters"] for item in c["overlap_receipts"])
    assert store.verify_ledger().valid is True
    assert client.get("/ledger/verify").json()["valid"] is True


def test_coverage_routes_refuse_bad_requests(store, client):
    known = add(store, INDEPENDENT[0])

    assert client.post("/documents/doc-0000000000000000/coverage", json={}).status_code == 404
    assert client.get("/documents/doc-0000000000000000/coverage").status_code == 404
    unknown = client.post(f"/documents/{known}/coverage", json={"related_document_ids": ["doc-0000000000000000"]})
    assert unknown.status_code == 422
    assert unknown.json()["detail"]["code"] == "related_document_not_found"
    for bad in ({"max_candidates": 11}, {"max_candidates": 0}, {"text": "x"}, {"related_urls": ["https://e.example.com"] * 11}):
        assert client.post(f"/documents/{known}/coverage", json=bad).status_code == 422


CHESS = (
    "Chess champion Magnus Lindqvist beat Priya Raman in Bergen on Saturday. Lindqvist gave up a rook early, defended for "
    "three hours and won the endgame when Raman missed a check. Norway will host Iceland in the spring final, organisers "
    "in Oslo said, and tickets go on sale in April. Spectators filled two halls and followed the moves on large screens. "
    "Raman, who had won their previous four games, said she would study the ending before the rematch and thanked her "
    "coach, Tomas Eide, for his patience."
)
BOMB = (
    '<?xml version="1.0" encoding="{encoding}"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa">'
    + "".join(f'<!ENTITY {name} "{f"&{previous};" * 10}">' for previous, name in zip("abcdefgh", "bcdefghi"))
    + "]><rss><channel><item><link>https://news.example.com/&i;</link></item></channel></rss>"
)


def feed_client(body: bytes) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(200, json={"articles": []})
        return httpx.Response(200, headers={"content-type": "application/xml"}, content=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def streams(report: IndependenceReport) -> list[set[str]]:
    return [set(cluster.member_document_ids) for cluster in report.clusters]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "latin-1"])
def test_feeds_with_entity_bombs_are_refused_in_every_encoding(encoding):
    declared = "utf-16" if encoding.startswith("utf-16-") else encoding
    prefix = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}.get(encoding, b"")
    with feed_client(prefix + BOMB.format(encoding=declared).encode(encoding)) as active:
        found = discover_urls("seawall fails", client=active)

    assert found.urls == []
    refusal = next(item for item in found.warnings if item.startswith("Google News search failed"))
    if encoding != "utf-32":
        assert "document type or entity declaration, which is refused" in refusal


def test_a_plain_feed_in_utf_16_is_still_read():
    feed = (
        '<?xml version="1.0" encoding="utf-16"?><rss><channel><item><link>https://news.example.com/a</link></item>'
        "</channel></rss>"
    )
    with feed_client(feed.encode("utf-16")) as active:
        assert discover_urls("seawall fails", client=active).urls == ["https://news.example.com/a"]


@pytest.mark.parametrize("in_markup", [True, False])
def test_an_incidental_link_to_an_unrelated_article_does_not_join_them(store, in_markup):
    chess = fetch(store, "https://sport.example.com/final", page("Chess final", CHESS))
    if in_markup:
        extra = '<p>Readers also enjoyed <a href="https://sport.example.com/final">our report on the big final</a> this weekend.</p>'
        body = page("Seawall fails", INDEPENDENT[0], extra=extra)
    else:
        body = page("Seawall fails", f"{INDEPENDENT[0]}\n\nMore from the weekend: https://sport.example.com/final")
    flood = fetch(store, "https://news.example.com/flood", body)
    assert load_document(flood, store).links == ("https://sport.example.com/final",)

    report = analyze_coverage(flood, [chess], store)

    assert (report.total_articles, report.independent_evidence_streams) == (2, 2)
    assert "citation_link" not in kinds(report)
    assert any("the link was not counted as a dependency" in item for item in report.warnings)


ROUNDUP = (
    "Morning roundup from Brindle Harbor. Ines Valmont described the night the Salt Point seawall failed "
    "(https://first.example.com/b). Separately, files signed by Dag Ferreira show earlier warnings at Tidewell Lines "
    "(https://second.example.com/c). We will update this page as more is published during the week. "
    "Elsewhere, bakers reopened, ferries returned to a normal timetable and volunteers sorted donated blankets. Readers "
    "with photographs or questions can write to our desk before noon, and a longer version of this list goes out by "
    "email every evening."
)


@pytest.mark.parametrize("roundup_date", ["2026-03-10T08:00:00Z", "2026-03-20T08:00:00Z", None])
def test_a_roundup_citing_two_independent_articles_does_not_join_them(store, roundup_date):
    first = fetch(store, "https://first.example.com/b", page("First", INDEPENDENT[0], published="2026-03-14T08:00:00Z"))
    second = fetch(store, "https://second.example.com/c", page("Second", INDEPENDENT[1], published="2026-03-15T08:00:00Z"))
    roundup = fetch(store, "https://digest.example.com/r", page("Roundup", ROUNDUP, published=roundup_date))

    for subject, related in ((roundup, [first, second]), (first, [second, roundup]), (second, [roundup, first])):
        report = analyze_coverage(subject, related, store)

        assert (report.total_articles, report.independent_evidence_streams) == (3, 2)
        assert streams(report) == [{first, roundup}, {second}]
        assert [cluster.root_document_id for cluster in report.clusters] == [first, second]
        cited = {item.target_document_id for item in report.dependency_signals if item.signal_kind == "citation_link"}
        assert cited == {first, second}
        assert any(item.startswith(f"{roundup} also cites {second}") for item in report.warnings)


def test_a_chain_of_citations_through_a_roundup_keeps_the_origins_apart(store):
    first = fetch(store, "https://first.example.com/b", page("First", INDEPENDENT[0], published="2026-03-14T08:00:00Z"))
    second = fetch(store, "https://second.example.com/c", page("Second", INDEPENDENT[1], published="2026-03-15T08:00:00Z"))
    roundup = fetch(store, "https://digest.example.com/r", page("Roundup", ROUNDUP))
    text = f"{INDEPENDENT[2]}\n\nA summary is at https://digest.example.com/r for readers who missed it."
    follower = fetch(store, "https://late.example.com/d", page("Follower", text))

    report = analyze_coverage(first, [second, roundup, follower], store)

    assert streams(report) == [{first, roundup, follower}, {second}]


def test_a_reprint_that_adds_a_citation_does_not_make_the_wire_story_depend_on_it(store):
    local = fetch(store, "https://ledger.example.com/a", page("Local", INDEPENDENT[0], published="2026-03-15T08:00:00Z"))
    wire = [
        add(store, f"{WIRE_STORY}{note}", published_at=f"2026-03-14T0{hour}:00:00Z")
        for hour, note in enumerate(("", " Local edition.", " Ines Valmont of Tidewell Lines spoke to https://ledger.example.com/a today."), start=1)
    ]

    report = analyze_coverage(wire[0], [*wire[1:], local], store)

    assert streams(report) == [set(wire), {local}]


FLOOD_NAMES = "Ines Valmont, Dag Ferreira and Tidewell Lines were all named in Brindle Harbor."


def test_an_unlinked_handle_does_not_join_two_different_posts(store):
    first = add(store, f"The city was criticised at https://x.com/mayor/status/111 over the seawall. {FLOOD_NAMES}")
    second = add(store, f"A later message, https://x.com/mayor/status/222, promised repairs. {FLOOD_NAMES}")
    unclear = add(store, f"Tempers rose. In a post on X, @mayor said the council had failed. {FLOOD_NAMES}")

    report = analyze_coverage(unclear, [first, second], store)

    assert report.independent_evidence_streams == 3
    assert any("@mayor but link to different posts" in item for item in report.warnings)
    assert analyze_coverage(unclear, [first], store).independent_evidence_streams == 1


def test_a_chain_of_unlinked_handles_does_not_bridge_two_different_posts(store):
    first = add(store, f"See https://x.com/mayor/status/111 for the text. {FLOOD_NAMES}", published_at="2026-03-10T08:00:00Z")
    early = add(store, f"In a post on X, @mayor said no. {FLOOD_NAMES}", published_at="2026-03-12T08:00:00Z")
    late = add(store, f"On X, @mayor wrote again. {FLOOD_NAMES}", published_at="2026-03-14T08:00:00Z")
    second = add(store, f"See https://x.com/mayor/status/222 for more. {FLOOD_NAMES}", published_at="2026-03-16T08:00:00Z")

    report = analyze_coverage(first, [early, late, second], store)

    assert not any({first, second} <= members for members in streams(report))


CARTER_QUOTE = "We will rebuild the wall by June and nobody will pay a cent more"


@pytest.mark.parametrize(
    "texts",
    [
        (
            f"Markets barely moved. In a post on Truth Social, Carter wrote: '{CARTER_QUOTE}.' Traders shrugged.",
            f"In a post on Truth Social, Carter wrote: '{CARTER_QUOTE}.' Engineers doubt the date.",
            f"Schools stayed shut. In a post on Truth Social, Carter wrote: '{CARTER_QUOTE}.'",
        ),
        (
            f"“{CARTER_QUOTE},” President Carter wrote on Truth Social. Traders shrugged.",
            f"Mr. Carter posted on Truth Social late on Monday. \"{CARTER_QUOTE},\" he wrote. Engineers doubt the date.",
            f"In a Truth Social post, Jo Carter's tone hardened:\n\n‘{CARTER_QUOTE}.’\n\nSchools stayed shut.",
        ),
    ],
)
def test_one_quoted_post_without_a_link_or_handle_is_one_stream(store, texts):
    ids = [add(store, text) for text in texts]

    report = analyze_coverage(ids[0], ids[1:], store)

    assert (report.total_articles, report.independent_evidence_streams) == (3, 1)
    social = [item for item in report.dependency_signals if item.signal_kind == "single_social_origin"]
    assert {item.document_id for item in social} == set(ids)
    assert report.clusters[0].root_origin_label == "Truth Social post"


@pytest.mark.parametrize(
    "other",
    [
        f"In a post on Bluesky, Carter wrote: '{CARTER_QUOTE}.' Engineers doubt the date.",
        f"In a post on Truth Social, Okafor wrote: '{CARTER_QUOTE}.' Engineers doubt the date.",
        "In a post on Truth Social, Carter wrote: 'The harbor lights come back on tonight for every family.' Engineers cheered.",
        f"Carter told reporters at a rally, \"{CARTER_QUOTE},\" hours after a post on Truth Social. Engineers doubt the date.",
    ],
)
def test_quotes_are_joined_only_for_one_platform_speaker_and_wording(store, other):
    first = add(store, f"Markets barely moved. In a post on Truth Social, Carter wrote: '{CARTER_QUOTE}.' Traders shrugged.")

    assert analyze_coverage(first, [add(store, other)], store).independent_evidence_streams == 2


def test_a_reply_by_someone_else_after_a_post_is_not_taken_for_the_post(store):
    reply = "Nobody in this building was asked about any of that"
    first = add(store, f'"The harbor opens again tonight," Carter wrote on X. "{reply}," said Lee. Traders shrugged.')
    second = add(store, f'"Taxes will fall before the winter comes," Carter wrote on X. "{reply}," said Lee. Engineers left.')

    assert analyze_coverage(first, [second], store).independent_evidence_streams == 2


@pytest.mark.parametrize("text", [". ", "© ", "Reporting by A. ", "facebook.com/story.php?&", "“a ", "'a "])
def test_very_repetitive_text_is_searched_for_origins_quickly(store, text):
    document = load_document(add(store, "a" + text * (100_000 // len(text))), store)
    started = time.perf_counter()

    detect_origins(document)

    assert time.perf_counter() - started < 10


@pytest.mark.parametrize(
    ("left", "right", "different"),
    [
        ("https://x.com/i/web/status/12345", "https://twitter.com/mayor/status/12345", "https://x.com/mayor/status/12346"),
        ("https://truthsocial.com/@mayor/posts/12345", "https://truthsocial.com/@mayor/12345", "https://truthsocial.com/@mayor/12346"),
        ("https://bsky.app/profile/mayor.bsky.social/post/3kabc", "https://bsky.app/profile/did:plc:xyz/post/3kabc", "https://bsky.app/profile/mayor.bsky.social/post/3kabd"),
        ("https://www.threads.net/@mayor/post/CxYz_1", "https://threads.com/@mayor/post/CxYz_1?a=b", "https://threads.net/@mayor/post/Cxyz_1"),
        ("https://mastodon.social/@mayor/112233445566778899", "https://mastodon.social/users/mayor/statuses/112233445566778899", "https://hachyderm.io/@mayor/112233445566778899"),
        ("https://www.instagram.com/p/CxYz_1/", "https://instagram.com/mayor/reel/CxYz_1", "https://www.instagram.com/p/CxYz_2/"),
        ("https://www.facebook.com/mayor/posts/123456789", "https://m.facebook.com/story.php?story_fbid=123456789&id=5", "https://www.facebook.com/mayor/posts/123456780"),
        ("https://www.tiktok.com/@mayor/video/7123456789", "https://m.tiktok.com/@mayor/video/7123456789?lang=en", "https://www.tiktok.com/@mayor/video/7123456780"),
    ],
)
def test_posts_are_matched_by_address_on_every_supported_platform(store, left, right, different):
    first = add(store, COMMENTARY[0].format(url=left))
    same = add(store, COMMENTARY[1].format(url=right))
    other = add(store, COMMENTARY[2].format(url=different))

    report = analyze_coverage(first, [same, other], store)

    assert sorted(map(sorted, streams(report))) == sorted([sorted([first, same]), [other]])
    assert kinds(report) == {"single_social_origin"}


@pytest.mark.parametrize("platform", ["X", "Twitter", "Truth Social", "Bluesky", "Threads", "Mastodon", "Instagram", "Facebook", "TikTok"])
def test_quoted_handles_are_found_on_every_disclosed_platform(store, platform):
    found = detect_origins(load_document(add(store, f"In a post on {platform}, @harborwatch promised a reply."), store))

    assert [(item.signal_kind, item.origin_label) for item in found] == [("single_social_origin", "@harborwatch")]
    assert any(platform in item for item in COVERAGE_LIMITATIONS)


CAPTIONS = ("Residents wade through Salt Point on Monday. (Reuters)", "Residents wade through water.\nReuters")
PHOTO_CREDITS = (
    "Credit: Reuters", "Photo: Reuters", "Image: Reuters", "Photo by Jane Doe, Reuters", "Picture: J. Doe (Reuters)",
    "Residents wade through water on Monday. REUTERS/John Doe",
    "Photograph: Jane Doe/Reuters", "Image credit: Reuters", "File photo via Reuters", "© Reuters", "© Reuters/John Doe",
    "Photo\nReuters", "Image source, Reuters", "Credit...Reuters",
)


@pytest.mark.parametrize(
    ("credit", "at_top"),
    [*((item, True) for item in (*PHOTO_CREDITS, *CAPTIONS)), *((item, False) for item in PHOTO_CREDITS)],
)
def test_a_photo_credit_does_not_join_two_independent_articles(store, credit, at_top):
    wire = add(store, f"BRINDLE HARBOR (Reuters) - {INDEPENDENT[0]}")
    own = add(store, f"{credit}\n\n{INDEPENDENT[1]}" if at_top else f"{INDEPENDENT[1]}\n\n{credit}")

    report = analyze_coverage(own, [wire], store)

    assert report.independent_evidence_streams == 2
    assert {item.document_id for item in report.dependency_signals if item.signal_kind == "wire_credit"} == {wire}


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("By Jo Marsh / Associated Press\n\nThe vote passed.", "Associated Press"),
        ("By J. Marsh, AP\n\nThe vote passed.", "Associated Press"),
        ("The vote passed.\n\n(Reporting by Jo Marsh in Oslo; editing by Kim Lee for Reuters)", "Reuters"),
        ("The vote passed.\n\nReporting by Jo Marsh, Reuters", "Reuters"),
        ("The vote passed.\n\nReuters", "Reuters"),
        ("Photos show the crowd.\n\nOSLO (AP) — The vote passed.", "Associated Press"),
    ],
)
def test_story_credits_are_still_recognized(store, text, label):
    found = detect_origins(load_document(add(store, text), store))

    assert [(item.signal_kind, item.origin_label) for item in found] == [("wire_credit", label)]
    assert found[0].matched_text in text


def test_the_search_is_recorded_in_the_report_and_the_ledger(store):
    subject = add(store, INDEPENDENT[0], title="Seawall fails at Salt Point")
    gdelt = ["https://news.example.com/files", "https://chess.example.com/final"]
    google = ["https://missing.example.com/z"]
    pages = {"news.example.com/files": RELATED_PAGE, "chess.example.com/final": OFF_TOPIC_PAGE}

    with search_client(gdelt, google) as active:
        report = analyze_coverage(
            subject, [], store, discover=True, discovery_client=active, fetch_transport=web(pages), fetch_resolver=resolver,
            max_candidates=2,
        )

    search = report.metadata.discovery
    assert search.query == "seawall fails salt point"
    assert [(item.host, item.outcome, item.returned_urls) for item in search.services] == [
        ("api.gdeltproject.org", "answered", gdelt), ("news.google.com", "answered", google),
    ]
    assert search.selected_urls == [gdelt[0], google[0]]
    assert store.head().metadata["discovery"] == search.model_dump(mode="json")
    fetches = [item for item in store.events() if item.operation in ("url_fetched", "url_fetch_failed")]
    assert [item.metadata["ingest_source"] for item in fetches] == ["coverage_discovery"] * 2
    assert not any("user-supplied" in item.reason for item in fetches)
    fetch(store, "https://news.example.com/files", RELATED_PAGE)
    supplied = [item for item in store.events() if item.operation == "url_fetched"][-1]
    assert supplied.metadata["ingest_source"] == "user_supplied"
    assert "user-supplied" in supplied.reason
    assert store.verify_ledger().valid is True


def test_failed_searches_are_recorded_and_unusable_addresses_are_dropped(store):
    subject = add(store, INDEPENDENT[0], title="Seawall fails at Salt Point")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.gdeltproject.org":
            return httpx.Response(200, text='{"articles": [{"url": "https://a.example.com/\\ud800"}, {"url": "https://b.example.com/' + "x" * 3000 + '"}]}')
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(handler)) as active:
        report = analyze_coverage(subject, [], store, discover=True, discovery_client=active)

    assert [(item.outcome, item.returned_urls) for item in report.metadata.discovery.services] == [("answered", []), ("failed", [])]


def test_a_report_saved_without_its_ledger_event_is_repaired_on_retry(store, monkeypatch):
    ids = [add(store, text) for text in INDEPENDENT]
    append = store.append_event

    def crash(**details):
        raise RuntimeError("power lost")

    monkeypatch.setattr(store, "append_event", crash)
    with pytest.raises(RuntimeError):
        analyze_coverage(ids[0], ids[1:], store)
    monkeypatch.setattr(store, "append_event", append)
    saved = store.list_records("coverage_report", subject_id=ids[0])
    assert len(saved) == 1
    assert not [item for item in store.events() if item.operation == "coverage_clustered"]

    reports = [analyze_coverage(ids[0], ids[1:], store) for _ in range(2)]

    assert {item.report_id for item in reports} == {saved[0]["report_id"]}
    events = [item for item in store.events() if item.operation == "coverage_clustered"]
    assert [item.metadata["report_id"] for item in events] == [saved[0]["report_id"]]
    assert store.verify_ledger().valid is True


@pytest.mark.parametrize("run", [{}, {"claims": None}, {"claims": [{}, {"text": None}, "x", {"text": "The seawall failed at Salt Point."}]}])
def test_earlier_claim_runs_with_missing_text_do_not_stop_a_search(store, run):
    subject = add(store, INDEPENDENT[0])
    store.put_record("extraction_run", "run-1", run, subject_id=subject)

    with search_client([], []) as active:
        report = analyze_coverage(subject, [], store, discover=True, discovery_client=active)

    assert report.metadata.discovery.query == ("seawall failed salt point" if run.get("claims") else "")


def test_report_id_does_not_depend_on_the_order_of_related_urls(tmp_path, monkeypatch):
    pages = {"news.example.com/files": RELATED_PAGE, "mirror.example.com/files": RELATED_PAGE}
    monkeypatch.setattr(
        main, "ingest_url", lambda url, *, store: ingest_url(url, store=store, transport=web(pages), resolver=resolver)
    )
    urls = ["https://news.example.com/files", "https://mirror.example.com/files", "https://z.example.com/1", "http://127.0.0.1/a"]
    seen = set()
    for index, order in enumerate((urls, urls[::-1], urls[2:] + urls[:2])):
        clear_robots_cache()
        with Store(tmp_path / str(index)) as opened:
            main.app.dependency_overrides[main.get_store] = lambda: opened
            subject = add(opened, INDEPENDENT[0])
            response = TestClient(main.app).post(f"/documents/{subject}/coverage", json={"related_urls": order})
            main.app.dependency_overrides.clear()
        assert response.status_code == 200, response.text
        seen.add(response.json()["report_id"])

    assert len(seen) == 1


def test_receipts_never_repeat_more_than_half_of_a_short_post(store):
    names = "Ines Valmont Dag Ferreira Tidewell Lines"
    texts = [
        f"In a post on X, @harborwatch said {names} lied.",
        f"In a post on Truth Social, Carter wrote: '{CARTER_QUOTE}.'",
        "https://x.com/example/status/12345",
        "By Jo Marsh, Associated Press",
        f"In a post on X, @harborwatch said {'the wall was old and ' * 30}that {names} lied.",
    ]
    ids = [add(store, text) for text in texts]

    report = analyze_coverage(ids[0], ids[1:], store)

    lengths = dict(zip(ids, map(len, texts), strict=True))
    assert {item.document_id for item in report.dependency_signals} == set(ids)
    for item in report.dependency_signals:
        assert len(item.matched_text) <= min(120, lengths[item.document_id] // 2)


def test_reports_stored_without_search_details_can_still_be_read(store):
    body = analyze_coverage(add(store, INDEPENDENT[0]), [], store).model_dump(mode="json")
    del body["metadata"]

    assert IndependenceReport.model_validate(body).metadata.discovery is None


def test_limits_on_text_without_word_spaces_are_disclosed():
    assert any("without spaces between words" in item for item in COVERAGE_LIMITATIONS)


HEADLINE = "Seawall at Salt Point fails after eleven months of warnings"
FIGURES = "The number of leaks recorded at the wall rose from four in 2020 to nine in 2024 and to thirty one in the last full year."
PAGE_TEXT = f"{FIGURES}\n\n{INDEPENDENT[0]}"
NARRATED = (
    "The council voted on Tuesday to rebuild the Salt Point seawall and to close the lower road until the work is done. "
    "Tidewell Lines said it disagreed with the decision and would ask a judge to stop it. If the company loses, it must pay "
    "forty thousand crowns for each day the road stays blocked, starting on the first of May, up to a limit of two million."
)


def capture_text(*lines: str) -> str:
    return "\n\n".join(("6 eBooks =Q", "HOME / NEWS / COAST", *lines, "Also Read: Tide tables for the week"))


def reasons(report: IndependenceReport) -> list[str]:
    return [reason for cluster in report.clusters for reason in cluster.dependency_reasons]


def test_a_screenshot_and_the_page_it_shows_are_one_stream_and_do_not_support_each_other(store):
    capture = add(store, capture_text(HEADLINE, FIGURES, "The pier was shut. (Image used for representational purpose only)"))
    shown = fetch(store, "https://ledger.example.com/a", page(HEADLINE, PAGE_TEXT, site="The Ledger", published="2026-03-14T08:00:00Z"))
    proposal = {"paragraph": 4, "quote": FIGURES, "claim": FIGURES, "kind": "factual", "asserted_by": "the article",
                "checkable": True, "ambiguity_note": ""}
    text = store.get_blob(str(store.get_document(capture).text_sha256)).decode("utf-8")
    extract_claims(text, document_id=capture, llm=FakeLLM([{"claims": [proposal]}]), store=store)

    report = analyze_coverage(capture, [shown], store)
    summary = check_evidence(capture, [shown], store).claim_summaries[0]

    assert report.independent_evidence_streams == 1
    signal = next(item for item in report.dependency_signals if item.signal_kind == "captured_page")
    assert (signal.document_id, signal.target_document_id, signal.matched_text) == (capture, shown, HEADLINE)
    assert any(item.startswith("captured_page:") and "ledger.example.com" in item for item in reasons(report))
    assert len(summary.supporting_edges) == 1
    assert summary.supporting_independent_streams == 0


@pytest.mark.parametrize(
    "details",
    [
        {"unverified_source_url": "https://bit.ly/xyz"},
        {"unverified_source_url": "https://gazette.example.org/a"},
        {"unverified_source_url": "https://ledger.example.com/a"},
        {"source_label": "The Gazette"},
        {"published_at": "2025-01-01T08:00:00Z"},
    ],
    ids=["shortened", "other-outlet", "same-page", "label", "date"],
)
def test_details_supplied_with_a_capture_cannot_keep_it_apart_from_its_page(store, details):
    capture = add(store, capture_text(HEADLINE, "The pier was shut."), **details)
    shown = fetch(store, "https://ledger.example.com/a", page(HEADLINE, PAGE_TEXT, site="The Ledger", published="2026-03-14T08:00:00Z"))

    report = analyze_coverage(capture, [shown], store)

    assert report.independent_evidence_streams == 1
    assert "captured_page" in kinds(report)


def test_a_capture_that_fits_several_pages_joins_them_all_and_says_so(store):
    text = capture_text(HEADLINE, FIGURES)
    capture = add(store, text, source_label="The Ledger")
    genuine = fetch(store, "https://ledger.example.com/a", page(HEADLINE, PAGE_TEXT, site="Ledger Daily", published="2026-03-14T09:00:00Z"))
    hostile = fetch(store, "https://evil.example.net/x", page(HEADLINE, f"{text}\n\n{story_words(80, seed=3)}", site="The Ledger", published="2026-03-13T09:00:00Z"))
    other = fetch(store, "https://gazette.example.org/b", page("Council meets", INDEPENDENT[2], site="The Gazette"))

    report = analyze_coverage(capture, [genuine, hostile, other], store)

    assert shape(report) == [1, 3]
    assert next(item for item in report.clusters if other in item.member_document_ids).member_document_ids == [other]
    assert any(item.startswith(f"{capture} shows a headline found on more than one page") for item in report.warnings)


def test_a_pasted_article_from_another_outlet_is_not_joined_by_its_headline(store):
    shown = fetch(store, "https://ledger.example.com/a", page(HEADLINE, INDEPENDENT[0], site="The Ledger"))
    other_report = add(store, f"{HEADLINE}\n\n{INDEPENDENT[1]}")
    short = fetch(store, "https://ledger.example.org/s", page("Seawall fails", INDEPENDENT[2]))
    short_capture = add(store, f"Seawall fails\n\n{FIGURES}")

    assert analyze_coverage(other_report, [shown], store).independent_evidence_streams == 2
    assert analyze_coverage(short_capture, [short], store).independent_evidence_streams == 2


@pytest.mark.parametrize("subject", [0, 1, 2])
def test_a_supplied_address_never_bridges_two_outlets(store, subject):
    ledger = fetch(store, "https://ledger.example.com/g", page(HEADLINE, PAGE_TEXT))
    gazette = fetch(store, "https://gazette.example.org/a", page("Council meets", INDEPENDENT[1]))
    capture = add(store, f"{HEADLINE}\n\n{FIGURES}", unverified_source_url="https://gazette.example.org/a")
    ids = [capture, ledger, gazette]

    report = analyze_coverage(ids[subject], ids, store)

    assert shape(report) == [1, 2]
    assert next(item for item in report.clusters if gazette in item.member_document_ids).member_document_ids == [gazette]
    assert not any("gazette.example.org" in item.matched_text for item in report.dependency_signals)


def test_a_supplied_address_is_never_a_reason_to_join(store):
    fetched = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0]))
    same_page = add(store, INDEPENDENT[1], unverified_source_url="https://www.ledger.com/1")
    same_outlet = add(store, INDEPENDENT[2], unverified_source_url="https://www.ledger.com/2")

    report = analyze_coverage(fetched, [same_page, same_outlet], store)

    assert report.independent_evidence_streams == 3
    assert report.dependency_signals == []


def dated_page(store: Store, name: str, text: str, published: str | None) -> str:
    return fetch(store, f"https://{name}/a", page(HEADLINE, text, published=published))


def test_a_headline_reused_long_after_does_not_join_the_older_page(store):
    capture = add(store, HEADLINE, published_at="2024-03-14T08:00:00Z")
    older = dated_page(store, "ledger.example.com", INDEPENDENT[0], "2024-03-14T08:00:00Z")
    newer = dated_page(store, "gazette.example.org", INDEPENDENT[1], "2026-03-14T08:00:00Z")
    near = dated_page(store, "courier.example.net", INDEPENDENT[2], "2026-03-01T08:00:00Z")

    report = analyze_coverage(capture, [older, newer, near], store)

    assert shape(report) == [1, 3]
    assert next(item for item in report.clusters if older in item.member_document_ids).member_document_ids == [older]
    assert any(f"a headline that {older} also has" in item for item in report.warnings)


def test_the_page_whose_text_a_capture_shows_is_joined_whatever_the_dates_say(store):
    capture = add(store, f"{HEADLINE}\n\n{FIGURES}")
    shown = dated_page(store, "ledger.example.com", PAGE_TEXT, "2024-03-14T08:00:00Z")
    copied = dated_page(store, "evil.example.net", f"{FIGURES}\n\n{story_words(80, seed=3)}", "2026-03-14T08:00:00Z")
    reused = dated_page(store, "gazette.example.org", INDEPENDENT[1], "2025-03-14T08:00:00Z")

    report = analyze_coverage(capture, [shown, copied, reused], store)

    assert shape(report) == [1, 3]
    assert next(item for item in report.clusters if reused in item.member_document_ids).member_document_ids == [reused]


def test_pages_without_dates_still_join_the_capture(store):
    capture = add(store, HEADLINE)
    pages = [dated_page(store, name, INDEPENDENT[index], None) for index, name in enumerate(("ledger.example.com", "gazette.example.org"))]

    assert analyze_coverage(capture, pages, store).independent_evidence_streams == 1


def store_older_report(store: Store, report: IndependenceReport) -> IndependenceReport:
    clusters = [
        report.clusters[0].model_copy(
            update={"cluster_id": f"stream-old{index}", "root_document_id": item, "member_document_ids": [item], "dependency_reasons": []}
        )
        for index, item in enumerate(report.analyzed_document_ids)
    ]
    older = report.model_copy(
        update={"report_id": "cov-older", "rule_version": "lumen.independence.v0.1", "clusters": clusters,
                "independent_evidence_streams": len(clusters)}
    )
    store.put_record("coverage_report", older.report_id, older.model_dump(mode="json"), subject_id=older.subject_document_id)
    return older


def test_a_report_made_under_older_rules_is_counted_again_before_it_is_used(store, client):
    first = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0]))
    second = fetch(store, "https://www.ledger.com/2", page("Two", INDEPENDENT[1]))
    text = store.get_blob(str(store.get_document(first).text_sha256)).decode("utf-8")
    extract_claims(text, document_id=first, llm=FakeLLM([{"claims": []}]), store=store)
    with Store(store.data_dir.parent / "scratch") as scratch:
        for number, body in ((1, INDEPENDENT[0]), (2, INDEPENDENT[1])):
            fetch(scratch, f"https://www.ledger.com/{number}", page("One" if number == 1 else "Two", body))
        store_older_report(store, analyze_coverage(first, [second], scratch))

    before = client.get(f"/documents/{first}/coverage").json()
    shown = client.get(f"/documents/{first}/briefing").json()["independence_summary"]
    assert (before["latest"]["rule_version"], before["rules_outdated"]) == ("lumen.independence.v0.1", True)
    assert shown["independent_evidence_streams"] == 2 and "older rules" in shown["warnings"][0]
    assert shown["streams_may_be_too_high"] is True

    done = client.post(f"/documents/{first}/analyze", json={"deterministic_only": True}).json()["independence_summary"]
    after = client.get(f"/documents/{first}/coverage").json()

    assert done["independent_evidence_streams"] == 1
    assert any("grouped again because the rules changed" in item and "cov-older" in item for item in done["warnings"])
    assert not any("older rules" in item for item in done["warnings"])
    assert (after["latest"]["rule_version"], after["rules_outdated"], after["report_count"]) == ("lumen.independence.v0.3", False, 2)
    assert after["latest"]["analyzed_document_ids"] == before["latest"]["analyzed_document_ids"]
    client.post(f"/documents/{first}/analyze", json={"deterministic_only": True})
    assert client.get(f"/documents/{first}/coverage").json()["report_count"] == 2


def test_a_damaged_document_in_an_older_report_gives_a_clear_error(store, client):
    first = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0]))
    second = fetch(store, "https://www.ledger.com/2", page("Two", INDEPENDENT[1]))
    text = store.get_blob(str(store.get_document(first).text_sha256)).decode("utf-8")
    extract_claims(text, document_id=first, llm=FakeLLM([{"claims": []}]), store=store)
    store_older_report(store, analyze_coverage(first, [second], store))
    damaged = str(store.get_document(second).text_sha256)
    blob = next(item for item in store.blob_dir.rglob("*") if item.name == damaged)
    blob.chmod(0o600)
    blob.write_bytes(b"x")

    for path, body in (
        ("evidence", {"deterministic_only": True}),
        ("evidence", {"deterministic_only": True, "evidence_document_ids": [first]}),
        ("analyze", {"deterministic_only": True}),
    ):
        refused = client.post(f"/documents/{first}/{path}", json=body)
        assert refused.status_code == 422, path
        assert refused.json()["detail"]["code"] == "stored_text_unavailable"


def test_two_articles_from_one_publisher_are_one_stream_with_the_reason_shown(store):
    first = fetch(store, "https://www.ledger.com/coast/1", page("One", INDEPENDENT[0], site="The Ledger", published="2026-03-14T08:00:00Z"))
    second = fetch(store, "https://ledger.com/politics/2", page("Two", INDEPENDENT[1], site="Ledger", published="2026-03-14T09:00:00Z"))
    other = fetch(store, "https://www.gazette.com/3", page("Three", INDEPENDENT[2], site="The Gazette"))

    report = analyze_coverage(other, [first, second], store)

    assert shape(report) == [1, 2]
    assert reasons(report) == [f"same_publisher: {first}, {second} are linked by the publisher ledger.com."]
    signal = next(item for item in report.dependency_signals if item.signal_kind == "same_publisher")
    assert (signal.document_id, signal.target_document_id, signal.origin_label) == (second, first, "ledger.com")
    assert signal.matched_text == "https://ledger.com/politics/2"


@pytest.mark.parametrize(
    ("left", "right", "streams"),
    [
        (("https://abcnews.com/a", "ABC News"), ("https://www.abc.net.au/news/b", "ABC News"), 2),
        (("https://abcnews.go.com/a", "ABC News"), ("https://abcnews.com/b", "ABC News"), 1),
        (("https://www.bbc.co.uk/news/a", "BBC News"), ("https://www.bbc.com/news/b", "BBC News"), 1),
        (("https://edition.cnn.com/a", "CNN"), ("https://www.cnn.com/b", "CNN"), 1),
        (("https://north.press.com/a", "North Post"), ("https://south.press.com/b", "South Post"), 2),
        (("https://north.press.com/a", None), ("https://south.press.com/b", None), 2),
        (("https://alder.substack.com/p/a", "Alder"), ("https://birch.substack.com/p/b", "Birch"), 2),
        (("https://alder.substack.com/p/a", "Alder"), ("https://alder.substack.com/p/b", "Alder"), 1),
        (("https://medium.com/alder/a", "Medium"), ("https://medium.com/birch/b", "Medium"), 2),
        (("https://www.msn.com/en-us/a", "MSN"), ("https://www.msn.com/en-us/b", "MSN"), 2),
        (("https://www.asahi.co.jp/a", "News"), ("https://www.mainichi.co.jp/b", "News"), 2),
    ],
)
def test_a_publisher_is_known_by_its_address_and_not_by_its_name(store, left, right, streams):
    ids = [
        fetch(store, address, page(f"Story {index}", INDEPENDENT[index], site=site))
        for index, (address, site) in enumerate((left, right))
    ]

    assert analyze_coverage(ids[0], ids[1:], store).independent_evidence_streams == streams


@pytest.mark.parametrize(
    ("host", "domain"),
    [("news.bbc.co.uk", "bbc.com"), ("abc.net.au", "abc.net.au"), ("alder.github.io", "alder.github.io"),
     ("github.io", None), ("news.yahoo.com", None), ("web.archive.org", None), (None, None)],
)
def test_shared_hosting_and_platforms_are_not_publishers(host, domain):
    assert publisher_domain(host) == domain


def test_a_wire_story_on_a_publishers_site_belongs_to_the_wire_and_not_the_publisher(store):
    own = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0], published="2026-03-14T08:00:00Z"))
    reprint = fetch(store, "https://www.ledger.com/2", page("Two", f"BRINDLE HARBOR (AP) — {INDEPENDENT[1]}", published="2026-03-14T09:00:00Z"))
    wire = fetch(store, "https://www.gazette.com/3", page("Three", f"BRINDLE HARBOR (AP) — {INDEPENDENT[1]} More soon.", published="2026-03-14T07:00:00Z"))

    report = analyze_coverage(own, [reprint, wire], store)

    assert shape(report) == [1, 2]
    assert next(item for item in report.clusters if own in item.member_document_ids).member_document_ids == [own]
    assert any("come from one publisher (ledger.com)" in item for item in report.warnings)


def test_a_copied_article_still_leaves_its_publisher_as_one_stream(store):
    original = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0], site="The Ledger", published="2026-03-14T08:00:00Z"))
    copy = fetch(store, "https://www.gazette.com/2", page("Two", f"{INDEPENDENT[0]}\n\nOriginally published by The Ledger", published="2026-03-14T09:00:00Z"))
    second = fetch(store, "https://www.ledger.com/3", page("Three", INDEPENDENT[1], site="The Ledger", published="2026-03-14T10:00:00Z"))

    report = analyze_coverage(second, [original, copy], store)

    assert report.independent_evidence_streams == 1
    assert report.clusters[0].root_document_id == original


def test_an_uncredited_copy_is_still_counted_with_its_publisher(store):
    original = fetch(store, "https://www.gazette.com/1", page("One", INDEPENDENT[0], published="2026-03-14T08:00:00Z"))
    copy = fetch(store, "https://www.ledger.com/2", page("Two", INDEPENDENT[0], published="2026-03-14T09:00:00Z"))
    own = fetch(store, "https://www.ledger.com/3", page("Three", INDEPENDENT[1], published="2026-03-14T10:00:00Z"))

    assert analyze_coverage(own, [copy], store).independent_evidence_streams == 1
    assert analyze_coverage(own, [original, copy], store).independent_evidence_streams == 1


THIRD_PAGES = {
    "copy": INDEPENDENT[0],
    "wire-byline": f"{INDEPENDENT[0]}\n\nReporting by Jane Doe, Associated Press.",
    "wire-dateline": f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}",
    "press-release": f"BRINDLE HARBOR, March 3, 2026 /PRNewswire/ -- {INDEPENDENT[0]}",
    "notice": f"{INDEPENDENT[0]}\n\nOriginally published by The Ledger",
    "other-notice": f"{INDEPENDENT[0]}\n\nOriginally published by The Gazette",
    "cites-one": f"{INDEPENDENT[2]}\n\nThe flooding was first described at https://www.ledger.com/1 on Monday.",
    "copies-both": f"{INDEPENDENT[0]}\n\n{INDEPENDENT[1]}",
    "unrelated": INDEPENDENT[2],
}


@pytest.mark.parametrize("canonical", [None, "https://www.ledger.com/1", "https://www.gazette.com/9"], ids=["plain", "claims-page", "claims-other"])
@pytest.mark.parametrize("published", ["2026-03-01T08:00:00Z", "2026-03-15T08:00:00Z", None], ids=["earlier", "later", "undated"])
@pytest.mark.parametrize("shape_name", THIRD_PAGES)
def test_no_third_page_splits_two_articles_of_one_publisher(store, shape_name, published, canonical):
    first = fetch(store, "https://www.ledger.com/1", page("One", INDEPENDENT[0], site="The Ledger", published="2026-03-14T08:00:00Z"))
    second = fetch(store, "https://www.ledger.com/2", page("Two", INDEPENDENT[1], site="The Ledger", published="2026-03-10T08:00:00Z"))
    third = fetch(store, "https://evil.example.net/x", page("Three", THIRD_PAGES[shape_name], site="The Ledger", published=published, canonical=canonical))

    assert analyze_coverage(first, [second], store).independent_evidence_streams == 1
    for subject in (first, third):
        report = analyze_coverage(subject, [first, second, third], store)
        assert any({first, second} <= set(item.member_document_ids) for item in report.clusters)
        assert any(item.startswith("same_publisher:") and first in item and second in item for item in reasons(report))
        assert not any("come from one publisher" in item for item in report.warnings)


def test_a_supplied_title_is_not_a_headline_shown_in_the_text(store):
    shown = fetch(store, "https://ledger.example.com/a", page(HEADLINE, INDEPENDENT[0]))
    titled = add(store, "The pier was shut on Monday, two residents said.", title=HEADLINE)

    assert analyze_coverage(titled, [shown], store).independent_evidence_streams == 2


def test_copied_narration_joins_a_longer_article_to_the_wire_story(store):
    wire = fetch(store, "https://www.ledger.com/1", page("One", f"BRINDLE HARBOR (AP) — {NARRATED} {story_words(60, seed=5)}", published="2026-03-14T08:00:00Z"))
    longer = fetch(store, "https://www.gazette.com/2", page("Two", f"{NARRATED}\n\nIn a reaction emailed to The Associated Press, Tidewell Lines vowed to appeal.\n\n{story_words(300, seed=9)}", published="2026-03-14T09:00:00Z"))

    report = analyze_coverage(longer, [wire], store)

    receipt = report.clusters[0].overlap_receipts[0]
    assert report.independent_evidence_streams == 1
    assert receipt.match_kind == "shared_narration"
    assert receipt.containment_ratio < CONTAINMENT_THRESHOLD
    assert receipt.shared_excerpt in NARRATED
    assert any(item.startswith("shared_narration:") for item in reasons(report))


def test_a_statement_emailed_to_a_wire_service_does_not_join_separate_reports(store):
    wire = fetch(store, "https://www.ledger.com/1", page("One", f"BRINDLE HARBOR (AP) — {INDEPENDENT[0]}"))
    other = fetch(store, "https://www.gazette.com/2", page("Two", f"{INDEPENDENT[1]} In a reaction emailed to The Associated Press, Tidewell Lines vowed to appeal."))

    assert analyze_coverage(other, [wire], store).independent_evidence_streams == 2


@pytest.mark.parametrize(("opening", "closing"), [("“", "”"), ('"', '"'), ("‘", "’"), ("“", "")])
def test_a_long_shared_quotation_is_not_copied_narration(opening, closing):
    first = Fingerprint(f"Valmont spoke at noon.\n\n{opening}{NARRATED}{closing}\n\n{story_words(60, seed=5)}")
    second = Fingerprint(f"The mayor addressed reporters.\n\n{opening}{NARRATED}{closing}\n\n{story_words(120, seed=9)}")

    assert compare(first, second).containment_ratio > 0.4
    assert compare(first, second).match_kind == "shared_passage"


def test_quotation_marks_do_not_slow_the_comparison():
    noisy = [Fingerprint(f"{NARRATED} " + "'a " * 60_000 + mark * 20_000) for mark in ("“", "'")]
    started = time.perf_counter()
    assert all(item.narration for item in noisy)
    assert time.perf_counter() - started < 5


def test_coverage_code_carries_no_comments_or_docstrings():
    package = Path(main.__file__).parent / "coverage"
    for path in [*package.glob("*.py"), Path(__file__)]:
        source = path.read_text(encoding="utf-8")
        assert not [item for item in tokenize.generate_tokens(io.StringIO(source).readline) if item.type == tokenize.COMMENT]
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))]
        assert not any(ast.get_docstring(node) for node in nodes)
