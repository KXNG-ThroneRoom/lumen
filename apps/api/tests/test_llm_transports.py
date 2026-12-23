from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app import main
from app.llm import AnthropicLLM, ClaudeCLILLM, LLMError, OpenAICompatibleLLM, PromptSpec, create_llm_client
from app.llm.prompts import compute_cache_key, schema_sha256, text_sha256
from app.llm.recorded import extract_json_object
from app.storage import Store

LOCAL_URL = "http://localhost:11434/v1"
REMOTE_URL = "https://models.example.com/v1"
GOOD = {"claims": ["The bridge closed."]}
PROMPT = PromptSpec(prompt_id="p", version="1", system="List the claims.", sha256=text_sha256("List the claims."))
SETTINGS = (
    "LUMEN_LLM_PROVIDER",
    "LUMEN_LLM_BASE_URL",
    "LUMEN_LLM_API_KEY_ENV",
    "LUMEN_LLM_RESPONSE_FORMAT",
    "LUMEN_MODEL",
)


class Claims(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[str]


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "data") as opened:
        yield opened


def completion(content, *, finish_reason="stop", model="served-model", **message):
    return {
        "model": model,
        "choices": [{"finish_reason": finish_reason, "message": {"role": "assistant", "content": content, **message}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40}},
    }


class Endpoint:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    def body(self):
        return json.loads(self.requests[0].content)


def http_llm(endpoint, store=None, base_url=LOCAL_URL, **kwargs):
    kwargs.setdefault("default_model", "local-model")
    return OpenAICompatibleLLM(base_url=base_url, store=store, transport=httpx.MockTransport(endpoint), **kwargs)


def ask(llm, **kwargs):
    return llm.structured(prompt=PROMPT, user_content="ARTICLE BODY", schema=Claims, **kwargs)


def operations(store):
    return [event.operation for event in store.events() if event.operation.startswith("model_call")]


def assert_failed_and_not_cached(store, code):
    assert operations(store) == ["model_call_failed"]
    assert store.head().metadata["error_code"] == code
    assert store.list_records("llm_call") == []
    assert store.verify_ledger().valid is True


def test_http_success_sends_schema_and_is_recorded(store):
    endpoint = Endpoint(completion(json.dumps(GOOD)))
    obj, record = ask(http_llm(endpoint, store), max_tokens=500)
    assert obj.claims == GOOD["claims"]
    assert str(endpoint.requests[0].url) == f"{LOCAL_URL}/chat/completions"
    assert "authorization" not in endpoint.requests[0].headers
    body = endpoint.body()
    assert body["model"] == "local-model" and body["max_tokens"] == 500
    assert body["messages"] == [
        {"role": "system", "content": PROMPT.system},
        {"role": "user", "content": "ARTICLE BODY"},
    ]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == Claims.model_json_schema()
    assert record.provider == "openai_compat" and record.served_model == "served-model"
    assert (record.usage.input_tokens, record.usage.cache_read_input_tokens, record.usage.output_tokens) == (60, 40, 20)
    assert record.cache_key == compute_cache_key(
        provider="openai_compat",
        requested_model="local-model",
        prompt_sha256=PROMPT.sha256,
        input_sha256=text_sha256("ARTICLE BODY"),
        schema_sha256=schema_sha256(Claims),
        params=record.params,
    )
    assert operations(store) == ["model_call_recorded"]
    assert store.head().prompt_hash == PROMPT.sha256
    assert store.verify_ledger().valid is True


def test_http_replay_makes_no_second_request(store):
    endpoint = Endpoint(completion(json.dumps(GOOD)))
    llm = http_llm(endpoint, store)
    first, original = ask(llm)
    second, replayed = ask(llm)
    assert second == first and replayed.replayed is True and original.replayed is False
    assert replayed.call_id == original.call_id
    assert len(endpoint.requests) == 1
    assert operations(store) == ["model_call_recorded"]


def test_two_endpoints_never_share_a_recording(store):
    ask(http_llm(Endpoint(completion(json.dumps(GOOD))), store))
    other = Endpoint(completion(json.dumps({"claims": []})))
    obj, record = ask(http_llm(other, store, base_url="http://localhost:8080/v1"))
    assert obj.claims == [] and record.replayed is False and len(other.requests) == 1


