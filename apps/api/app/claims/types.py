"""Shared types for claim extraction.

A claim is only accepted if its quote is found verbatim in the article text
(Constitution Article XVII, rule 3). Offsets are computed by code, never
trusted from a model.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..llm.types import LLMCallRecord


class ClaimKind(str, Enum):
    FACTUAL = "factual"  # a checkable statement about the world
    STATISTICAL = "statistical"  # a number, rate, amount or comparison
    QUOTE = "quote"  # legacy: older runs used this; attribution is now the separate `attributed` flag
    CAUSAL = "causal"  # X caused / led to Y
    PREDICTION = "prediction"  # about the future
    OPINION = "opinion"  # value judgment; kept so readers can see it was not treated as fact


class VerifiabilityKind(str, Enum):
    CHECKABLE = "checkable"
    CHECKABLE_WITH_MISSING_CONTEXT = "checkable_with_missing_context"
    NOT_CHECKABLE_OPINION = "not_checkable_opinion"
    NOT_CHECKABLE_FUTURE = "not_checkable_future"
    NOT_CHECKABLE_UNFALSIFIABLE = "not_checkable_unfalsifiable"


_VERIFIABILITY_BY_KIND = {
    ClaimKind.OPINION: VerifiabilityKind.NOT_CHECKABLE_OPINION,
    ClaimKind.PREDICTION: VerifiabilityKind.NOT_CHECKABLE_FUTURE,
}


def default_verifiability(kind: ClaimKind) -> VerifiabilityKind:
    return _VERIFIABILITY_BY_KIND.get(kind, VerifiabilityKind.CHECKABLE)


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: str  # "<document_id>-c<NNN>"
    text: str  # self-contained restatement; adds nothing the article does not say
    quote: str  # exact substring of the article text
    quote_start: int  # character offsets into the article text, computed by code
    quote_end: int
    paragraph_index: int
    kind: ClaimKind
    asserted_by: str  # "the article" or the named person/organization the article attributes it to
    attributed: bool = False  # set by code: True when asserted_by is someone other than the article itself
    checkable: bool  # could evidence, in principle, support or contradict it?
    ambiguity_note: str | None = None  # what is unclear without more context, if anything
    # Constitution Article V: every displayed claim carries a status and a reason. Set by code.
    status: str = "unchecked"
    status_reason: str = "No evidence has been looked for yet, so nothing supports or contradicts this claim."
    attribution_warning: str | None = None  # set by code when the quote reads as reported speech but no speaker was named
    verifiability: VerifiabilityKind = VerifiabilityKind.CHECKABLE
    anonymous_attribution: bool = False
    missing_denominator: bool = False
    decontextualized_context: str | None = None

    @model_validator(mode="after")
    def _default_verifiability_from_kind(self) -> "ExtractedClaim":
        if "verifiability" not in self.model_fields_set:
            self.verifiability = default_verifiability(self.kind)
        return self


class RejectedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    quote: str
    reason: str  # e.g. "quote_not_found", "empty_claim", "duplicate"


class ExtractionStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paragraphs: int
    words: int
    proposed: int
    accepted: int
    rejected: int


class ExtractionRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    document_id: str
    text_sha256: str
    method: str = "model_assisted"
    deterministic: bool = False  # model-assisted steps are non-deterministic (Constitution Article XII)
    model: str
    prompt_id: str
    prompt_version: str
    claims: list[ExtractedClaim]
    rejected: list[RejectedClaim]
    stats: ExtractionStats
    llm_calls: list[LLMCallRecord]
    limitations: list[str] = Field(min_length=1)
    created_at: datetime
