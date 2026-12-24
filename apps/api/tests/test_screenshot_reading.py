from __future__ import annotations

import base64
import json
import os
import struct
import sys
import time
import zlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.briefing_v1 import build_document_briefing
from app.coverage.discovery import build_query
from app.llm import FakeLLM
from app.pipeline import analyze_document
from app.screenshots import ExtractedPostMetadata, OcrResult, default_ocr_extractor, ingest_screenshot
from app.screenshots import layout as layout_module, ocr
from app.screenshots.layout import outlet_from_address, parse_words, read_layout
from app.storage import Store

WIDTH, HEIGHT = 1000, 2000
FIRST = "The harbor authority closed the Salt Point ferry terminal on Friday."
SECOND = "Crews did not find cracks in 12 beams."


def png(width: int = 40, height: int = 30, value: int = 255) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\x00" + bytes([value]) * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def line(text: str, group: int, number: int, top: int, size: int = 30, left: int = 40, confidence: float = 95) -> str:
    rows = []
    for index, word in enumerate(text.split(), start=1):
        width = len(word) * size // 2
        rows.append(f"5\t1\t{group}\t1\t{number}\t{index}\t{left}\t{top}\t{width}\t{size}\t{confidence}\t{word}")
        left += width + size // 3
    return "\n".join(rows)


ARTICLE = "\n".join(
    [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        line("9:41 5G 82%", 1, 1, 30),
        line("REUTERS", 2, 1, 110, 36),
        line("World Business Markets Sign in", 3, 1, 190, 22),
        line("Harbor authority closes", 4, 1, 280, 60),
        line("ferry terminal", 4, 2, 350, 60),
        line("The harbor authority closed the Salt", 5, 1, 500),
        line("Point ferry terminal on Friday.", 5, 2, 550),
        line("Crews did not find cracks in 12 beams.", 6, 1, 640),
        line("12 Comments 40 Shares", 7, 1, 900, 22),
        line("reuters.com", 8, 1, 1900, 22),
    ]
)


@pytest.fixture()
def store(tmp_path):
    return Store(tmp_path / "data")


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


@pytest.fixture()
def fake_reader(tmp_path, monkeypatch):
    monkeypatch.delenv(ocr.MODE_ENV_VAR, raising=False)

    def install(body: str, version: str = "tesseract 9.8.7") -> Path:
        path = tmp_path / "tesseract"
        path.write_text(
            f"#!{sys.executable}\nimport json, os, sys, time\n"
            f"if '--version' in sys.argv:\n    print({version!r})\n    sys.exit(0)\nraw = sys.stdin.buffer.read()\n{body}\n"
        )
        path.chmod(0o755)
        monkeypatch.setenv(ocr.BINARY_ENV_VAR, str(path))
        return path

    return install


def reads(table: str) -> str:
    return f"sys.stdout.write({table!r})"


def send(client: TestClient, raw: bytes | None = None, **details) -> dict:
    raw = png(WIDTH, HEIGHT) if raw is None else raw
    answer = client.post("/ingest/screenshot", json={"image_base64": base64.b64encode(raw).decode(), **details})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_an_image_alone_gives_labeled_text_a_headline_and_an_outlet(client, store, fake_reader):
    fake_reader(reads(ARTICLE))
    body = send(client)
    reading = body["provenance"]["text_reading"]
    assert body["read_text"] == f"Harbor authority closes ferry terminal\n\n{FIRST}\n\n{SECOND}"
    assert (reading["source"], reading["engine"], reading["engine_version"]) == ("machine_read", "tesseract", "9.8.7")
    assert reading["message"] in body["limitations"] and "mistakes" in reading["message"]
    assert not any("was supplied with the image" in item for item in body["limitations"])
    assert [(item["text"], item["reason"]) for item in reading["dropped"]] == [
        ("9:41 5G 82%", "status_bar"),
        ("REUTERS", "outlet_name"),
        ("World Business Markets Sign in", "navigation"),
        ("12 Comments 40 Shares", "interaction_counts"),
        ("reuters.com", "address_bar"),
    ]
    assert body["document"]["title"] == "Harbor authority closes ferry terminal | Reuters"
    assert body["document"]["metadata"]["title_source"] == "read_from_image"
    assert body["document"]["site_name"] is None and body["document"]["final_url"] is None
    assert body["provenance"]["extracted_post"]["link_text"] == "reuters.com"
    event = body["audit_events"][0]["metadata"]
    assert (event["text_source"], event["extractor"], event["extractor_version"]) == ("machine_read", "tesseract", "9.8.7")
    again = send(client)
    assert again["already_stored"] and again["document"]["document_id"] == body["document"]["document_id"]
    assert store.verify_ledger().valid