@pytest.mark.parametrize(
    "content",
    ["not json", '{"claims": [', '{"other": 1}', "[]", "", '{"claims": []} {"claims": ["x"]}'],
)
def test_http_bad_output_is_logged_not_cached(store, content):
    with pytest.raises(LLMError) as caught:
        ask(http_llm(Endpoint(completion(content)), store))
    assert caught.value.code == "invalid_output"
    assert caught.value.record is not None
    assert_failed_and_not_cached(store, "invalid_output")


def test_failed_call_can_be_retried(store):
    endpoint = Endpoint(completion("oops"), completion(json.dumps(GOOD)))
    llm = http_llm(endpoint, store)
    with pytest.raises(LLMError):
        ask(llm)
    assert ask(llm)[1].replayed is False
    assert operations(store) == ["model_call_failed", "model_call_recorded"]


@pytest.mark.parametrize(
    "reply, code",
    [
        (httpx.Response(401), "no_credentials"),
        (httpx.Response(403), "no_credentials"),
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(503), "overloaded"),
        (httpx.Response(500, text="PRIVATE DETAIL"), "api_error"),
        (httpx.Response(307, headers={"location": "https://elsewhere.example.com"}), "api_error"),
        (httpx.Response(200, text="<html>"), "invalid_output"),
        (httpx.Response(200, json=[]), "invalid_output"),
        (httpx.Response(200, json={"choices": []}), "invalid_output"),
        (httpx.ConnectError("PRIVATE DETAIL"), "api_error"),
        (httpx.ReadTimeout("PRIVATE DETAIL"), "api_error"),
        (completion(json.dumps(GOOD), finish_reason="length"), "truncated"),
        (completion(json.dumps(GOOD), finish_reason="content_filter"), "refused"),
        (completion(None, refusal="no"), "refused"),
        (completion(json.dumps(GOOD), finish_reason="tool_calls"), "invalid_output"),
    ],
)
def test_http_errors_are_mapped_and_audited(store, reply, code):
    endpoint = Endpoint(reply)
    with pytest.raises(LLMError) as caught:
        ask(http_llm(endpoint, store))
    assert caught.value.code == code
    assert "PRIVATE DETAIL" not in caught.value.message
    assert len(endpoint.requests) == 1
    assert_failed_and_not_cached(store, code)


@pytest.mark.parametrize(
    "base_url, model, cost, basis",
    [
        (LOCAL_URL, "claude-haiku-5-5", 0.0, "local_zero_assumed"),
        ("http://127.0.0.1:8080/v1", "m", 0.0, "local_zero_assumed"),
        ("http://[::1]:8080/v1", "m", 0.0, "local_zero_assumed"),
        (REMOTE_URL, "m", None, "unpriced_remote_unknown"),
        ("https://localhost.example.com/v1", "m", None, "unpriced_remote_unknown"),
    ],
)
def test_only_local_endpoints_are_recorded_as_free(base_url, model, cost, basis):
    _, record = ask(http_llm(Endpoint(completion(json.dumps(GOOD))), base_url=base_url), model=model)
    assert record.cost_usd == cost
    assert record.params["cost_basis"] == basis


def test_remote_priced_model_uses_the_price_table():
    reply = completion(json.dumps(GOOD), model="claude-haiku-5-5")
    _, record = ask(http_llm(Endpoint(reply), base_url=REMOTE_URL), model="claude-haiku-5-5")
    assert record.cost_usd > 0 and record.params["cost_basis"] == "published_price_table"


def test_credential_is_sent_but_never_recorded(store, monkeypatch):
    monkeypatch.setenv("MY_MODEL_CREDENTIAL", "abc-credential-xyz")
    endpoint = Endpoint(completion(json.dumps(GOOD)))
    ask(http_llm(endpoint, store, base_url=REMOTE_URL, api_key_env="MY_MODEL_CREDENTIAL"))
    assert endpoint.requests[0].headers["authorization"] == "Bearer abc-credential-xyz"
    stored = json.dumps(store.list_records("llm_call")) + store.head().model_dump_json()
    assert "abc-credential-xyz" not in stored


def test_named_credential_variable_must_be_set():
    with pytest.raises(LLMError) as caught:
        http_llm(Endpoint(), api_key_env="MY_MISSING_CREDENTIAL")
    assert caught.value.code == "no_credentials"


