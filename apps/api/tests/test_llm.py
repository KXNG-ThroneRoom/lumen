"""Model-call layer tests. No network: AnthropicLLM runs the real SDK over an httpx2.MockTransport."""

from __future__ import annotations

import json
import sqlite3
from hashlib import sha256

import anthropic
import httpx2
import pytest
from pydantic import BaseModel, ConfigDict

from app.audit import canonical_json, hash_payload
from app.llm import (
    AnthropicLLM,
    FakeLLM,
    LLMCallRecord,
    LLMError,
    LLMUsage,
    PromptError,
    estimate_cost,
    load_prompt,
)
from app.llm import anthropic_client as ac
from app.llm.pricing import price_for
from app.llm.prompts import compute_cache_key
from app.storage import Store

SYSTEM_TEXT = "You extract checkable claims.\n\nReturn only what the article states."


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    quote: str


class Claims(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[Claim]


class Other(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[str]


GOOD = {"claims": [{"text": "Unemployment fell to 4%.", "quote": "fell to 4 percent"}]}


def _write_prompt(directory, prompt_id="claim_extraction", version="1", body=SYSTEM_TEXT, header=None):
    directory.mkdir(parents=True, exist_ok=True)
    head = header if header is not None else f"---\nid: {prompt_id}\nversion: {version}\n---\n"
    (directory / f"{prompt_id}.md").write_text(head + "\n" + body + "\n\n", encoding="utf-8")


@pytest.fixture
def prompt(tmp_path):
    _write_prompt(tmp_path / "prompts")
    return load_prompt("claim_extraction", tmp_path / "prompts")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "data")
    yield s
    s.close()


def _message(text: str | None, *, stop_reason="end_turn", model="claude-opus-5-5", stop_details=None, usage=None):
    content = [] if text is None else [{"type": "text", "text": text}]
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": usage
        or {
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 500,
        },
    }


def _error(status: int, kind: str):
    return status, {"type": "error", "error": {"type": kind, "message": "test"}, "request_id": "req_test"}