def test_supplied_words_win_and_the_reader_is_not_started(client, fake_reader, tmp_path):
    fake_reader(f"open({str(tmp_path / 'started')!r}, 'w').close()\n{reads(ARTICLE)}")
    body = send(client, ocr_text=SECOND)
    assert body["provenance"]["text_reading"]["source"] == "supplied_text" and body["read_text"] is None
    assert body["provenance"]["extracted_post"]["body_text"] == SECOND and body["document"]["title"] is None
    model = send(client, vlm_post={"body_text": FIRST})
    assert model["provenance"]["text_reading"]["source"] == "vision_model"
    assert not (tmp_path / "started").exists()
    assert send(client, ocr_text="  ")["provenance"]["text_reading"]["source"] == "machine_read"


def test_a_supplied_title_wins_over_the_headline_in_the_image(client, fake_reader):
    fake_reader(reads(ARTICLE))
    document = send(client, title="My own title")["document"]
    assert document["title"] == "My own title" and document["metadata"]["title_source"] == "supplied"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ("sys.exit(3)", "failed"),
        ("sys.stdout.write('5\\t' * 4_000_000)", "failed"),
        ("time.sleep(30)", "timed_out"),
        ("", "no_text"),
        ("sys.stdout.write('not a table')", "no_text"),
        ("sys.stdout.buffer.write(bytes(range(256)) * 50)", "no_text"),
    ],
    ids=["exit", "flood", "slow", "blank", "garbage", "binary"],
)
def test_a_failed_reading_is_stated_plainly_and_the_image_is_kept(client, fake_reader, monkeypatch, body, status):
    fake_reader(body)
    monkeypatch.setattr(ocr, "READ_TIMEOUT_SECONDS", 1.5 if status == "timed_out" else 20.0)
    original = ocr.tesseract_extractor
    monkeypatch.setattr(ocr, "tesseract_extractor", lambda path: original(path, ocr.READ_TIMEOUT_SECONDS))
    started = time.monotonic()
    answer = send(client)
    assert time.monotonic() - started < 15
    reading = answer["provenance"]["text_reading"]
    assert reading["status"] == status and reading["message"] == ocr.MESSAGES[status]
    assert answer["document"]["text_sha256"] is None and reading["message"] in answer["limitations"]


def test_a_missing_or_disabled_reader_is_stated_plainly(client, monkeypatch, tmp_path):
    monkeypatch.delenv(ocr.MODE_ENV_VAR, raising=False)
    monkeypatch.setenv(ocr.BINARY_ENV_VAR, str(tmp_path / "nowhere"))
    missing = send(client)
    assert missing["provenance"]["text_reading"]["status"] == "not_installed"
    assert "not installed" in missing["provenance"]["text_reading"]["message"]
    monkeypatch.setenv(ocr.MODE_ENV_VAR, "off")
    assert send(client)["provenance"]["text_reading"]["status"] == "turned_off"
    monkeypatch.setenv(ocr.BINARY_ENV_VAR, "tesseract")
    assert ocr.find_binary() is None


