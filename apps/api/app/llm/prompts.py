"""Versioned prompts loaded from ``app/prompts/<prompt_id>.md``.

File format::

    ---
    id: claim_extraction
    version: 1
    ---
    <system prompt text>

``sha256`` is computed over the exact system text after the header, stripped of
leading and trailing whitespace, encoded as UTF-8.
"""

from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..audit import hash_payload
from .types import PromptSpec

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"

_PROMPT_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_HEADER_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")


class PromptError(ValueError):
    """A prompt file is missing or malformed."""


def load_prompt(prompt_id: str, prompts_dir: str | Path | None = None) -> PromptSpec:
    if not isinstance(prompt_id, str) or not _PROMPT_ID.match(prompt_id) or ".." in prompt_id:
        raise PromptError(f"invalid prompt id {prompt_id!r}")
    directory = Path(prompts_dir) if prompts_dir is not None else PROMPTS_DIR
    path = directory / f"{prompt_id}.md"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PromptError(f"prompt file not found: {path}") from None

    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise PromptError(f"prompt {prompt_id!r}: missing front-matter header (first line must be '---')")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        raise PromptError(f"prompt {prompt_id!r}: front-matter header is not closed with '---'") from None

    header: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = _HEADER_LINE.match(line)
        if match is None:
            raise PromptError(f"prompt {prompt_id!r}: malformed header line {line!r}")
        header[match.group(1)] = match.group(2)
    for key in ("id", "version"):
        if not header.get(key):
            raise PromptError(f"prompt {prompt_id!r}: header is missing {key!r}")
    if header["id"] != prompt_id:
        raise PromptError(f"prompt file {path.name}: header id {header['id']!r} does not match {prompt_id!r}")

    system = "\n".join(lines[end + 1 :]).strip()
    if not system:
        raise PromptError(f"prompt {prompt_id!r}: system text is empty")
    return PromptSpec(
        prompt_id=prompt_id,
        version=header["version"],
        system=system,
        sha256=sha256(system.encode("utf-8")).hexdigest(),
    )


# ------------------------------------------------------------------ call identity
# Shared by every LLMClient so cache keys mean the same thing across providers.


def text_sha256(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def schema_sha256(schema: type[BaseModel]) -> str:
    """sha256 of the canonical JSON of the schema's JSON Schema."""

    return hash_payload(schema.model_json_schema())


def output_sha256(obj: BaseModel) -> str:
    return hash_payload(obj.model_dump(mode="json"))


RESPONSE_PARAMS = frozenset({"cost_basis", "served_models"})


def compute_cache_key(
    *,
    provider: str,
    requested_model: str,
    prompt_sha256: str,
    input_sha256: str,
    schema_sha256: str,
    params: dict[str, Any],
) -> str:
    return hash_payload(
        {
            "provider": provider,
            "requested_model": requested_model,
            "prompt_sha256": prompt_sha256,
            "input_sha256": input_sha256,
            "schema_sha256": schema_sha256,
            "params": {key: value for key, value in params.items() if key not in RESPONSE_PARAMS},
        }
    )


def call_id_for(cache_key: str) -> str:
    return "llm-" + cache_key[:16]
