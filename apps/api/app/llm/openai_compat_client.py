from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from .anthropic_client import MODEL_ENV_VAR
from .pricing import estimate_cost
from .recorded import ProviderReply, RecordedCall, count, extract_json_object
from .types import Effort, LLMCallRecord, LLMError, LLMUsage, PromptSpec, T

PROVIDER = "openai_compat"
LOCAL_PROVIDER = "local"
DEFAULT_LOCAL_BASE_URL = "http://localhost:11434/v1"
DEFAULT_TIMEOUT_SECONDS = 600.0

COST_LOCAL = "local_zero_assumed"
COST_UNPRICED = "unpriced_remote_unknown"
COST_NO_USAGE = "usage_not_reported_unknown"
COST_PRICED = "published_price_table"
_ENV_VAR_NAME = re.compile(r"[A-Z][A-Z0-9_]*")

ResponseFormat = Literal["json_schema", "json_object", "none"]
RESPONSE_FORMATS: tuple[str, ...] = ("json_schema", "json_object", "none")


def is_loopback_url(base_url: str) -> bool:
    host = (urlsplit(base_url).hostname or "").rstrip(".").casefold()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    try:
        parts = urlsplit(cleaned)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and (parts.port is None or parts.port > 0)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("The model endpoint base URL must be an absolute http or https URL.")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("The model endpoint base URL must not contain credentials, a query string or a fragment.")
    return cleaned


