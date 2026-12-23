from __future__ import annotations

import ast
import base64
import io
import json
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
from app.coverage import CoverageError, IndependenceReport, analyze_coverage
from app.coverage.discovery import MAX_CANDIDATES, build_query, discover_urls, publisher_url
from app.coverage.documents import article_links, load_document, parse_publication_time, url_key
from app.coverage.origin import detect_origins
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
from app.fetch import clear_robots_cache
from app.ingest import ingest_text, ingest_url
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
    assert report.rule_version == "lumen.independence.v0.1"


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
    assert event.metadata["rule_version"] == "lumen.independence.v0.1"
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


def test_coverage_code_carries_no_comments_or_docstrings():
    package = Path(main.__file__).parent / "coverage"
    for path in [*package.glob("*.py"), Path(__file__)]:
        source = path.read_text(encoding="utf-8")
        assert not [item for item in tokenize.generate_tokens(io.StringIO(source).readline) if item.type == tokenize.COMMENT]
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))]
        assert not any(ast.get_docstring(node) for node in nodes)