class MockAPI:
    """Scripted responses for the SDK's HTTP layer; records every request it sees."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("unexpected extra request to the model API")
        item = self.responses.pop(0)
        status, body = item if isinstance(item, tuple) else (200, item)
        return httpx2.Response(status, json=body)

    def client(self) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key="test-not-a-real-key",
            base_url="http://anthropic.invalid",
            max_retries=0,
            http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(self)),
        )

    def body(self, i: int = 0) -> dict:
        return json.loads(self.requests[i].content)


def _llm(api: MockAPI, store=None, **kw) -> AnthropicLLM:
    return AnthropicLLM(store=store, client=api.client(), **kw)


# ------------------------------------------------------------------ AnthropicLLM


def test_structured_builds_expected_request(prompt):
    api = MockAPI(_message(json.dumps(GOOD)))
    obj, record = _llm(api).structured(prompt=prompt, user_content="ARTICLE", schema=Claims, effort="high", model="claude-opus-5-5")
    assert obj == Claims.model_validate(GOOD)
    assert len(api.requests) == 1
    req = api.requests[0]
    assert req.url.path == "/v1/messages"
    body = api.body()
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 16000
    assert body["system"] == [{"type": "text", "text": SYSTEM_TEXT, "cache_control": {"type": "ephemeral"}}]
    assert body["messages"] == [{"role": "user", "content": "ARTICLE"}]
    # effort and the schema both survive parse()'s output_config merge
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "claims" in body["output_config"]["format"]["schema"]["properties"]
    for forbidden in ("temperature", "top_p", "top_k", "thinking", "tool_choice", "output_format"):
        assert forbidden not in body
    # server-side refusal fallback on a model that supports it
    assert body["fallbacks"] == "default"
    assert ac.FALLBACK_BETA in req.headers.get("anthropic-beta", "")


def test_haiku_gets_no_fallbacks(prompt):
    api = MockAPI(_message(json.dumps(GOOD), model="claude-haiku-5-5"))
    _, record = _llm(api).structured(prompt=prompt, user_content="A", schema=Claims, model="claude-haiku-5-5")
    assert "fallbacks" not in api.body()
    assert ac.FALLBACK_BETA not in api.requests[0].headers.get("anthropic-beta", "")
    assert record.params == {"effort": "medium", "max_tokens": 16000}


def test_record_fields_hashes_and_cost(prompt):
    api = MockAPI(_message(json.dumps(GOOD)))
    obj, record = _llm(api).structured(prompt=prompt, user_content="ARTICLE", schema=Claims, effort="low", max_tokens=4000, model="claude-opus-5-5")
    assert isinstance(record, LLMCallRecord)
    params = {"effort": "low", "max_tokens": 4000, "fallbacks": "default"}
    expected_key = hash_payload(
        {
            "provider": "anthropic",
            "requested_model": "claude-opus-5-5",
            "prompt_sha256": prompt.sha256,
            "input_sha256": sha256(b"ARTICLE").hexdigest(),
            "schema_sha256": hash_payload(Claims.model_json_schema()),
            "params": params,
        }
    )
    assert record.cache_key == expected_key
    assert record.call_id == "llm-" + expected_key[:16]
    assert record.provider == "anthropic"
    assert record.requested_model == record.served_model == "claude-opus-5-5"
    assert (record.prompt_id, record.prompt_version, record.prompt_sha256) == ("claim_extraction", "1", prompt.sha256)
    assert record.params == params
    assert record.output_sha256 == hash_payload(obj.model_dump(mode="json"))
    assert record.stop_reason == "end_turn"
    assert record.usage == LLMUsage(input_tokens=1000, output_tokens=200, cache_creation_input_tokens=500)
    # 1000 * $4 + 500 * $4 * 1.25 + 200 * $20, per million tokens
    assert record.cost_usd == pytest.approx(0.0105)
    assert record.replayed is False
    assert record.latency_ms >= 0
    assert record.created_at.utcoffset() is not None


def test_fallback_served_model_recorded_and_priced(prompt):
    api = MockAPI(_message(json.dumps(GOOD), model="claude-sonnet-5-5"))
    _, record = _llm(api).structured(prompt=prompt, user_content="A", schema=Claims, model="claude-opus-5-5")
    assert record.requested_model == "claude-opus-5-5"
    assert record.served_model == "claude-sonnet-5-5"
    assert record.cost_usd == pytest.approx((1000 * 2 + 500 * 2 * 1.25 + 200 * 10) / 1e6)


def test_replay_hit_makes_no_second_call(prompt, store):
    api = MockAPI(_message(json.dumps(GOOD)))
    first_obj, first = _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert store.get_record("llm_call", first.call_id)["record"]["cache_key"] == first.cache_key

    second_obj, second = _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert len(api.requests) == 1
    assert second_obj == first_obj
    assert second.replayed is True and second.latency_ms == 0
    assert second.model_dump(exclude={"replayed", "latency_ms"}) == first.model_dump(exclude={"replayed", "latency_ms"})

    # A fresh client with no usable credentials still replays from the store.
    def no_creds():
        raise anthropic.CredentialsError("none")

    offline = AnthropicLLM(store=store)
    offline._client = None
    original = ac.anthropic.Anthropic
    ac.anthropic.Anthropic = no_creds  # type: ignore[assignment]
    try:
        third_obj, third = offline.structured(prompt=prompt, user_content="A", schema=Claims)
    finally:
        ac.anthropic.Anthropic = original  # type: ignore[assignment]
    assert third_obj == first_obj and third.replayed


def test_replay_detects_tampered_output(prompt, store, tmp_path):
    api = MockAPI(_message(json.dumps(GOOD)))
    _, record = _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    # Same key in a second store, with altered output: integrity check must fail.
    other = Store(tmp_path / "other")
    body = store.get_record("llm_call", record.call_id)
    body["output"]["claims"][0]["text"] = "forged"
    other.put_record("llm_call", record.call_id, body)
    with pytest.raises(LLMError) as err:
        _llm(MockAPI(), other).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "invalid_output"
    other.close()


def test_changed_inputs_miss_the_cache(prompt, store, tmp_path):
    _write_prompt(tmp_path / "p2", body=SYSTEM_TEXT + " Be brief.")
    prompt2 = load_prompt("claim_extraction", tmp_path / "p2")
    variants = [
        dict(),
        dict(user_content="B"),
        dict(model="claude-sonnet-5-5"),
        dict(effort="high"),
        dict(max_tokens=8000),
        dict(prompt=prompt2),
    ]
    api = MockAPI(*[_message(json.dumps(GOOD)) for _ in variants])
    llm = _llm(api, store)
    keys = set()
    for v in variants:
        kwargs = dict(prompt=prompt, user_content="A", schema=Claims) | v
        _, record = llm.structured(**kwargs)
        keys.add(record.cache_key)
    assert len(keys) == len(variants)
    assert len(api.requests) == len(variants)
    assert len(store.list_records("llm_call")) == len(variants)


def test_schema_changes_cache_key(prompt):
    base = dict(provider="anthropic", requested_model="m", prompt_sha256=prompt.sha256, input_sha256="i", params={})
    a = compute_cache_key(schema_sha256=hash_payload(Claims.model_json_schema()), **base)
    b = compute_cache_key(schema_sha256=hash_payload(Other.model_json_schema()), **base)
    assert a != b
    fake = FakeLLM([{"claims": []}, {"claims": []}])
    _, r1 = fake.structured(prompt=prompt, user_content="A", schema=Claims)
    _, r2 = fake.structured(prompt=prompt, user_content="A", schema=Other)
    assert r1.schema_sha256 != r2.schema_sha256 and r1.cache_key != r2.cache_key


def test_refusal_raises_and_is_not_cached(prompt, store):
    api = MockAPI(_message('{"claims": [', stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber"}))
    with pytest.raises(LLMError) as err:
        _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "refused"
    assert "cyber" in err.value.message
    assert store.list_records("llm_call") == []


def test_refusal_without_details(prompt):
    api = MockAPI(_message(None, stop_reason="refusal"))
    with pytest.raises(LLMError) as err:
        _llm(api).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "refused"


def test_truncation_raises_and_is_not_cached(prompt, store):
    api = MockAPI(_message('{"claims": [{"text": "Unemp', stop_reason="max_tokens"), _message(json.dumps(GOOD)))
    llm = _llm(api, store)
    with pytest.raises(LLMError) as err:
        llm.structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "truncated"
    assert store.list_records("llm_call") == []
    obj, _ = llm.structured(prompt=prompt, user_content="A", schema=Claims)  # retried call reaches the API
    assert obj.claims and len(api.requests) == 2


@pytest.mark.parametrize("text", ['{"wrong": 1}', "not json", None])
def test_invalid_output(prompt, store, text):
    api = MockAPI(_message(text))
    with pytest.raises(LLMError) as err:
        _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "invalid_output"
    assert store.list_records("llm_call") == []


@pytest.mark.parametrize(
    ("status", "kind", "code"),
    [
        (429, "rate_limit_error", "rate_limited"),
        (401, "authentication_error", "no_credentials"),
        (529, "overloaded_error", "overloaded"),
        (500, "api_error", "api_error"),
        (400, "invalid_request_error", "api_error"),
    ],
)
def test_http_error_mapping(prompt, store, status, kind, code):
    api = MockAPI(_error(status, kind))
    with pytest.raises(LLMError) as err:
        _llm(api, store).structured(prompt=prompt, user_content="SECRET ARTICLE TEXT", schema=Claims)
    assert err.value.code == code
    assert "SECRET ARTICLE TEXT" not in err.value.message
    assert store.list_records("llm_call") == []


def test_no_credentials_message():
    err = ac.map_sdk_error(anthropic.AuthenticationError("x", response=httpx2.Response(401, request=httpx2.Request("POST", "http://x")), body=None))
    assert err.code == "no_credentials"
    assert "ant auth login" in err.message and "API key" in err.message


def test_missing_credentials_at_construction(prompt, monkeypatch):
    def raise_credentials():
        raise anthropic.CredentialsError("no profile")

    monkeypatch.setattr(ac.anthropic, "Anthropic", raise_credentials)
    with pytest.raises(LLMError) as err:
        AnthropicLLM().structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "no_credentials"
    assert "ant auth login" in err.value.message


def test_missing_credentials_at_first_call(prompt):
    class Raw:
        def parse(self, **kwargs):
            raise TypeError('"Could not resolve authentication method. Expected one of api_key, ..."')

    class Stub:
        class beta:
            class messages:
                with_raw_response = Raw()

    with pytest.raises(LLMError) as err:
        AnthropicLLM(client=Stub()).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "no_credentials"


def test_default_model_from_environment(prompt, monkeypatch):
    monkeypatch.setenv("LUMEN_MODEL", "claude-sonnet-5-5")
    api = MockAPI(_message(json.dumps(GOOD), model="claude-sonnet-5-5"))
    _, record = _llm(api).structured(prompt=prompt, user_content="A", schema=Claims)
    assert api.body()["model"] == "claude-sonnet-5-5" == record.requested_model
    monkeypatch.delenv("LUMEN_MODEL")
    assert AnthropicLLM(client=api.client()).default_model == "claude-haiku-5-5"
    assert AnthropicLLM(client=api.client(), default_model="x").default_model == "x"


def test_prompt_and_article_never_logged(prompt, caplog):
    caplog.set_level("DEBUG")
    api = MockAPI(_message(json.dumps(GOOD)), _error(429, "rate_limit_error"))
    llm = _llm(api)
    llm.structured(prompt=prompt, user_content="ARTICLE BODY 123", schema=Claims)
    with pytest.raises(LLMError):
        llm.structured(prompt=prompt, user_content="ARTICLE BODY 456", schema=Claims)
    lumen_logs = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("lumen"))
    assert "lumen" in " ".join(r.name for r in caplog.records)
    assert "ARTICLE BODY" not in lumen_logs and "checkable claims" not in lumen_logs


# ----------------------------------------------------------------------- FakeLLM


def test_fake_returns_scripted_outputs_and_records_calls(prompt):
    fake = FakeLLM([GOOD, Claims(claims=[])])
    obj1, r1 = fake.structured(prompt=prompt, user_content="A", schema=Claims, effort="low")
    obj2, r2 = fake.structured(prompt=prompt, user_content="B", schema=Claims, model="m2")
    assert obj1 == Claims.model_validate(GOOD) and obj2 == Claims(claims=[])
    assert [c.user_content for c in fake.calls] == ["A", "B"]
    assert fake.calls[0].effort == "low" and fake.calls[1].model == "m2"
    assert r1.provider == "fake" and r1.cost_usd == 0.0 and not r1.replayed
    assert r1.call_id == "llm-" + r1.cache_key[:16]
    assert r1.usage.input_tokens > 0 and r1.usage.output_tokens > 0
    assert r1.output_sha256 == hash_payload(obj1.model_dump(mode="json"))
    # deterministic cache key
    _, again = FakeLLM([GOOD]).structured(prompt=prompt, user_content="A", schema=Claims, effort="low")
    assert again.cache_key == r1.cache_key
    with pytest.raises(RuntimeError, match="exhausted"):
        fake.structured(prompt=prompt, user_content="C", schema=Claims)


def test_fake_scripted_errors_and_validation(prompt):
    fake = FakeLLM([LLMError("refused", "no"), {"bad": 1}])
    with pytest.raises(LLMError) as err:
        fake.structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "refused"
    with pytest.raises(LLMError) as err:
        fake.structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "invalid_output"


def test_fake_callable(prompt):
    def respond(call):
        if "fail" in call.user_content:
            raise LLMError("rate_limited", "slow down")
        return {"claims": [{"text": call.user_content, "quote": call.prompt.prompt_id}]}

    fake = FakeLLM(respond)
    obj, _ = fake.structured(prompt=prompt, user_content="hello", schema=Claims)
    assert obj.claims[0].quote == "claim_extraction"
    with pytest.raises(LLMError) as err:
        fake.structured(prompt=prompt, user_content="fail", schema=Claims)
    assert err.value.code == "rate_limited"
    assert len(fake.calls) == 2


# ----------------------------------------------------------------------- prompts


def test_load_prompt_and_hash(prompt):
    assert prompt.prompt_id == "claim_extraction"
    assert prompt.version == "1"
    assert prompt.system == SYSTEM_TEXT  # header removed, surrounding whitespace stripped
    assert prompt.sha256 == sha256(SYSTEM_TEXT.encode("utf-8")).hexdigest()


def test_prompt_hash_changes_with_text(tmp_path):
    _write_prompt(tmp_path / "a")
    _write_prompt(tmp_path / "b", body=SYSTEM_TEXT + "!")
    assert load_prompt("claim_extraction", tmp_path / "a").sha256 != load_prompt("claim_extraction", tmp_path / "b").sha256


@pytest.mark.parametrize(
    ("header", "match"),
    [
        ("", "missing front-matter"),
        ("---\nid: claim_extraction\nversion: 1\n", "not closed"),
        ("---\nid: claim_extraction\n---\n", "version"),
        ("---\nversion: 1\n---\n", "'id'"),
        ("---\nid: other\nversion: 1\n---\n", "does not match"),
        ("---\nid: claim_extraction\nversion 1\n---\n", "malformed"),
    ],
)
def test_prompt_header_errors(tmp_path, header, match):
    _write_prompt(tmp_path, header=header)
    with pytest.raises(PromptError, match=match):
        load_prompt("claim_extraction", tmp_path)


def test_prompt_missing_file_and_bad_id(tmp_path):
    with pytest.raises(PromptError, match="not found"):
        load_prompt("nope", tmp_path)
    with pytest.raises(PromptError, match="invalid prompt id"):
        load_prompt("../etc/passwd", tmp_path)


def test_prompt_empty_body(tmp_path):
    _write_prompt(tmp_path, body="   ")
    with pytest.raises(PromptError, match="empty"):
        load_prompt("claim_extraction", tmp_path)


# ----------------------------------------------------------------------- pricing


def test_pricing_known_models():
    usage = LLMUsage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert estimate_cost("claude-opus-5-5", usage) == pytest.approx(24.0)
    assert estimate_cost("claude-sonnet-5-5", usage) == pytest.approx(12.0)
    assert estimate_cost("claude-haiku-5-5", usage) == pytest.approx(3.0)  # >100K prompt: long tier
    assert estimate_cost("claude-haiku-5-5", LLMUsage(input_tokens=10_000, output_tokens=10_000)) == pytest.approx(0.006)
    assert estimate_cost("claude-fable-5-2", usage) == pytest.approx(48.0)
    assert estimate_cost("claude-opus-5-5-20261101", usage) == pytest.approx(24.0)


def test_pricing_cache_tokens():
    writes = LLMUsage(cache_creation_input_tokens=100_000)
    assert estimate_cost("claude-haiku-5-5", writes) == pytest.approx(0.0125)  # 1.25x input
    reads = LLMUsage(cache_read_input_tokens=100_000)
    assert estimate_cost("claude-haiku-5-5", reads) == pytest.approx(0.001)  # 0.1x input
    assert estimate_cost("claude-opus-5-5", LLMUsage(cache_read_input_tokens=1_000_000)) == pytest.approx(0.20)


def test_pricing_haiku_long_prompt_tier():
    at_limit = LLMUsage(input_tokens=100_000, output_tokens=1_000)
    above = LLMUsage(input_tokens=90_000, cache_read_input_tokens=10_001, output_tokens=1_000)
    assert estimate_cost("claude-haiku-5-5", at_limit) == pytest.approx((100_000 * 0.10 + 1_000 * 0.50) / 1e6)
    assert estimate_cost("claude-haiku-5-5", above) == pytest.approx(
        (90_000 * 0.50 + 10_001 * 0.50 * 0.1 + 1_000 * 2.50) / 1e6
    )
    assert price_for("claude-haiku-5-5", 100_001).input_per_mtok == 0.50


def test_pricing_unknown_model():
    assert estimate_cost("gpt-unknown", LLMUsage(input_tokens=10)) is None
    assert estimate_cost("claude-opus-5", LLMUsage(input_tokens=10)) is None


# ------------------------------------------------------------- audit trail


def _ops(store):
    return [e.operation for e in store.events()][1:]  # skip genesis


def test_success_appends_bound_ledger_event_and_replay_appends_nothing(prompt, store):
    api = MockAPI(_message(json.dumps(GOOD)))
    _, record = _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims, model="claude-opus-5-5")
    assert _ops(store) == ["model_call_recorded"]
    event = store.events()[-1]
    assert event.subject_id is None
    assert event.model_version == "claude-opus-5-5" and event.prompt_hash == prompt.sha256
    md = event.metadata
    assert md["call_id"] == record.call_id
    assert md["requested_model"] == md["served_model"] == "claude-opus-5-5"
    assert md["params"] == record.params and md["cost_usd"] == record.cost_usd
    assert md["usage"]["input_tokens"] == 1000
    assert md["record_refs"] == [store.record_ref("llm_call", record.call_id)]
    assert store.verify_ledger().valid

    _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims, model="claude-opus-5-5")
    assert _ops(store) == ["model_call_recorded"]  # replay appended nothing


def test_tampered_llm_call_record_breaks_ledger(prompt, store):
    _, record = _llm(MockAPI(_message(json.dumps(GOOD))), store).structured(prompt=prompt, user_content="A", schema=Claims)
    body = store.get_record("llm_call", record.call_id)
    body["output"]["claims"][0]["quote"] = "forged"
    outside = sqlite3.connect(store.db_path, isolation_level=None)
    outside.execute(
        "REPLACE INTO records (kind, record_id, subject_id, created_at, body_json) VALUES (?, ?, ?, ?, ?)",
        ("llm_call", record.call_id, None, "2026-01-01T00:00:00.000000Z", canonical_json(body)),
    )
    outside.close()
    result = store.verify_ledger()
    assert not result.valid
    assert any(f"llm_call/{record.call_id} does not match" in e for e in result.errors)


@pytest.mark.parametrize(
    ("message", "code", "category"),
    [
        (_message('{"claims": [', stop_reason="refusal", stop_details={"type": "refusal", "category": "bio"}), "refused", "bio"),
        (_message('{"claims": [{"text": "Unemp', stop_reason="max_tokens"), "truncated", None),
        (_message('{"wrong": 1}'), "invalid_output", None),
        (_message("not json"), "invalid_output", None),
        (_message("{}", stop_reason="pause_turn"), "invalid_output", None),
    ],
)
def test_rejected_response_is_audited_not_cached(prompt, store, message, code, category):
    returned_text = message["content"][0]["text"]
    api = MockAPI(message)
    with pytest.raises(LLMError) as err:
        _llm(api, store).structured(prompt=prompt, user_content="ARTICLE TEXT", schema=Claims, model="claude-opus-5-5")
    assert err.value.code == code
    rec = err.value.record
    assert rec is not None and rec.usage.input_tokens == 1000
    assert rec.cost_usd == pytest.approx(0.0105)
    assert rec.output_sha256 == sha256(returned_text.encode()).hexdigest()
    assert store.list_records("llm_call") == []  # never cached
    assert _ops(store) == ["model_call_failed"]
    md = store.events()[-1].metadata
    assert md["call_id"] == rec.call_id and md["error_code"] == code
    assert md["requested_model"] == md["served_model"] == "claude-opus-5-5"
    assert (md["prompt_id"], md["prompt_version"], md["prompt_sha256"]) == ("claim_extraction", "1", prompt.sha256)
    assert md["input_sha256"] == sha256(b"ARTICLE TEXT").hexdigest()
    assert md["schema_sha256"] == rec.schema_sha256 and md["params"] == rec.params
    assert md["stop_reason"] == message["stop_reason"] and md["stop_category"] == category
    assert md["usage"]["output_tokens"] == 200 and md["cost_usd"] == rec.cost_usd
    assert md["response_text_sha256"] == rec.output_sha256 and md["latency_ms"] >= 0
    dumped = json.dumps([e.model_dump(mode="json") for e in store.events()])
    assert "ARTICLE TEXT" not in dumped and returned_text not in dumped and "checkable claims" not in dumped
    assert store.verify_ledger().valid
    # The same call is retried against the provider, not replayed.
    api.responses.append(_message(json.dumps(GOOD)))
    _llm(api, store).structured(prompt=prompt, user_content="ARTICLE TEXT", schema=Claims, model="claude-opus-5-5")
    assert len(api.requests) == 2


def test_no_response_failure_is_audited(prompt, store):
    api = MockAPI(_error(429, "rate_limit_error"))
    with pytest.raises(LLMError) as err:
        _llm(api, store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "rate_limited" and err.value.record is None
    assert _ops(store) == ["model_call_failed"]
    md = store.events()[-1].metadata
    assert md["error_code"] == "rate_limited" and md["response_received"] is False
    assert md["usage"] is None and md["served_model"] is None and md["response_text_sha256"] is None
    assert store.list_records("llm_call") == []


def test_missing_credentials_is_audited(prompt, store, monkeypatch):
    def raise_credentials():
        raise anthropic.CredentialsError("no profile")

    monkeypatch.setattr(ac.anthropic, "Anthropic", raise_credentials)
    with pytest.raises(LLMError) as err:
        AnthropicLLM(store=store).structured(prompt=prompt, user_content="A", schema=Claims)
    assert err.value.code == "no_credentials"
    assert store.events()[-1].metadata["error_code"] == "no_credentials"


def test_fake_with_store_mirrors_audit_trail(prompt, store):
    fake = FakeLLM([GOOD, LLMError("refused", "no"), {"bad": 1}], store=store)
    _, r1 = fake.structured(prompt=prompt, user_content="A", schema=Claims)
    _, again = fake.structured(prompt=prompt, user_content="A", schema=Claims)  # replayed, script not consumed
    assert again.replayed and len(fake.calls) == 1
    with pytest.raises(LLMError) as err:
        fake.structured(prompt=prompt, user_content="B", schema=Claims)
    assert err.value.code == "refused" and err.value.record is None
    with pytest.raises(LLMError) as err:
        fake.structured(prompt=prompt, user_content="C", schema=Claims)
    assert err.value.code == "invalid_output" and err.value.record is not None
    assert _ops(store) == ["model_call_recorded", "model_call_failed", "model_call_failed"]
    assert store.events()[1].metadata["record_refs"] == [store.record_ref("llm_call", r1.call_id)]
    assert store.events()[-1].metadata["response_received"] is True
    assert len(store.list_records("llm_call")) == 1
    assert store.verify_ledger().valid
