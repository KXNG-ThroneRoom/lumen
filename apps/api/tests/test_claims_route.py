from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.fetch import clear_robots_cache
from app.ingest import ingest_url
from app.llm import FakeLLM, LLMError
from app.storage import Store

FIXTURES = Path(__file__).parent / "fixtures" / "articles"


def resolver(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def article_site() -> httpx.MockTransport:
    html = (FIXTURES / "jsonld_article.html").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/story":
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=html)
        return httpx.Response(404, content=b"not found")

    return httpx.MockTransport(handler)


@pytest.fixture()
def store(tmp_path):
    clear_robots_cache()
    with Store(tmp_path / "data") as opened:
        yield opened
    main.app.dependency_overrides.clear()


def _ingest(store: Store):
    return ingest_url("https://news.example.com/story", store=store, transport=article_site(), resolver=resolver)


def _client(store: Store, llm) -> TestClient:
    main.app.dependency_overrides[main.get_store] = lambda: store
    main.app.dependency_overrides[main.get_llm] = lambda: llm
    return TestClient(main.app)


def test_claims_route_accepts_only_claims_that_quote_the_article(store):
    ingested = _ingest(store)
    paragraph_number, paragraph = next(
        (number, body)
        for number, body in enumerate(ingested.article.text.split("\n\n"), start=1)
        if ". " in body
    )
    sentence = paragraph[: paragraph.index(". ") + 1]
    proposals = {
        "claims": [
            {"paragraph": paragraph_number, "quote": sentence, "claim": sentence, "kind": "factual",
             "asserted_by": "the article", "checkable": True, "ambiguity_note": ""},
            {"paragraph": 1, "quote": "This sentence does not appear anywhere in the article.",
             "claim": "An invented claim.", "kind": "factual", "asserted_by": "the article",
             "checkable": True, "ambiguity_note": ""},
        ]
    }
    client = _client(store, FakeLLM(lambda call: proposals))
    document_id = ingested.document.document_id

    response = client.post(f"/documents/{document_id}/claims")

    assert response.status_code == 200, response.text
    run = response.json()
    assert run["stats"]["accepted"] == 1
    assert run["stats"]["rejected"] == 1
    claim = run["claims"][0]
    assert ingested.article.text[claim["quote_start"]:claim["quote_end"]] == claim["quote"]
    assert run["rejected"][0]["reason"] == "quote_not_found"
    assert store.events(subject_id=document_id)[-1].operation == "claims_extracted"
    assert store.verify_ledger().valid is True

    again = client.post(f"/documents/{document_id}/claims")
    assert again.status_code == 200
    assert again.json()["run_id"] == run["run_id"]

    latest = client.get(f"/documents/{document_id}/claims")
    assert latest.status_code == 200
    assert latest.json()["latest"]["run_id"] == run["run_id"]
    assert latest.json()["limitations"]


def test_claims_route_reports_missing_credentials_plainly_and_audits_the_failure(store):
    ingested = _ingest(store)

    def no_credentials(call):
        raise LLMError("no_credentials", "No model credentials are configured on this server.")

    client = _client(store, FakeLLM(no_credentials))
    document_id = ingested.document.document_id

    response = client.post(f"/documents/{document_id}/claims")

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "no_credentials"
    assert store.events(subject_id=document_id)[-1].operation == "claims_extraction_failed"
    assert client.get(f"/documents/{document_id}/claims").status_code == 404


def test_claims_route_unknown_document_is_404(store):
    client = _client(store, FakeLLM([]))
    assert client.post("/documents/doc-0000000000000000/claims").status_code == 404
