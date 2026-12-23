"""Model-call layer: versioned prompts, structured calls, audit records and exact replay."""

from .anthropic_client import AnthropicLLM
from .claude_cli_client import ClaudeCLILLM
from .factory import configured_model, create_llm_client
from .fake import FakeCall, FakeLLM
from .openai_compat_client import OpenAICompatibleLLM
from .pricing import estimate_cost
from .prompts import PromptError, load_prompt
from .types import Effort, LLMCallRecord, LLMClient, LLMError, LLMUsage, PromptSpec

__all__ = [
    "AnthropicLLM",
    "ClaudeCLILLM",
    "Effort",
    "FakeCall",
    "FakeLLM",
    "LLMCallRecord",
    "LLMClient",
    "LLMError",
    "LLMUsage",
    "OpenAICompatibleLLM",
    "PromptError",
    "PromptSpec",
    "configured_model",
    "create_llm_client",
    "estimate_cost",
    "load_prompt",
]
