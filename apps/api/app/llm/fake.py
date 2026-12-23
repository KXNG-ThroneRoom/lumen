"""FakeLLM: a scripted LLMClient for tests and offline runs. Makes no network calls."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ValidationError

from ..storage import Store
from .anthropic_client import RECORD_KIND, record_call, record_failed_call, replay_recorded_call
from .prompts import call_id_for, compute_cache_key, output_sha256, schema_sha256, text_sha256
from .types import Effort, LLMCallRecord, LLMError, LLMUsage, PromptSpec, T

PROVIDER = "fake"
DEFAULT_FAKE_MODEL = "fake-model"


@dataclass(frozen=True)
class FakeCall:
    """One call FakeLLM received, for assertions in tests."""

    prompt: PromptSpec
    user_content: str
    schema: type[BaseModel]
    model: str
    effort: str
    max_tokens: int


# A scripted output: a dict or model instance to return, or an LLMError to raise.
Scripted = dict[str, Any] | BaseModel | LLMError
Responder = Callable[[FakeCall], Scripted]


class FakeLLM:
    """Return scripted outputs in order (list) or from a callable, validated against the schema.

    ``FakeLLM([{"claims": []}, LLMError("refused", "no")])`` returns the first
    output, then raises the error. A callable receives the ``FakeCall`` and may
    return an output, return an ``LLMError`` or raise one.

    With a ``store`` it leaves the same trail as AnthropicLLM: successful calls
    are recorded (``llm_call`` + ``model_call_recorded``) and replayed on a
    repeat, failures append ``model_call_failed`` and are never cached.
    """

    def __init__(
        self,
        script: Sequence[Scripted] | Responder,
        *,
        default_model: str = DEFAULT_FAKE_MODEL,
        store: Store | None = None,
    ) -> None:
        self.store = store
        if callable(script):
            self._responder: Responder | None = script
            self._queue: list[Scripted] = []
        else:
            self._responder = None
            self._queue = list(script)
        self.default_model = default_model
        self.calls: list[FakeCall] = []

    def _next(self, call: FakeCall) -> Scripted:
        if self._responder is not None:
            return self._responder(call)
        if not self._queue:
            raise RuntimeError(f"FakeLLM script exhausted after {len(self.calls)} call(s)")
        return self._queue.pop(0)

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
        params: dict[str, Any] = {"effort": effort, "max_tokens": max_tokens}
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
                return replay_recorded_call(stored, schema, cache_key=cache_key)

        call = FakeCall(prompt, user_content, schema, requested_model, effort, max_tokens)
        self.calls.append(call)

        def make_record(output_hash: str, output_chars: int, stop_reason: str | None = "end_turn") -> LLMCallRecord:
            return LLMCallRecord(
                call_id=call_id,
                cache_key=cache_key,
                provider=PROVIDER,
                requested_model=requested_model,
                served_model=requested_model,
                prompt_id=prompt.prompt_id,
                prompt_version=prompt.version,
                prompt_sha256=prompt.sha256,
                input_sha256=input_sha,
                schema_sha256=schema_sha,
                params=params,
                output_sha256=output_hash,
                stop_reason=stop_reason,
                # Rough token estimate (~4 characters per token) so usage looks realistic.
                usage=LLMUsage(
                    input_tokens=max(1, (len(prompt.system) + len(user_content)) // 4),
                    output_tokens=max(1, output_chars // 4),
                ),
                cost_usd=0.0,
                latency_ms=0,
                replayed=False,
                created_at=datetime.now(timezone.utc),
            )

        def fail(error: LLMError, record: LLMCallRecord | None) -> LLMError:
            if self.store is not None:
                record_failed_call(
                    self.store,
                    call_id=call_id,
                    error_code=error.code,
                    requested_model=requested_model,
                    prompt=prompt,
                    input_sha256=input_sha,
                    schema_sha256=schema_sha,
                    params=params,
                    latency_ms=0,
                    record=record,
                    provider=PROVIDER,
                )
            return LLMError(error.code, error.message, record=record)

        try:
            scripted = self._next(call)
        except LLMError as exc:
            raise fail(exc, exc.record) from None
        if isinstance(scripted, LLMError):
            raise fail(scripted, scripted.record)
        try:
            data = scripted.model_dump(mode="json") if isinstance(scripted, BaseModel) else scripted
            obj = schema.model_validate(data)
        except ValidationError:
            text = json.dumps(data, sort_keys=True, default=str)
            raise fail(
                LLMError("invalid_output", f"Scripted output does not match schema {schema.__name__}."),
                make_record(text_sha256(text), len(text)),
            ) from None

        record = make_record(output_sha256(obj), len(obj.model_dump_json()))
        if self.store is not None:
            record_call(self.store, record, obj)
        return obj, record