class OpenAICompatibleLLM:
    def __init__(
        self,
        *,
        base_url: str,
        default_model: str | None = None,
        store: Any | None = None,
        api_key: str | None = None,
        api_key_env: str | None = None,
        client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        response_format: ResponseFormat = "json_schema",
        provider: str = PROVIDER,
    ) -> None:
        if response_format not in RESPONSE_FORMATS:
            raise ValueError(f"Unknown response format {response_format!r}; use one of {', '.join(RESPONSE_FORMATS)}.")
        self.base_url = normalize_base_url(base_url)
        self.is_local = is_loopback_url(self.base_url)
        self.default_model = default_model or os.environ.get(MODEL_ENV_VAR) or None
        self.store = store
        self.provider = provider
        self.response_format = response_format
        self.timeout = timeout
        self._transport = transport
        self._client = client
        if api_key is None and api_key_env:
            if not _ENV_VAR_NAME.fullmatch(api_key_env):
                raise ValueError(
                    "LUMEN_LLM_API_KEY_ENV must be the name of an environment variable (capital letters, digits and "
                    "underscores), not the key itself."
                )
            api_key = os.environ.get(api_key_env)
            if not api_key:
                message = "The environment variable named in LUMEN_LLM_API_KEY_ENV is not set or is empty."
                raise LLMError("no_credentials", message)
        if api_key and not (api_key.isascii() and api_key.isprintable()):
            raise ValueError("The model endpoint API key contains characters that cannot be sent in a header.")
        self._api_key = api_key

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                transport=self._transport,
                timeout=self.timeout,
                follow_redirects=False,
                trust_env=not self.is_local,
            )
        return self._client

    def _cost(self, served_model: str, usage: LLMUsage) -> tuple[float | None, str]:
        if self.is_local:
            return 0.0, COST_LOCAL
        estimate = estimate_cost(served_model, usage)
        if estimate is None:
            return None, COST_UNPRICED
        if usage == LLMUsage():
            return None, COST_NO_USAGE
        return estimate, COST_PRICED

    def _request_body(
        self, prompt: PromptSpec, user_content: str, schema: type[T], model: str, max_tokens: int
    ) -> dict[str, Any]:
        json_schema = schema.model_json_schema()
        system = prompt.system
        if self.response_format != "json_schema":
            system += "\n\nReturn only one JSON object that matches this JSON Schema:\n" + json.dumps(
                json_schema, sort_keys=True
            )
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_content}],
            "max_tokens": max_tokens,
            "stream": False,
        }
        if self.response_format == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "strict": True, "schema": json_schema},
            }
        elif self.response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        return body

    def structured(
        self,
        *,
        prompt: PromptSpec,
        user_content: str,
        schema: type[T],
        model: str | None = None,
        effort: Effort = "medium",
        max_tokens: int = 16000,
    ) -> tuple[T, LLMCallRecord]:
        requested_model = model or self.default_model
        if not requested_model:
            raise ValueError(f"No model is selected. Set {MODEL_ENV_VAR} to a model the endpoint serves.")
        call = RecordedCall.begin(
            provider=self.provider,
            requested_model=requested_model,
            prompt=prompt,
            user_content=user_content,
            schema=schema,
            params={
                "effort": effort,
                "effort_sent": False,
                "max_tokens": max_tokens,
                "base_url": self.base_url,
                "response_format": self.response_format,
            },
            store=self.store,
        )
        replayed = call.replay(schema)
        if replayed is not None:
            return replayed

        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            response = self._http().post(
                f"{self.base_url}/chat/completions",
                json=self._request_body(prompt, user_content, schema, requested_model, max_tokens),
                headers=headers,
            )
        except httpx.TimeoutException:
            raise call.fail(LLMError("api_error", "The model endpoint timed out.")) from None
        except httpx.HTTPError as exc:
            message = f"Could not complete the request to the model endpoint ({type(exc).__name__})."
            raise call.fail(LLMError("api_error", message)) from None

        if not response.is_success:
            raise call.fail(_http_error(response.status_code))

        try:
            body = response.json()
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise call.fail(LLMError("invalid_output", "The model endpoint did not return a JSON object."))

        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), str) else ""
        finish_reason = choice.get("finish_reason") if isinstance(choice.get("finish_reason"), str) else None
        served_model = body["model"] if isinstance(body.get("model"), str) and body["model"] else requested_model
        usage = _usage(body)
        cost_usd, cost_basis = self._cost(served_model, usage)
        reply = ProviderReply(
            served_model=served_model,
            stop_reason=finish_reason,
            usage=usage,
            cost_usd=cost_usd,
            text=content,
            response_params={"cost_basis": cost_basis},
        )

        if finish_reason == "content_filter" or message.get("refusal"):
            raise call.fail(LLMError("refused", "The model declined the request."), reply)
        if finish_reason == "length":
            error = LLMError("truncated", f"The model's output hit a length limit (max_tokens={max_tokens}).")
            raise call.fail(error, reply)
        if finish_reason not in (None, "stop"):
            error = LLMError("invalid_output", "The model stopped for an unexpected reason for a structured call.")
            raise call.fail(error, reply)
        try:
            data = extract_json_object(content)
        except ValueError:
            error = LLMError("invalid_output", "The model's output was not a single valid JSON object.")
            raise call.fail(error, reply) from None
        return call.succeed(call.validated(data, schema, reply), reply)


def _http_error(status: int) -> LLMError:
    if status in (401, 403):
        return LLMError("no_credentials", f"The model endpoint rejected the credentials (HTTP {status}).")
    if status == 429:
        return LLMError("rate_limited", "The model endpoint's rate or spend limit was reached (HTTP 429).")
    if status in (503, 529):
        return LLMError("overloaded", f"The model endpoint is overloaded or unavailable (HTTP {status}).")
    return LLMError("api_error", f"The model endpoint returned HTTP {status}.")


def _usage(body: dict[str, Any]) -> LLMUsage:
    raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    details = raw.get("prompt_tokens_details") if isinstance(raw.get("prompt_tokens_details"), dict) else {}
    prompt_total = count(raw.get("prompt_tokens"))
    cached = min(count(details.get("cached_tokens")), prompt_total)
    return LLMUsage(
        input_tokens=prompt_total - cached,
        output_tokens=count(raw.get("completion_tokens")),
        cache_read_input_tokens=cached,
    )
