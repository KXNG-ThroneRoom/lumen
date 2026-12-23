"""Anthropic implementation of LLMClient: one structured request per call, recorded and replayable.

Constitution Article XVII: the model only proposes; the returned object is
validated against a Pydantic schema and every call is recorded with prompt hash,
model version, parameters and output hash. Article XII: recorded calls are kept
in the Store (kind ``llm_call``) and replayed exactly, without a network call.

Request shape (confirmed against the installed SDK, ``anthropic`` 2.19):

* ``client.beta.messages.with_raw_response.parse(..., output_format=Schema)``.
  ``parse`` merges ``output_format`` into ``output_config["format"]`` and keeps
  every other ``output_config`` key, so ``output_config={"effort": ...}`` and the
  schema both reach the API. The raw-response wrapper lets us read
  ``stop_reason`` *before* the SDK validates the text: ``parse`` validates every
  text block eagerly, so a truncated or refused partial would otherwise surface
  as a validation error instead of ``truncated`` / ``refused``.
* The beta namespace is used for every model because only it accepts
  ``fallbacks``; models that support server-side refusal fallback get
  ``betas=["server-side-fallback-2026-07-01"], fallbacks="default"``.
* No ``temperature`` / ``top_p`` / ``top_k`` / ``thinking`` and no forced
  ``tool_choice``: current models reject them.

Prompt and article text are never logged.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import anthropic
from pydantic import ValidationError

from ..storage import StorageError, Store
from .pricing import estimate_cost
from .prompts import (
    call_id_for,
    compute_cache_key,
    output_sha256,
    schema_sha256,
    text_sha256,
)
from .types import Effort, LLMCallRecord, LLMError, LLMUsage, PromptSpec, T

logger = logging.getLogger("lumen.llm")

PROVIDER = "anthropic"
MODEL_ENV_VAR = "LUMEN_MODEL"
DEFAULT_MODEL = "claude-haiku-5-5"
RECORD_KIND = "llm_call"

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models with server-side refusal fallback. Not Haiku 5.5: it has none, and a
# fallbacks list there is a 400.
FALLBACK_MODELS = frozenset({"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"})

NO_CREDENTIALS_MESSAGE = (
    "No Anthropic credentials are available to the Lumen server. Sign in with "
    "`ant auth login`, or set an Anthropic API key in the server's environment, "
    "then restart the server."
)


def _request_ref(exc: anthropic.APIStatusError) -> str:
    request_id = getattr(exc, "request_id", None)
    return f"HTTP {exc.status_code}" + (f", request {request_id}" if request_id else "")


def map_sdk_error(exc: BaseException) -> LLMError | None:
    """Map an SDK exception to an LLMError, most specific first. None if not an SDK error.

    The SDK has already retried whatever was retryable before raising.
    Server error messages are not copied, so request content cannot leak into logs.
    """

    if isinstance(exc, anthropic.CredentialsError):
        return LLMError("no_credentials", NO_CREDENTIALS_MESSAGE)
    if isinstance(exc, anthropic.AuthenticationError):
        return LLMError("no_credentials", f"{NO_CREDENTIALS_MESSAGE} (credentials rejected: {_request_ref(exc)})")
    if isinstance(exc, anthropic.RateLimitError):
        return LLMError("rate_limited", f"Anthropic rate or spend limit reached after retries ({_request_ref(exc)}).")
    if isinstance(exc, anthropic.OverloadedError):
        return LLMError("overloaded", f"Anthropic API overloaded after retries ({_request_ref(exc)}).")
    if isinstance(exc, anthropic.APIStatusError):
        return LLMError("api_error", f"Anthropic API error {type(exc).__name__} ({_request_ref(exc)}).")
    if isinstance(exc, anthropic.APITimeoutError):
        return LLMError("api_error", "Anthropic API request timed out after retries.")
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMError("api_error", "Could not connect to the Anthropic API after retries.")
    if isinstance(exc, anthropic.AnthropicError):
        return LLMError("api_error", f"Anthropic SDK error: {type(exc).__name__}.")
    if isinstance(exc, TypeError) and "authentication method" in str(exc):
        # The SDK raises a plain TypeError before sending when it resolved no credentials.
        return LLMError("no_credentials", NO_CREDENTIALS_MESSAGE)
    return None


def replay_recorded_call(
    stored: dict[str, Any], schema: type[T], *, cache_key: str
) -> tuple[T, LLMCallRecord]:
    """Rebuild (object, record) from a stored ``llm_call`` body; check its integrity."""

    try:
        record = LLMCallRecord.model_validate(stored["record"])
        obj = schema.model_validate(stored["output"])
    except (KeyError, TypeError, ValidationError):
        raise LLMError("invalid_output", "Recorded model call is unreadable or no longer matches its schema.") from None
    if record.cache_key != cache_key or output_sha256(obj) != record.output_sha256:
        raise LLMError("invalid_output", f"Recorded model call {record.call_id} failed its integrity check.")
    return obj, record.model_copy(update={"replayed": True, "latency_ms": 0})


class AnthropicLLM:
    """LLMClient backed by the Anthropic Messages API."""

    def __init__(
        self,
        *,
        store: Store | None = None,
        default_model: str | None = None,
        client: anthropic.Anthropic | None = None,
    ) -> None:
        self.store = store
        self.default_model = default_model or os.environ.get(MODEL_ENV_VAR) or DEFAULT_MODEL
        self._client = client

    def _sdk(self) -> anthropic.Anthropic:
        if self._client is None:
            try:
                # Zero-argument constructor: the SDK resolves credentials itself.
                self._client = anthropic.Anthropic()
            except anthropic.CredentialsError:
                raise LLMError("no_credentials", NO_CREDENTIALS_MESSAGE) from None
        return self._client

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
        use_fallbacks = requested_model in FALLBACK_MODELS
        params: dict[str, Any] = {"effort": effort, "max_tokens": max_tokens}
        if use_fallbacks:
            params["fallbacks"] = "default"

        input_sha = text_sha256(user_content)
        schema_sha = schema_sha256(schema)
        cache_key = compute_cache_key(
            provider=PROVIDER,
            requested_model=requested_model,
            prompt_sha256=prompt.sha256,
            input_sha256=input_sha,
            schema_sha256=schema_sha,
            params=params,
        )
        call_id = call_id_for(cache_key)

        if self.store is not None:
            stored = self.store.get_record(RECORD_KIND, call_id)
            if stored is not None:
                logger.info("llm call %s replayed from store", call_id)
                return replay_recorded_call(stored, schema, cache_key=cache_key)

        request: dict[str, Any] = {
            "model": requested_model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": prompt.system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user_content}],
            "output_config": {"effort": effort},
            "output_format": schema,
        }
        if use_fallbacks:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"

        call = _CallInfo(
            call_id=call_id,
            cache_key=cache_key,
            requested_model=requested_model,
            prompt=prompt,
            input_sha256=input_sha,
            schema_sha256=schema_sha,
            params=params,
        )

        started = time.monotonic()
        try:
            raw = self._sdk().beta.messages.with_raw_response.parse(**request)
            body = raw.json()
        except LLMError as exc:
            raise self._failed(call, exc, latency_ms=_elapsed_ms(started)) from None
        except Exception as exc:
            mapped = map_sdk_error(exc)
            if mapped is None:
                raise
            raise self._failed(call, mapped, latency_ms=_elapsed_ms(started)) from None
        latency_ms = _elapsed_ms(started)
        if not isinstance(body, dict):
            body = {}

        # Check stop_reason before reading any output. Every rejected response
        # is still a real, billed call: it is audited, never cached.
        stop_reason = body.get("stop_reason")
        if stop_reason == "refusal":
            category = _stop_category(body)
            raise self._failed(
                call,
                LLMError("refused", f"The model declined the request (category: {category or 'not given'})."),
                latency_ms=latency_ms,
                body=body,
            ) from None
        if stop_reason == "max_tokens":
            raise self._failed(
                call,
                LLMError("truncated", f"The model's output hit max_tokens={max_tokens} before finishing."),
                latency_ms=latency_ms,
                body=body,
            ) from None
        if stop_reason != "end_turn":
            raise self._failed(
                call,
                LLMError("invalid_output", f"Unexpected stop_reason {stop_reason!r} for a structured call."),
                latency_ms=latency_ms,
                body=body,
            ) from None

        invalid = LLMError("invalid_output", f"The model's output did not match schema {schema.__name__}.")
        try:
            message = raw.parse()
            parsed = message.parsed_output
            if parsed is None:
                invalid = LLMError("invalid_output", "The response contained no structured output.")
                raise ValueError("no structured output")
            obj = schema.model_validate(parsed)
        except (ValidationError, ValueError):
            raise self._failed(call, invalid, latency_ms=latency_ms, body=body) from None

        usage = _usage_from_body(body)
        served_model = str(message.model or requested_model)
        record = call.record(
            served_model=served_model,
            output_sha256=output_sha256(obj),
            stop_reason=stop_reason,
            usage=usage,
            latency_ms=latency_ms,
        )
        logger.info(
            "llm call %s model=%s served=%s latency_ms=%d in=%d out=%d",
            call_id, requested_model, served_model, latency_ms, usage.input_tokens, usage.output_tokens,
        )

        if self.store is not None:
            record_call(self.store, record, obj)
        return obj, record

    def _failed(
        self,
        call: "_CallInfo",
        error: LLMError,
        *,
        latency_ms: int,
        body: dict[str, Any] | None = None,
    ) -> LLMError:
        """Audit a failed call (ledger event only, never cached) and return the error to raise."""

        record: LLMCallRecord | None = None
        stop_category: str | None = None
        if body is not None:
            stop_category = _stop_category(body)
            record = call.record(
                served_model=str(body.get("model") or call.requested_model),
                output_sha256=text_sha256(_response_text(body)),
                stop_reason=body.get("stop_reason"),
                usage=_usage_from_body(body),
                latency_ms=latency_ms,
            )
        logger.warning("llm call %s failed: %s", call.call_id, error.code)
        if self.store is not None:
            record_failed_call(
                self.store,
                call_id=call.call_id,
                error_code=error.code,
                requested_model=call.requested_model,
                prompt=call.prompt,
                input_sha256=call.input_sha256,
                schema_sha256=call.schema_sha256,
                params=call.params,
                latency_ms=latency_ms,
                record=record,
                stop_category=stop_category,
            )
        return LLMError(error.code, error.message, record=record)


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _stop_category(body: dict[str, Any]) -> str | None:
    details = body.get("stop_details")
    category = details.get("category") if isinstance(details, dict) else None
    return category if isinstance(category, str) else None


def _response_text(body: dict[str, Any]) -> str:
    content = body.get("content")
    if not isinstance(content, list):
        return ""
    return "".join(
        block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text"
    )


def _usage_from_body(body: dict[str, Any]) -> LLMUsage:
    raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return LLMUsage(
        input_tokens=raw.get("input_tokens") or 0,
        output_tokens=raw.get("output_tokens") or 0,
        cache_read_input_tokens=raw.get("cache_read_input_tokens") or 0,
        cache_creation_input_tokens=raw.get("cache_creation_input_tokens") or 0,
    )


@dataclass(frozen=True)
class _CallInfo:
    call_id: str
    cache_key: str
    requested_model: str
    prompt: PromptSpec
    input_sha256: str
    schema_sha256: str
    params: dict[str, Any]
    provider: str = PROVIDER

    def record(
        self, *, served_model: str, output_sha256: str, stop_reason: str | None, usage: LLMUsage, latency_ms: int
    ) -> LLMCallRecord:
        return LLMCallRecord(
            call_id=self.call_id,
            cache_key=self.cache_key,
            provider=self.provider,
            requested_model=self.requested_model,
            served_model=served_model,
            prompt_id=self.prompt.prompt_id,
            prompt_version=self.prompt.version,
            prompt_sha256=self.prompt.sha256,
            input_sha256=self.input_sha256,
            schema_sha256=self.schema_sha256,
            params=self.params,
            output_sha256=output_sha256,
            stop_reason=stop_reason,
            usage=usage,
            # Priced at the model that served the call (a fallback may differ); None if unknown.
            cost_usd=estimate_cost(served_model, usage),
            latency_ms=latency_ms,
            replayed=False,
            created_at=datetime.now(timezone.utc),
        )


# ------------------------------------------------------------------ audit trail
# Shared with FakeLLM so both clients leave the same trail.


def _call_input_payload(record_like: dict[str, Any]) -> dict[str, Any]:
    keys = ("requested_model", "prompt_sha256", "input_sha256", "schema_sha256", "params")
    return {key: record_like[key] for key in keys}


def record_call(store: Store, record: LLMCallRecord, obj: Any, *, subject_id: str | None = None) -> None:
    """Store a successful call for replay and append a ``model_call_recorded`` event that hashes it."""

    body = {"record": record.model_dump(mode="json"), "output": obj.model_dump(mode="json")}
    try:
        store.put_record(RECORD_KIND, record.call_id, body)
    except StorageError:
        # A concurrent identical call recorded (and audited) first; keep the earlier record.
        if store.get_record(RECORD_KIND, record.call_id) is None:
            raise
        return
    dumped = record.model_dump(mode="json")
    store.append_event(
        operation="model_call_recorded",
        reason="Record a model proposal and its audit record (models propose, rules decide).",
        input_payload=_call_input_payload(dumped),
        output_payload={"output_sha256": record.output_sha256},
        subject_id=subject_id,
        metadata={
            "call_id": record.call_id,
            "provider": record.provider,
            "requested_model": record.requested_model,
            "served_model": record.served_model,
            "prompt_id": record.prompt_id,
            "prompt_version": record.prompt_version,
            "params": record.params,
            "usage": dumped["usage"],
            "cost_usd": record.cost_usd,
            "record_refs": [store.record_ref(RECORD_KIND, record.call_id)],
        },
        actor_type="model",
        actor_id=f"{record.provider}/{record.served_model}",
        model_version=record.served_model,
        prompt_hash=record.prompt_sha256,
    )


def record_failed_call(
    store: Store,
    *,
    call_id: str,
    error_code: str,
    requested_model: str,
    prompt: PromptSpec,
    input_sha256: str,
    schema_sha256: str,
    params: dict[str, Any],
    latency_ms: int,
    record: LLMCallRecord | None,
    stop_category: str | None = None,
    provider: str = PROVIDER,
    subject_id: str | None = None,
) -> None:
    """Append a ``model_call_failed`` event. Nothing is cached; response text is only hashed."""

    served = record.served_model if record is not None else None
    metadata: dict[str, Any] = {
        "call_id": call_id,
        "provider": provider,
        "error_code": error_code,
        "requested_model": requested_model,
        "served_model": served,
        "prompt_id": prompt.prompt_id,
        "prompt_version": prompt.version,
        "prompt_sha256": prompt.sha256,
        "input_sha256": input_sha256,
        "schema_sha256": schema_sha256,
        "params": params,
        "latency_ms": latency_ms,
        "response_received": record is not None,
        "stop_reason": record.stop_reason if record is not None else None,
        "stop_category": stop_category,
        "usage": record.usage.model_dump(mode="json") if record is not None else None,
        "cost_usd": record.cost_usd if record is not None else None,
        # sha256 of the concatenated returned text blocks; never the text itself.
        "response_text_sha256": record.output_sha256 if record is not None else None,
    }
    store.append_event(
        operation="model_call_failed",
        reason=f"Model call failed ({error_code}); recorded for audit, not cached for replay.",
        input_payload=_call_input_payload(metadata),
        output_payload={"error_code": error_code, "response_text_sha256": metadata["response_text_sha256"]},
        subject_id=subject_id,
        metadata=metadata,
        actor_type="model",
        actor_id=f"{provider}/{served or requested_model}",
        model_version=served or requested_model,
        prompt_hash=prompt.sha256,
    )
