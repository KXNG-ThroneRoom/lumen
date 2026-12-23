"""Shared types for model-assisted steps.

Constitution Article XVII: models propose, deterministic rules decide; every
model call is recorded with prompt hash, model version, parameters and output
hash. Article XII: recorded calls are cached so a replay is exact.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict

T = TypeVar("T", bound=BaseModel)

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class PromptSpec(BaseModel):
    """A versioned prompt loaded from app/prompts/<prompt_id>.md."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_id: str
    version: str
    system: str
    sha256: str  # sha256 hex of the exact system text


class LLMUsage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


class LLMCallRecord(BaseModel):
    """Everything needed to audit and exactly replay one model call."""

    model_config = ConfigDict(extra="forbid")

    call_id: str  # "llm-" + first 16 hex of cache_key
    cache_key: str  # sha256 over provider, requested_model, prompt sha, input sha, schema sha, params
    provider: str
    requested_model: str
    served_model: str  # what the provider reports; differs if a fallback served the call
    prompt_id: str
    prompt_version: str
    prompt_sha256: str
    input_sha256: str
    schema_sha256: str
    params: dict[str, Any]  # effort, max_tokens, ...
    output_sha256: str
    stop_reason: str | None
    usage: LLMUsage
    cost_usd: float | None  # estimate from the published price table; None when the model's price is unknown
    latency_ms: int
    replayed: bool  # True when served from Lumen's own recorded-call store, not the provider
    created_at: datetime


class LLMError(Exception):
    """A model step failed in a way callers must handle explicitly."""

    def __init__(self, code: str, message: str, *, record: LLMCallRecord | None = None) -> None:
        # code: no_credentials | refused | rate_limited | overloaded | truncated | invalid_output | api_error
        # record: audit record of the failed call when the provider returned a response.
        super().__init__(message)
        self.code = code
        self.message = message
        self.record = record


class LLMClient(Protocol):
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
        """Return a schema-validated object and the audit record for the call. Raises LLMError."""
        ...