def test_the_reader_gets_fixed_arguments_the_exact_bytes_and_no_secrets(fake_reader, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_PRIVATE_VALUE", "hidden")
    log = tmp_path / "log.json"
    fake_reader(f"json.dump([sys.argv[1:], len(raw), sorted(os.environ)], open({str(log)!r}, 'w'))\n{reads(ARTICLE)}")
    raw = png(WIDTH, HEIGHT)
    assert default_ocr_extractor()(raw, "image/png; $(touch x)").status == "read"
    arguments, size, names = json.loads(log.read_text())
    assert arguments == ["stdin", "stdout", "-l", "eng", "--psm", "3", "-c", "tessedit_create_tsv=1"]
    assert size == len(raw) and "LUMEN_PRIVATE_VALUE" not in names


def test_files_that_are_not_images_never_reach_the_reader(fake_reader, tmp_path):
    fake_reader(f"open({str(tmp_path / 'started')!r}, 'w').close()")
    assert default_ocr_extractor()(b"/etc/passwd\nhttp://example.com/a.png\n", "image/png").status == "failed"
    assert not (tmp_path / "started").exists()


def test_a_body_line_that_mentions_controls_or_times_is_kept():
    table = "\n".join(
        [
            line("Read more about the vote", 1, 1, 400),
            line("The company sold 4 million", 2, 1, 500),
            line("shares", 2, 2, 550),
            line("Trains left at 9:41 and 5G failed", 3, 1, 700),
            line("Home", 4, 1, 900),
        ]
    )
    layout = read_layout(parse_words(table), WIDTH, HEIGHT)
    assert layout is not None and layout.dropped == []
    assert "The company sold 4 million shares" in layout.text and "Trains left at 9:41" in layout.text


def test_text_beside_the_story_stays_out_of_the_headline():
    table = "\n".join(
        [
            line("Council votes 7- 4 to close", 1, 1, 100, 40),
            line("Most viewed", 1, 1, 105, 20, left=750),
            line("old bridge", 2, 1, 150, 40),
            line("The council voted to close the old bridge.", 3, 1, 300, 20),
            line("Ten soups for winter", 4, 1, 310, 20, left=750),
        ]
    )
    layout = read_layout(parse_words(table), WIDTH, 700)
    assert layout is not None and layout.headline == "Council votes 7-4 to close old bridge"
    assert {item.text: item.reason for item in layout.dropped} == {"Most viewed": "side_column", "Ten soups for winter": "side_column"}


def test_one_oversized_word_box_does_not_turn_a_paragraph_into_the_headline():
    body = line("The regulator said on Monday it had not approved the drug.", 2, 1, 300, 14).replace("\t14\t95\tMonday", "\t48\t95\tMonday")
    layout = read_layout(parse_words(line("Regulator did not approve heart pill", 1, 1, 200, 20) + "\n" + body), WIDTH, 700)
    assert layout is not None and layout.headline == "Regulator did not approve heart pill"


def test_doubtful_words_and_wide_spaces_are_listed():
    unsure = line("Shares fell sharply on", 2, 1, 200) + "\n" + line("Mxnday", 2, 1, 200, left=375, confidence=31)
    layout = read_layout(parse_words(unsure), WIDTH, HEIGHT)
    assert layout is not None and layout.uncertain_words == ["Mxnday"]
    close = line("The regulator said it did", 1, 1, 100) + "\n" + line("approve the drug", 1, 1, 100, left=430)
    layout = read_layout(parse_words(close), WIDTH, HEIGHT)
    assert layout is not None and layout.possible_gaps == ["did … approve"]


@pytest.mark.parametrize(
    ("address", "outlet"),
    [
        ("reuters.com", "Reuters"), ("https://www.bbc.co.uk/news/1", "BBC"), ("m.example-post.com/a", "example-post"),
        ("x.com/someone", None), ("facebook.com", None), ("google.com", None), ("localhost", None),
    ],
)
def test_outlets_come_from_known_addresses(address, outlet):
    assert outlet_from_address(address) == outlet


def test_a_post_keeps_its_handle_unverified_and_gets_no_headline(store):
    table = "\n".join(
        [
            line("Harbor Daily", 1, 1, 200, 36), line("@harbordaily", 1, 2, 240, 30),
            line(FIRST, 2, 1, 400, 40), line("312 Reposts 1,204 Likes", 3, 1, 600, 24),
        ]
    )
    layout = read_layout(parse_words(table), 2500, HEIGHT)
    result = OcrResult(
        "read", text=layout.text, context=layout.context, engine="tesseract", engine_version="1", headline=layout.headline
    )
    document, report = ingest_screenshot(png(), None, store, ocr_extractor=lambda raw, mime: result)
    assert document.title is None and document.authors == [] and report.provenance_class.value == "screenshot_of_post"
    assert report.extracted_post.handle_disclosure == "handle shown in image: @harbordaily (unverified)"


def test_reports_stored_before_this_change_still_open(store):
    document, report = ingest_screenshot(png(), None, store, ocr_text=FIRST)
    old = report.model_dump(mode="json")
    del old["text_reading"]
    assert type(report).model_validate(old).text_reading is None
    assert document.text_sha256 is not None


def test_an_image_alone_runs_the_whole_analysis_without_opening_its_address(client, store, fake_reader):
    fake_reader(reads(ARTICLE))
    document_id = send(client)["document"]["document_id"]
    claim = {
        "paragraph": 2, "quote": FIRST, "claim": FIRST, "kind": "factual", "asserted_by": "the article", "checkable": True,
        "ambiguity_note": "",
    }
    llm = FakeLLM(lambda call: {"claims": [claim]}, store=store)
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        return httpx.Response(200, json={"articles": []}) if "gdelt" in request.url.host else httpx.Response(200, text="<rss/>")

    with httpx.Client(transport=httpx.MockTransport(answer)) as search:
        briefing = analyze_document(document_id, store, llm, discover=True, discovery_client=search)
    assert [item.quote for item in briefing.scored_claims] == [FIRST]
    assert {url.host for url in asked} == {"api.gdeltproject.org", "news.google.com"}
    assert asked[0].params["query"] == "harbor authority closes ferry terminal reuters"
    assert any("Tesseract 9.8.7" in item for item in briefing.limitations)
    assert not briefing.provenance_receipt.url_was_fetched and briefing.provenance_receipt.url is None
    assert build_document_briefing(document_id, store).scored_claims[0].quote == FIRST


def test_a_picture_of_only_a_headline_still_yields_its_claim(client, store, fake_reader):
    headline = "Harbor authority closes Salt Point ferry terminal"
    fake_reader(reads(line(headline, 1, 1, 200, 60)))
    document_id = send(client)["document"]["document_id"]
    claim = {
        "paragraph": 1, "quote": headline, "claim": headline, "kind": "factual", "asserted_by": "the article",
        "checkable": True, "ambiguity_note": "",
    }
    asked = []

    def reply(call):
        asked.append(call["user_content"] if isinstance(call, dict) else call.user_content)
        return {"claims": [claim]}

    briefing = analyze_document(document_id, store, FakeLLM(reply, store=store))
    assert [item.quote for item in briefing.scored_claims] == [headline] and asked[0].startswith("NOTE FROM LUMEN")
    article = send(client, ocr_text=f"{FIRST} {SECOND}")["document"]
    assert article["metadata"]["headline_only"] is False


def test_a_long_headline_fills_the_search_before_the_outlet():
    assert build_query("Council votes to close old harbor bridge after inspection | Reuters") == "council votes close old harbor bridge"


@pytest.mark.skipif(ocr.find_binary() is None, reason="Tesseract is not installed")
def test_the_installed_reader_answers(monkeypatch):
    monkeypatch.delenv(ocr.MODE_ENV_VAR, raising=False)
    result = default_ocr_extractor()(png(400, 300), "image/png")
    assert result.status == "no_text" and result.engine == "tesseract" and result.engine_version[0].isdigit()


def test_caller_models_cannot_mark_a_reading(client):
    encoded = base64.b64encode(png()).decode()
    answer = client.post("/ingest/screenshot", json={"image_base64": encoded, "ocr_text": FIRST, "text_reading": {}})
    assert answer.status_code == 422
    assert ExtractedPostMetadata(body_text=FIRST).handle_disclosure is None


def test_no_reader_process_or_file_is_left_behind(fake_reader, tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    marker = tmp_path / "pid"
    fake_reader(f"open({str(marker)!r}, 'w').write(str(os.getpid()))\ntime.sleep(30)")
    result = ocr.tesseract_extractor(ocr.find_binary(), 1.5)(png(), "image/png")
    assert result.status == "timed_out"
    with pytest.raises(ProcessLookupError):
        os.kill(int(marker.read_text()), 0)
    assert not list(tmp_path.glob("lumen-ocr-*"))


def test_a_very_long_line_is_measured_once(monkeypatch):
    measured = []
    original = layout_module.median

    def counted(values):
        found = list(values)
        measured.append(len(found))
        return original(found)

    monkeypatch.setattr(layout_module, "median", counted)
    assert read_layout(parse_words(line("word " * 3000, 1, 1, 100)), WIDTH, HEIGHT) is not None
    assert sum(measured) < 10 * 3000


def test_an_image_is_kept_when_no_temporary_file_can_be_made(client, fake_reader, monkeypatch):
    fake_reader(reads(ARTICLE))

    def full(**options):
        raise OSError("disk full")

    monkeypatch.setattr(ocr.tempfile, "TemporaryFile", full)
    answer = send(client)
    assert answer["provenance"]["text_reading"]["status"] == "failed"
    assert answer["document"]["document_id"] and answer["document"]["text_sha256"] is None


CAPTION = "The removals come as Canada has been cracking".split()


def test_a_site_toolbar_is_not_taken_for_the_headline():
    def boxes(block: int, number: int, *words: tuple[int, int, int, int, int, str]) -> str:
        return "\n".join(
            f"5\t1\t{block}\t1\t{number}\t{index}\t{left}\t{top}\t{width}\t{height}\t{confidence}\t{text}"
            for index, (left, top, width, height, confidence, text) in enumerate(words, start=1)
        )

    table = "\n".join(
        [
            boxes(2, 1, (605, 2, 7, 40, 29, "6"), (625, 2, 40, 40, 83, "eBooks"), (780, 19, 52, 12, 0, "wow"), (858, 15, 28, 13, 65, "=Q")),
            boxes(
                5, 1, (13, 435, 128, 43, 95, "Nearly"), (151, 437, 124, 41, 95, "11,000"), (287, 435, 149, 34, 95, "Indians"),
                (448, 434, 78, 34, 95, "face"), (537, 435, 161, 34, 95, "removal"),
            ),
            boxes(
                5, 2, (13, 485, 241, 44, 96, "proceedings"), (266, 485, 39, 33, 95, "in"), (315, 485, 145, 34, 95, "Canada"),
                (470, 485, 76, 34, 94, "this"), (556, 495, 85, 33, 96, "year"),
            ),
            boxes(10, 1, *((12 + 108 * at, 1240, 98, 17, 95, word) for at, word in enumerate(CAPTION))),
        ]
    )
    layout = read_layout(parse_words(table), 900, 1600)
    assert layout is not None
    assert layout.headline == "Nearly 11,000 Indians face removal proceedings in Canada this year"


@pytest.mark.parametrize("headline", ["A New Dawn", "I Am Legend", "U.S. v. Google", "Oil up 5%"])
def test_a_three_word_headline_with_a_one_letter_word_is_still_a_headline(headline):
    table = "\n".join([line(headline, 1, 1, 200, 60), line("The harbor authority closed the Salt Point ferry terminal.", 2, 1, 400)])
    layout = read_layout(parse_words(table), WIDTH, HEIGHT)
    assert layout is not None and layout.headline == headline
