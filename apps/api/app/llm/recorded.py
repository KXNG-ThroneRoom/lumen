from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ValidationError

from ..storage import Store
from .anthropic_client import RECORD_KIND, record_call, record_failed_call, replay_recorded_call
from .prompts import call_id_for, compute_cache_key, output_sha256, schema_sha256, text_sha256
from .types import LLMCallRecord, LLMError, LLMUsage, PromptSpec, T

_THINKING = re.compile(r"\A\s*<think>.*?</think>", re.S | re.I)
_FENCED = re.compile(r"```(?:json)?\s*\n(.*?)\n?\s*```", re.S | re.I)


@dataclass(frozen=True)
class ProviderReply:
    served_model: str
    stop_reason: str | None
    usage: LLMUsage
    cost_usd: float | None
    text: str
    response_params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RecordedCall:
    provider: str
    requested_model: str
    prompt: PromptSpec
    input_sha256: str
    schema_sha256: str
    params: dict[str, Any]
    cache_key: str
    call_id: str
    store: Store | None
    started: float

    @classmethod
    def begin(
        cls,
        *,
        provider: str,
        requested_model: str,
        prompt: PromptSpec,
        user_content: str,
        schema: type[BaseModel],
        params: dict[str, Any],
        store: Store | None,
    ) -> "RecordedCall":
        input_sha = text_sha256(user_content)
        schema_sha = schema_sha256(schema)
        cache_key = compute_cache_key(
            provider=provider,
            requested_model=requested_model,
            prompt_sha256=prompt.sha256,
            input_sha256=input_sha,
            schema_sha256=schema_sha,
            params=params,
        )
        return cls(
            provider=provider,
            requested_model=requested_model,
            prompt=prompt,
            input_sha256=input_sha,
            schema_sha256=schema_sha,
            params=params,
            cache_key=cache_key,
            call_id=call_id_for(cache_key),
            store=store,
            started=time.monotonic(),
        )

    def replay(self, schema: type[T]) -> tuple[T, LLMCallRecord] | None:
        if self.store is None:
            return None
        stored = self.store.get_record(RECORD_KIND, self.call_id)
        if stored is None:
            return None
        return replay_recorded_call(stored, schema, cache_key=self.cache_key)

    def succeed(self, obj: T, reply: ProviderReply) -> tuple[T, LLMCallRecord]:
        record = self._record(reply, output_sha256(obj))
        if self.store is not None:
            record_call(self.store, record, obj)
        return obj, record

    def fail(self, error: LLMError, reply: ProviderReply | None = None) -> LLMError:
        record = None if reply is None else self._record(reply, text_sha256(reply.text))
        if self.store is not None:
            record_failed_call(
                self.store,
                call_id=self.call_id,
                error_code=error.code,
                requested_model=self.requested_model,
                prompt=self.prompt,
                input_sha256=self.input_sha256,
                schema_sha256=self.schema_sha256,
                params=self.params if record is None else record.params,
                latency_ms=self._elapsed_ms(),
                record=record,
                provider=self.provider,
            )
        return LLMError(error.code, error.message, record=record)

    def validated(self, data: Any, schema: type[T], reply: ProviderReply) -> T:
        try:
            return schema.model_validate(data)
        except ValidationError:
            error = LLMError("invalid_output", f"The model's output did not match schema {schema.__name__}.")
            raise self.fail(error, reply) from None

    def _elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def _record(self, reply: ProviderReply, output_hash: str) -> LLMCallRecord:
        return LLMCallRecord(
            call_id=self.call_id,
            cache_key=self.cache_key,
            provider=self.provider,
            requested_model=self.requested_model,
            served_model=reply.served_model,
            prompt_id=self.prompt.prompt_id,
            prompt_version=self.prompt.version,
            prompt_sha256=self.prompt.sha256,
            input_sha256=self.input_sha256,
            schema_sha256=self.schema_sha256,
            params={**self.params, **reply.response_params},
            output_sha256=output_hash,
            stop_reason=reply.stop_reason,
            usage=reply.usage,
            cost_usd=reply.cost_usd,
            latency_ms=self._elapsed_ms(),
            replayed=False,
            created_at=datetime.now(timezone.utc),
        )


def count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def extract_json_object(text: str) -> dict[str, Any]:
    body = _THINKING.sub("", text, count=1).strip()
    fenced = _FENCED.findall(body)
    if len(fenced) == 1 and not body.startswith("{"):
        body = fenced[0].strip()
    start = body.find("{")
    if start == -1:
        raise ValueError("no JSON object in the response")
    try:
        value, end = json.JSONDecoder().raw_decode(body, start)
    except RecursionError:
        raise ValueError("the JSON object is nested too deeply") from None
    if "{" in body[end:]:
        raise ValueError("more than one JSON object in the response")
    return value
