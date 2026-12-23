from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any

from .anthropic_client import DEFAULT_MODEL, MODEL_ENV_VAR
from .pricing import estimate_cost
from .recorded import ProviderReply, RecordedCall, count, extract_json_object
from .types import Effort, LLMCallRecord, LLMError, LLMUsage, PromptSpec, T

PROVIDER = "claude_cli"
DEFAULT_BINARY = "claude"
DEFAULT_TIMEOUT_SECONDS = 600.0
COST_REPORTED = "claude_cli_reported_estimate"
COST_FALLBACK = "published_price_table_fallback"
COST_UNKNOWN = "unknown"

Runner = Callable[..., Any]

_AUTH_FAILURE = re.compile(
    r"not logged in|please run /login|run `?claude (?:auth )?login|invalid api key|authentication[_ ]error|"
    r"oauth token (?:has )?expired|invalid authentication credentials",
    re.I,
)


class ClaudeCLILLM:
    def __init__(
        self,
        *,
        store: Any | None = None,
        default_model: str | None = None,
        runner: Runner | None = None,
        binary: str = DEFAULT_BINARY,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.store = store
        self.default_model = default_model or os.environ.get(MODEL_ENV_VAR) or DEFAULT_MODEL
        self.binary = binary
        self.timeout = timeout
        self._runner: Runner = runner or subprocess.run

    def _command(self, prompt: PromptSpec, schema: type[T], model: str, effort: Effort) -> list[str]:
        return [
            self.binary,
            "-p",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema.model_json_schema(), sort_keys=True),
            "--model",
            model,
            "--effort",
            effort,
            "--system-prompt",
            prompt.system,
            "--tools",
            "",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
        ]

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
        call = RecordedCall.begin(
            provider=PROVIDER,
            requested_model=requested_model,
            prompt=prompt,
            user_content=user_content,
            schema=schema,
            params={"effort": effort, "max_tokens": max_tokens},
            store=self.store,
        )
        replayed = call.replay(schema)
        if replayed is not None:
            return replayed

        try:
            with tempfile.TemporaryDirectory(prefix="lumen-claude-cli-") as workdir:
                completed = self._runner(
                    self._command(prompt, schema, requested_model, effort),
                    input=user_content,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                    check=False,
                    cwd=workdir,
                    env={**os.environ, "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_tokens)},
                )
        except FileNotFoundError:
            message = "The `claude` command was not found. Install Claude Code and sign in on the Lumen server."
            raise call.fail(LLMError("no_credentials", message)) from None
        except subprocess.TimeoutExpired:
            raise call.fail(LLMError("api_error", "The `claude` command timed out.")) from None
        except (OSError, ValueError) as exc:
            message = f"The `claude` command could not be started ({type(exc).__name__})."
            raise call.fail(LLMError("api_error", message)) from None

        stdout = completed.stdout or ""
        envelope = _envelope(stdout)
        reply = None if envelope is None else _reply(envelope, requested_model)
        if completed.returncode != 0 or (envelope is not None and envelope.get("is_error")):
            raise call.fail(_cli_error(completed.returncode, envelope, stdout, completed.stderr or ""), reply)
        if envelope is None or reply is None:
            raise call.fail(LLMError("invalid_output", "The `claude` command did not return its JSON envelope."))
        if envelope.get("subtype", "success") != "success":
            error = LLMError("invalid_output", "The `claude` command ended without a structured result.")
            raise call.fail(error, reply)
        if envelope.get("stop_reason") == "refusal":
            raise call.fail(LLMError("refused", "The model declined the request."), reply)
        if envelope.get("stop_reason") == "max_tokens":
            error = LLMError("truncated", f"The model's output hit max_tokens={max_tokens} before finishing.")
            raise call.fail(error, reply)

        data = envelope.get("structured_output")
        if data is None:
            try:
                data = extract_json_object(reply.text)
            except ValueError:
                error = LLMError("invalid_output", "The response contained no structured output.")
                raise call.fail(error, reply) from None
        return call.succeed(call.validated(data, schema, reply), reply)


def _envelope(stdout: str) -> dict[str, Any] | None:
    try:
        value = json.loads(stdout)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _cli_error(returncode: int, envelope: dict[str, Any] | None, stdout: str, stderr: str) -> LLMError:
    status = envelope.get("api_error_status") if envelope is not None else None
    detail = str(envelope.get("result") or "") if envelope is not None else stdout
    if status in (401, 403) or _AUTH_FAILURE.search(f"{detail}\n{stderr}"):
        return LLMError("no_credentials", "The `claude` command is not signed in, or its credentials were rejected.")
    if status == 429:
        return LLMError("rate_limited", "Claude's rate or usage limit was reached.")
    if status in (503, 529):
        return LLMError("overloaded", "Claude is overloaded.")
    if envelope is not None and envelope.get("subtype") == "error_max_structured_output_retries":
        return LLMError("invalid_output", "The model could not produce output matching the schema.")
    suffix = f", API status {status}" if isinstance(status, int) else ""
    return LLMError("api_error", f"The `claude` command failed (exit code {returncode}{suffix}).")


def _reply(envelope: dict[str, Any], requested_model: str) -> ProviderReply:
    raw = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    usage = LLMUsage(
        input_tokens=count(raw.get("input_tokens")),
        output_tokens=count(raw.get("output_tokens")),
        cache_read_input_tokens=count(raw.get("cache_read_input_tokens")),
        cache_creation_input_tokens=count(raw.get("cache_creation_input_tokens")),
    )
    served_model = _served_model(envelope, requested_model)
    served_models = _served_models(envelope)
    cost_usd, cost_basis = _cost(envelope, served_model, served_models, usage)
    response_params: dict[str, Any] = {"cost_basis": cost_basis}
    if served_models:
        response_params["served_models"] = served_models
    structured = envelope.get("structured_output")
    result = envelope.get("result")
    return ProviderReply(
        served_model=served_model,
        stop_reason=envelope["stop_reason"] if isinstance(envelope.get("stop_reason"), str) else None,
        usage=usage,
        cost_usd=cost_usd,
        text=json.dumps(structured, sort_keys=True) if structured is not None else (result if isinstance(result, str) else ""),
        response_params=response_params,
    )


def _cost(
    envelope: dict[str, Any], served_model: str, served_models: list[str], usage: LLMUsage
) -> tuple[float | None, str]:
    reported = envelope.get("total_cost_usd")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool) and math.isfinite(reported) and reported >= 0:
        return float(reported), COST_REPORTED
    if len(served_models) > 1 or usage == LLMUsage():
        return None, COST_UNKNOWN
    estimate = estimate_cost(served_model, usage)
    return estimate, COST_UNKNOWN if estimate is None else COST_FALLBACK


def _served_models(envelope: dict[str, Any]) -> list[str]:
    by_model = envelope.get("modelUsage")
    return sorted(by_model) if isinstance(by_model, dict) else []


def _served_model(envelope: dict[str, Any], requested_model: str) -> str:
    names = _served_models(envelope)
    if not names or requested_model in names:
        return requested_model
    return ",".join(names)
