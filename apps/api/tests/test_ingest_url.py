from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.fetch import clear_robots_cache
from app.ingest import IngestError, ingest_url
from app.storage import Store

FIXTURES = Path(__file__).parent / "fixtures" / "articles"
PUBLIC_IP = "93.184.216.34"


def resolver(host: str, port: int) -> list[str]:
    return [PUBLIC_IP]


def site(pages: dict[str, tuple[int, str, bytes]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        status, content_type, body = pages.get(request.url.path, (404, "text/plain", b"not found"))
        return httpx.Response(status, headers={"content-type": content_type}, content=body)

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _fresh_robots_cache():
    clear_robots_cache()
    yield
    clear_robots_cache()


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "data") as opened:
        yield opened


def article_site() -> httpx.MockTransport:
    html = (FIXTURES / "jsonld_article.html").read_bytes()
    return site({"/story": (200, "text/html; charset=utf-8", html)})


def test_ingest_url_archives_raw_bytes_extracts_text_and_audits_each_step(store):
    html = (FIXTURES / "jsonld_article.html").read_bytes()

    result = ingest_url("https://news.example.com/story", store=store, transport=article_site(), resolver=resolver)

    assert result.already_stored is False
    assert store.get_blob(result.document.raw_sha256) == html
    assert store.get_blob(result.document.text_sha256).decode("utf-8") == result.article.text
    assert result.document.document_id == f"doc-{result.document.raw_sha256[:16]}"
    assert result.document.final_url == "https://news.example.com/story"
    assert [event.operation for event in result.audit_events] == ["url_fetched", "article_extracted", "document_stored"]
    assert all(event.subject_id == result.document.document_id for event in result.audit_events)
    assert result.audit_events[0].metadata["resolved_ip"] == PUBLIC_IP
    assert result.audit_events[1].metadata["extractor_version"] == result.article.extractor_version
    assert result.audit_verification.valid is True
    assert any("does not verify" in item for item in result.limitations)
    assert store.get_document(result.document.document_id) == result.document


def test_ingesting_identical_bytes_twice_keeps_one_document_and_records_the_repeat(store):
    first = ingest_url("https://news.example.com/story", store=store, transport=article_site(), resolver=resolver)
    second = ingest_url("https://news.example.com/story", store=store, transport=article_site(), resolver=resolver)

    assert second.already_stored is True
    assert second.document == first.document
    assert second.audit_events[-1].operation == "document_seen_again"
    assert store.verify_ledger().valid is True


def test_blocked_url_is_refused_and_the_refusal_is_audited(store):
    with pytest.raises(IngestError) as caught:
        ingest_url("http://127.0.0.1/admin", store=store, transport=article_site(), resolver=resolver)

    assert caught.value.code == "blocked_url"
    assert caught.value.stage == "fetch"
    assert store.head().operation == "url_fetch_failed"


def test_paywalled_teaser_fails_extraction_but_raw_bytes_are_still_archived(store):
    html = (FIXTURES / "teaser_page.html").read_bytes()
    transport = site({"/teaser": (200, "text/html", html)})

    with pytest.raises(IngestError) as caught:
        ingest_url("https://news.example.com/teaser", store=store, transport=transport, resolver=resolver)

    assert caught.value.code == "too_short"
    assert caught.value.stage == "extract"
    operations = [event.operation for event in store.events()]
    assert operations[-2:] == ["url_fetched", "article_extraction_failed"]
    raw_sha256 = store.events()[-2].metadata["raw_sha256"]
    assert store.get_blob(raw_sha256) == html


def test_site_refusal_reports_upstream_status(store):
    transport = site({"/story": (403, "text/html", b"<html>denied</html>")})

    with pytest.raises(IngestError) as caught:
        ingest_url("https://news.example.com/story", store=store, transport=transport, resolver=resolver)

    assert caught.value.code == "http_error"
    assert caught.value.status_code == 403


def test_route_returns_document_then_serves_it_back_with_audit_trail(store, monkeypatch):
    def fake_ingest(url: str, *, store: Store):
        return ingest_url(url, store=store, transport=article_site(), resolver=resolver)

    monkeypatch.setattr(main, "ingest_url", fake_ingest)
    main.app.dependency_overrides[main.get_store] = lambda: store
    try:
        client = TestClient(main.app)
        created = client.post("/ingest/url", json={"url": "https://news.example.com/story"})
        assert created.status_code == 200
        body = created.json()
        assert body["schema_version"] == "lumen.ingest.url.v1"

        fetched = client.get(f"/documents/{body['document']['document_id']}")
        assert fetched.status_code == 200
        assert "text" not in fetched.json()
        assert "text" not in body["article"]
        assert body["article"]["text_sha256"] == body["document"]["text_sha256"]
        assert len(fetched.json()["audit_events"]) == 3

        assert client.get("/ledger/verify").json()["valid"] is True
        assert client.get("/documents/doc-0000000000000000").status_code == 404
    finally:
        main.app.dependency_overrides.clear()


def test_route_maps_blocked_url_to_422_with_plain_next_step(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    try:
        response = TestClient(main.app).post("/ingest/url", json={"url": "http://169.254.169.254/latest/meta-data"})
    finally:
        main.app.dependency_overrides.clear()

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "blocked_url"
    assert "does not bypass paywalls" in detail["next_step"]