@pytest.mark.parametrize("mode", ["json_object", "none"])
def test_other_response_formats_put_the_schema_in_the_prompt(mode):
    endpoint = Endpoint(completion(json.dumps(GOOD)))
    _, record = ask(http_llm(endpoint, response_format=mode))
    body = endpoint.body()
    assert "JSON Schema" in body["messages"][0]["content"]
    assert ("response_format" in body) is (mode == "json_object")
    assert record.params["response_format"] == mode


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'Here you go:\n```\n{"a": 1}\n```\nDone.',
        '<think>maybe {"a": 2}</think>\n{"a": 1}',
        'Result: {"a": 1}',
    ],
)
def test_json_is_extracted_cleanly(text):
    assert extract_json_object(text) == {"a": 1}


@pytest.mark.parametrize(
    "url", ["", "localhost:11434", "ftp://localhost/v1", "http://user:pw@host/v1", "http://host/v1?x=1", "http://host:bad/v1"]
)
def test_unsafe_base_urls_are_refused(url):
    with pytest.raises(ValueError):
        OpenAICompatibleLLM(base_url=url, default_model="m")


def envelope(**overrides):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "stop_reason": "tool_use",
        "api_error_status": None,
        "result": json.dumps(GOOD),
        "structured_output": GOOD,
        "total_cost_usd": 0.0004,
        "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1674, "cache_read_input_tokens": 0, "output_tokens": 179},
        "modelUsage": {"claude-haiku-5-5": {"outputTokens": 179}},
        **overrides,
    }


