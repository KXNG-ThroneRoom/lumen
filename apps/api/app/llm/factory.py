from __future__ import annotations

import os
from typing import Any

import httpx

from .anthropic_client import DEFAULT_MODEL, MODEL_ENV_VAR, AnthropicLLM
from .claude_cli_client import ClaudeCLILLM, Runner
from .openai_compat_client import (
    DEFAULT_LOCAL_BASE_URL,
    LOCAL_PROVIDER,
    OpenAICompatibleLLM,
    is_loopback_url,
    normalize_base_url,
)
from .openai_compat_client import PROVIDER as OPENAI_COMPAT_PROVIDER
from .types import LLMClient

PROVIDER_ENV_VAR = "LUMEN_LLM_PROVIDER"
BASE_URL_ENV_VAR = "LUMEN_LLM_BASE_URL"
API_KEY_NAME_ENV_VAR = "LUMEN_LLM_API_KEY_ENV"
RESPONSE_FORMAT_ENV_VAR = "LUMEN_LLM_RESPONSE_FORMAT"
DEFAULT_PROVIDER = "anthropic"
PROVIDERS = ("anthropic", LOCAL_PROVIDER, OPENAI_COMPAT_PROVIDER, "claude_cli")


def _setting(value: str | None, env_var: str) -> str | None:
    chosen = value if value is not None else os.environ.get(env_var)
    return (chosen or "").strip() or None


def configured_model() -> str | None:
    provider = _setting(None, PROVIDER_ENV_VAR) or DEFAULT_PROVIDER
    fallback = None if provider in (LOCAL_PROVIDER, OPENAI_COMPAT_PROVIDER) else DEFAULT_MODEL
    return _setting(None, MODEL_ENV_VAR) or fallback


def create_llm_client(
    provider: str | None = None,
    store: Any | None = None,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    api_key_env: str | None = None,
    response_format: str | None = None,
    http_client: httpx.Client | None = None,
    transport: httpx.BaseTransport | None = None,
    runner: Runner | None = None,
) -> LLMClient:
    selected = _setting(provider, PROVIDER_ENV_VAR) or DEFAULT_PROVIDER
    if selected not in PROVIDERS:
        raise ValueError(f"Unknown model provider {selected!r}. Set {PROVIDER_ENV_VAR} to one of: {', '.join(PROVIDERS)}.")
    chosen_model = _setting(model, MODEL_ENV_VAR)
    chosen_url = _setting(base_url, BASE_URL_ENV_VAR)

    if selected not in (LOCAL_PROVIDER, OPENAI_COMPAT_PROVIDER):
        if chosen_url is not None:
            raise ValueError(
                f"A model endpoint base URL is set, but the selected provider is {selected!r}, which does not use it. "
                f"Set {PROVIDER_ENV_VAR} to local or openai_compat, or remove {BASE_URL_ENV_VAR}."
            )
        if selected == "claude_cli":
            return ClaudeCLILLM(store=store, default_model=chosen_model, runner=runner)
        return AnthropicLLM(store=store, default_model=chosen_model)

    if chosen_url is None:
        if selected == OPENAI_COMPAT_PROVIDER:
            raise ValueError(f"The openai_compat provider needs an endpoint. Set {BASE_URL_ENV_VAR}.")
        chosen_url = DEFAULT_LOCAL_BASE_URL
    chosen_url = normalize_base_url(chosen_url)
    if selected == LOCAL_PROVIDER and not is_loopback_url(chosen_url):
        raise ValueError("The local provider only accepts an endpoint on this machine. Use openai_compat for any other host.")
    if chosen_model is None:
        raise ValueError(f"The {selected} provider has no default model. Set {MODEL_ENV_VAR} to a model the endpoint serves.")
    return OpenAICompatibleLLM(
        base_url=chosen_url,
        default_model=chosen_model,
        store=store,
        api_key=api_key,
        api_key_env=None if api_key else _setting(api_key_env, API_KEY_NAME_ENV_VAR),
        client=http_client,
        transport=transport,
        response_format=_setting(response_format, RESPONSE_FORMAT_ENV_VAR) or "json_schema",
        provider=selected,
    )
