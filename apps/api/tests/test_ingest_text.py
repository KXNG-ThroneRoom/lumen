from __future__ import annotations

import hashlib
import socket
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.ingest import MAX_TEXT_CHARS, IngestError, ingest_text, ingest_url
from app.llm import FakeLLM
from app.storage import Store

POST = "Sources say the Halden bridge will close.\n\nThe Halden council approved the budget on Tuesday."


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "data") as opened:
        yield opened


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def operations(store):
    return [event.operation for event in store.events() if event.subject_id]


def test_text_is_stored_with_its_provenance(client, store):
    response = client.post(
        "/ingest/text",
        json={
            "text": POST,
            "title": "Bridge news",
            "source_label": "A neighbour",
            "author": "J. Doe",
            "published_at": "2026-12-01",
            "content_kind": "social_post",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    document = body["document"]
    assert body["schema_version"] == "lumen.ingest.text.v1" and body["already_stored"] is False
    assert document["document_id"] == "doc-" + hashlib.sha256(b"manual_text\x00" + POST.encode()).hexdigest()[:16]
    assert document["input_method"] == "manual_text"
    assert document["requested_url"] is None and document["final_url"] is None
    assert document["title"] == "Bridge news" and document["authors"] == ["J. Doe"]
    assert document["metadata"]["source_label"] == "A neighbour"
    assert document["metadata"]["content_kind"] == "social_post"
    assert body["provenance_notice"] == "User-supplied text; source identity and completeness are unverified."
    assert body["audit_verification"]["valid"] is True
    assert operations(store) == ["text_ingested", "document_stored"]
    assert store.get_blob(document["raw_sha256"]).decode("utf-8") == POST
    assert store.get_blob(document["text_sha256"]).decode("utf-8") == POST


def test_full_text_never_appears_in_responses(client):
    created = client.post("/ingest/text", json={"text": POST})
    fetched = client.get(f"/documents/{created.json()['document']['document_id']}")
    assert fetched.status_code == 200
    for response in (created, fetched):
        assert "Halden" not in response.text


def test_identical_text_keeps_one_document_and_reports_ignored_details(client, store):
    first = client.post("/ingest/text", json={"text": POST, "title": "One", "author": "A"}).json()
    second = client.post("/ingest/text", json={"text": POST, "title": "Two", "author": "A"}).json()
    assert second["already_stored"] is True
    assert second["document"] == first["document"]
    assert second["ignored_details"] == ["title"] and first["ignored_details"] == []
    assert operations(store) == ["text_ingested", "document_stored", "text_ingested", "document_seen_again"]
    assert store.verify_ledger().valid is True


def test_supplied_link_is_never_opened(client, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a supplied link must never cause a network request")

    monkeypatch.setattr(main, "ingest_url", refuse)
    monkeypatch.setattr("app.ingest.fetch_url", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    link = "http://169.254.169.254/latest"
    response = client.post("/ingest/text", json={"text": POST, "unverified_source_url": link})
    assert response.status_code == 200
    document = response.json()["document"]
    assert document["metadata"]["unverified_user_supplied_url"] == link
    assert document["metadata"]["source_url_fetched"] is False
    assert document["requested_url"] is None


def test_claims_can_be_extracted_from_a_pasted_post(client, store):
    first, second = POST.split("\n\n")
    proposals = {
        "claims": [
            {"paragraph": number, "quote": quote, "claim": quote, "kind": "factual", "asserted_by": speaker,
             "checkable": True, "ambiguity_note": ""}
            for number, quote, speaker in ((1, first, "unnamed sources"), (2, second, "the article"))
        ]
    }
    main.app.dependency_overrides[main.get_llm] = lambda: FakeLLM([proposals], store=store)
    created = client.post("/ingest/text", json={"text": POST, "content_kind": "social_post"}).json()
    document_id = created["document"]["document_id"]
    response = client.post(f"/documents/{document_id}/claims")
    assert response.status_code == 200, response.text
    rumour, vote = response.json()["claims"]
    assert POST[rumour["quote_start"] : rumour["quote_end"]] == first
    assert rumour["verifiability"] == "not_checkable_future" and rumour["anonymous_attribution"] is True
    assert vote["verifiability"] == "checkable" and vote["anonymous_attribution"] is False
    assert client.get(f"/documents/{document_id}/claims").json()["run_count"] == 1
    assert store.verify_ledger().valid is True


def test_line_endings_and_nul_bytes_are_cleaned_for_reading(store):
    result = ingest_text("One\x00 line.\r\n \r\n\r\nTwo.\r\n", store=store)
    assert store.get_blob(result.document.text_sha256) == b"One line.\n\nTwo."
    assert store.get_blob(result.document.raw_sha256) == b"One line.\r\n \r\n\r\nTwo.\r\n"
    assert result.document.metadata["nul_characters_removed"] == 1
    assert result.document.metadata["whitespace_normalized"] is True


@pytest.mark.parametrize(
    "text, code",
    [
        ("", "empty_text"),
        (" \n\t", "empty_text"),
        ("\x00\x07\u200b", "no_readable_text"),
        ("a" * (MAX_TEXT_CHARS + 1), "text_too_long"),
        ("a \ud800 b", "invalid_text"),
    ],
)
def test_unusable_text_is_refused_and_audited(store, text, code):
    with pytest.raises(IngestError) as caught:
        ingest_text(text, store=store)
    assert caught.value.code == code
    assert store.head().operation == "text_ingest_failed"
    assert store.verify_ledger().valid is True


def test_longest_allowed_text_is_accepted(store):
    assert ingest_text("a" * MAX_TEXT_CHARS, store=store).already_stored is False


def test_unknown_content_kind_is_refused(client, store):
    assert client.post("/ingest/text", json={"text": POST, "content_kind": "rumour"}).status_code == 422
    with pytest.raises(IngestError) as caught:
        ingest_text(POST, store=store, content_kind="rumour")
    assert caught.value.code == "invalid_content_kind"


def test_route_refuses_long_text_with_a_structured_error(client):
    response = client.post("/ingest/text", json={"text": "word " * MAX_TEXT_CHARS})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "text_too_long"
    assert "word word" not in response.text


@pytest.mark.parametrize("body", [{"text": [POST]}, [POST], {"title": "x"}, {"text": POST, "url": "x"}])
def test_malformed_requests_never_echo_the_submission(client, body):
    response = client.post("/ingest/text", json=body)
    assert response.status_code == 422
    assert "Halden" not in response.text


@pytest.mark.parametrize("paste_first", [True, False])
def test_pasted_page_source_never_shares_a_document_with_the_fetched_page(store, paste_first):
    page = (Path(__file__).parent / "fixtures" / "articles" / "jsonld_article.html").read_bytes()

    def serve(request):
        if request.url.path != "/story":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=page)

    def fetch():
        return ingest_url(
            "https://news.example.com/story",
            store=store,
            transport=httpx.MockTransport(serve),
            resolver=lambda host, port: ["93.184.216.34"],
        )

    def paste():
        return ingest_text(page.decode("utf-8"), store=store, title="Fake title")

    if paste_first:
        pasted, fetched = paste(), fetch()
    else:
        fetched, pasted = fetch(), paste()
    assert pasted.document.raw_sha256 == fetched.document.raw_sha256
    assert pasted.document.document_id != fetched.document.document_id
    assert pasted.already_stored is False and fetched.already_stored is False
    assert fetched.document.input_method == "url" and fetched.document.title != "Fake title"
    assert pasted.document.input_method == "manual_text"
    assert store.verify_ledger().valid is True