class Runner:
    def __init__(self, stdout="", returncode=0, stderr="", error=None):
        self.result = SimpleNamespace(stdout=stdout, returncode=returncode, stderr=stderr)
        self.error = error
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def test_cli_success_is_isolated_and_recorded(store):
    runner = Runner(json.dumps(envelope()))
    obj, record = ask(ClaudeCLILLM(store=store, runner=runner), effort="low", max_tokens=900)
    command, options = runner.calls[0]
    assert obj.claims == GOOD["claims"]
    assert command[:4] == ["claude", "-p", "--output-format", "json"]
    assert json.loads(command[command.index("--json-schema") + 1]) == Claims.model_json_schema()
    assert command[command.index("--model") + 1] == "claude-haiku-5-5"
    assert command[command.index("--effort") + 1] == "low"
    assert command[command.index("--system-prompt") + 1] == PROMPT.system
    assert command[command.index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(command)
    assert options["input"] == "ARTICLE BODY" and "ARTICLE BODY" not in " ".join(command)
    assert options["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "900"
    assert "shell" not in options
    assert record.provider == "claude_cli" and record.served_model == "claude-haiku-5-5"
    assert record.cost_usd == 0.0004 and record.usage.cache_creation_input_tokens == 1674
    assert operations(store) == ["model_call_recorded"]
    assert store.verify_ledger().valid is True


def test_cli_replay_does_not_run_the_command_again(store):
    runner = Runner(json.dumps(envelope()))
    llm = ClaudeCLILLM(store=store, runner=runner)
    first, _ = ask(llm)
    second, record = ask(llm)
    assert second == first and record.replayed is True and len(runner.calls) == 1


def test_cli_reads_json_from_the_result_text():
    runner = Runner(json.dumps(envelope(structured_output=None)))
    assert ask(ClaudeCLILLM(runner=runner))[0].claims == GOOD["claims"]


@pytest.mark.parametrize(
    "runner, code",
    [
        (Runner(error=FileNotFoundError("claude")), "no_credentials"),
        (Runner(error=PermissionError("claude")), "api_error"),
        (Runner(error=subprocess.TimeoutExpired("claude", 1)), "api_error"),
        (Runner(returncode=1, stderr="Not logged in"), "no_credentials"),
        (Runner(json.dumps(envelope(is_error=True, api_error_status=401)), 1), "no_credentials"),
        (Runner(json.dumps(envelope(is_error=True, api_error_status=429)), 1), "rate_limited"),
        (Runner(json.dumps(envelope(is_error=True, api_error_status=529)), 1), "overloaded"),
        (Runner(json.dumps(envelope(is_error=True, api_error_status=404)), 1), "api_error"),
        (Runner(json.dumps(envelope(is_error=True)), 0), "api_error"),
        (Runner(returncode=2, stderr="PRIVATE DETAIL"), "api_error"),
        (Runner("not json"), "invalid_output"),
        (Runner("[]"), "invalid_output"),
        (Runner(json.dumps(envelope(structured_output={"other": 1}))), "invalid_output"),
        (Runner(json.dumps(envelope(structured_output=None, result="prose"))), "invalid_output"),
        (Runner(json.dumps(envelope(subtype="error_max_turns"))), "invalid_output"),
        (Runner(json.dumps(envelope(stop_reason="refusal"))), "refused"),
        (Runner(json.dumps(envelope(stop_reason="max_tokens"))), "truncated"),
    ],
)
def test_cli_errors_are_mapped_and_audited(store, runner, code):
    with pytest.raises(LLMError) as caught:
        ask(ClaudeCLILLM(store=store, runner=runner))
    assert caught.value.code == code
    assert "PRIVATE DETAIL" not in caught.value.message
    assert_failed_and_not_cached(store, code)


def test_factory_defaults_to_anthropic(store):
    client = create_llm_client(store=store)
    assert isinstance(client, AnthropicLLM)
    assert client.store is store and client.default_model == "claude-haiku-5-5"


def test_factory_routes_each_provider_from_settings(store, monkeypatch):
    monkeypatch.setenv("LUMEN_MODEL", "some-model")
    monkeypatch.setenv("LUMEN_LLM_PROVIDER", "local")
    local = create_llm_client(store=store)
    assert isinstance(local, OpenAICompatibleLLM)
    assert (local.provider, local.base_url, local.default_model) == ("local", LOCAL_URL, "some-model")

    monkeypatch.setenv("LUMEN_LLM_PROVIDER", "claude_cli")
    cli = create_llm_client(store=store)
    assert isinstance(cli, ClaudeCLILLM) and cli.default_model == "some-model"

    monkeypatch.setenv("LUMEN_LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("LUMEN_LLM_BASE_URL", REMOTE_URL + "/")
    remote = create_llm_client(store=store)
    assert isinstance(remote, OpenAICompatibleLLM)
    assert (remote.provider, remote.base_url) == ("openai_compat", REMOTE_URL)


@pytest.mark.parametrize(
    "arguments",
    [
        {"provider": "other"},
        {"provider": "ANTHROPIC"},
        {"provider": "local"},
        {"provider": "local", "model": "m", "base_url": REMOTE_URL},
        {"provider": "openai_compat", "model": "m"},
        {"provider": "openai_compat", "base_url": REMOTE_URL},
        {"base_url": LOCAL_URL},
        {"provider": "claude_cli", "base_url": LOCAL_URL},
        {"provider": "local", "model": "m", "response_format": "xml"},
    ],
)
def test_factory_refuses_incomplete_or_conflicting_settings(arguments):
    with pytest.raises(ValueError):
        create_llm_client(**arguments)


def test_factory_does_not_fall_back_when_credentials_are_missing(monkeypatch):
    monkeypatch.setenv("LUMEN_LLM_API_KEY_ENV", "MY_MISSING_CREDENTIAL")
    with pytest.raises(LLMError) as caught:
        create_llm_client("openai_compat", model="m", base_url=REMOTE_URL)
    assert caught.value.code == "no_credentials"


def test_failing_local_endpoint_is_not_replaced_by_another_provider(store):
    endpoint = Endpoint(httpx.ConnectError("refused"))
    llm = create_llm_client("local", store, model="m", transport=httpx.MockTransport(endpoint))
    with pytest.raises(LLMError) as caught:
        ask(llm)
    assert caught.value.code == "api_error"
    assert store.head().metadata["provider"] == "local"


def test_app_uses_the_selected_provider_and_reports_bad_settings(store, monkeypatch):
    monkeypatch.setattr(main, "_default_store", lambda: store)
    main._default_llm.cache_clear()
    monkeypatch.setenv("LUMEN_LLM_PROVIDER", "local")
    main.app.dependency_overrides[main.get_store] = lambda: store
    try:
        response = TestClient(main.app).post("/documents/doc-0000000000000000/claims")
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "invalid_configuration"
        with pytest.raises(HTTPException):
            main.get_llm()
        monkeypatch.setenv("LUMEN_MODEL", "m")
        assert isinstance(main.get_llm(), OpenAICompatibleLLM)
    finally:
        main._default_llm.cache_clear()
        main.app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "requested, served, basis",
    [
        ("my-alias", "claude-haiku-5-5", "published_price_table"),
        ("claude-haiku-5-5", "mystery-model", "unpriced_remote_unknown"),
    ],
)
def test_remote_cost_and_label_both_follow_the_served_model(store, requested, served, basis):
    endpoint = Endpoint(completion(json.dumps(GOOD), model=served))
    llm = http_llm(endpoint, store, base_url=REMOTE_URL)
    _, record = ask(llm, model=requested)
    assert record.params["cost_basis"] == basis
    assert (record.cost_usd is None) is (basis == "unpriced_remote_unknown")
    _, replayed = ask(llm, model=requested)
    assert replayed.replayed is True and len(endpoint.requests) == 1
    assert (replayed.cost_usd, replayed.params) == (record.cost_usd, record.params)


def test_remote_cost_is_unknown_when_usage_is_not_reported():
    reply = completion(json.dumps(GOOD), model="claude-haiku-5-5")
    reply["usage"] = None
    _, record = ask(http_llm(Endpoint(reply), base_url=REMOTE_URL))
    assert record.cost_usd is None and record.params["cost_basis"] == "usage_not_reported_unknown"


def test_failed_remote_call_records_its_cost_basis(store):
    with pytest.raises(LLMError):
        ask(http_llm(Endpoint(completion("oops")), store, base_url=REMOTE_URL))
    metadata = store.head().metadata
    assert metadata["cost_usd"] is None and metadata["params"]["cost_basis"] == "unpriced_remote_unknown"


@pytest.mark.parametrize("name", ["sk-RawCredential123", "lower_case", "1ABC", "MY VAR", "MY_VAR\n", "RAWCREDENTIAL123"])
def test_a_credential_given_as_a_variable_name_is_never_repeated(store, monkeypatch, name):
    with pytest.raises((ValueError, LLMError)) as caught:
        http_llm(Endpoint(), api_key_env=name)
    assert name.strip() not in str(caught.value)

    monkeypatch.setenv("LUMEN_LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("LUMEN_LLM_BASE_URL", REMOTE_URL)
    monkeypatch.setenv("LUMEN_MODEL", "m")
    monkeypatch.setenv("LUMEN_LLM_API_KEY_ENV", name.strip())
    monkeypatch.setattr(main, "_default_store", lambda: store)
    main._default_llm.cache_clear()
    main.app.dependency_overrides[main.get_store] = lambda: store
    try:
        response = TestClient(main.app).post("/documents/doc-0000000000000000/claims")
        assert response.status_code == 503
        assert name.strip() not in response.text
    finally:
        main._default_llm.cache_clear()
        main.app.dependency_overrides.clear()


def test_cli_reported_cost_is_labeled():
    _, record = ask(ClaudeCLILLM(runner=Runner(json.dumps(envelope()))))
    assert record.params["cost_basis"] == "claude_cli_reported_estimate"
    assert record.params["served_models"] == ["claude-haiku-5-5"]


@pytest.mark.parametrize("reported", [None, "0.1", True, -1, float("nan")])
def test_cli_cost_from_the_price_table_is_labeled_as_a_fallback(reported):
    _, record = ask(ClaudeCLILLM(runner=Runner(json.dumps(envelope(total_cost_usd=reported)))))
    assert record.cost_usd > 0
    assert record.params["cost_basis"] == "published_price_table_fallback"


def test_cli_partial_fallback_is_visible(store):
    models = {"claude-haiku-5-5": {"outputTokens": 9}, "claude-opus-5-5": {"outputTokens": 170}}
    runner = Runner(json.dumps(envelope(modelUsage=models)))
    _, record = ask(ClaudeCLILLM(store=store, runner=runner))
    assert record.params["served_models"] == ["claude-haiku-5-5", "claude-opus-5-5"]
    assert store.head().metadata["params"]["served_models"] == record.params["served_models"]


@pytest.mark.parametrize(
    "changes",
    [
        {"modelUsage": {"claude-haiku-5-5": {}, "claude-opus-5-5": {}}},
        {"modelUsage": {"mystery-model": {}}},
        {"usage": None},
    ],
)
def test_cli_cost_is_unknown_when_it_cannot_be_estimated(changes):
    _, record = ask(ClaudeCLILLM(runner=Runner(json.dumps(envelope(total_cost_usd=None, **changes)))))
    assert record.cost_usd is None and record.params["cost_basis"] == "unknown"
