from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..llm.types import Effort, LLMCallRecord

RULE_VERSION = "lumen.evidence.v0.6"
MAX_RATIONALE_CHARS = 280
MAX_PROPOSED_QUOTE_CHARS = 300
MAX_PRIOR_CHECK_CHARS = 300
MAX_EVIDENCE_DOCUMENTS = 30
PRIOR_CHECK_DISCLAIMER = "Prior external examination shown as context only; not a Lumen verdict."

CheckerMethod = Literal["model_assisted", "deterministic_rule", "dual_checked"]
DifferenceKind = Literal["part", "unconfirmed", "other_count", "one_of_several"]
RunMethod = Literal["model_assisted", "deterministic_rule"]
RejectionReason = Literal[
    "quote_not_found",
    "quote_too_long",
    "quote_too_short",
    "quote_multi_sentence",
    "self_reference",
    "empty_quote",
    "unknown_claim",
    "embedded_instruction",
]

EVIDENCE_LIMITATIONS: list[str] = [
    "A stance says how one quoted passage relates to one claim. It is not a finding that the claim is true or false.",
    "Only the documents listed in this run were read. Evidence elsewhere was not looked for, so insufficient can mean "
    "not found rather than not there.",
    "Every quote shown was found word for word in the evidence document by code. A real quote can still be read wrongly.",
    "The fixed-rule checker compares English words, names, figures, dates and negation. It misses paraphrase, sarcasm "
    "and context from other sentences, and usually answers insufficient when unsure.",
    "With a model, a sentence that only the fixed rules read as for or against is counted only if it carries every name and "
    "key word of the claim. Otherwise it is listed but adds no stream to either side. A contradiction left out this way is "
    "always flagged as a checker disagreement; support is flagged only if the model read that document the opposite way.",
    "When a claim joins two statements, such as with 'and' or 'because', fixed rules check whether a passage states one of them: "
    "the same names, figures, dates and key words. It is shown as support for that part and never counted as "
    "support for the claim. Parts from different passages are not added together.",
    "A passage that differs on one of several figures in a claim is shown as differing on that part, and is not counted "
    "against the whole claim. Fixed rules decide this from the figures.",
    "Counts that can both be true, such as 'at least 12' and 'at least 20', are shown as another count, not as a contradiction. "
    "So is a lower count of people killed or injured in a report published up to seven days before the article. The rules "
    "cannot tell an outdated count from a mistaken one.",
    "If only the model reads a passage as a contradiction, and the fixed rules find no differing figure or date, no denial and "
    "no opposite action, it is shown as possibly against. It widens the band but does not lower the point, and cannot make a claim "
    "contradicted or contested by itself. A real contradiction in other words can land there. Support that only the model reads "
    "is still counted in full.",
    "Sentences longer than 60 words or 360 characters are never quoted or compared, and a model is shown only the closest "
    "few sentences per claim, or up to 16 when few are close.",
    "Streams are counted by the source-independence rules. A document that shares an origin with the article being checked "
    "is listed but never counted, for or against, even if it adds reporting of its own.",
    "How close a source is to the original is judged from its address, credits and wording. For pasted text those "
    "details were typed in by the user and are not verified.",
    "Earlier fact-checks are shown in their publisher's own words as context. They do not affect any stance or count.",
    "The only error rates for this step come from a small synthetic set and do not describe real news.",
]
MODEL_LIMITATION = (
    "A language model proposed these passages and stances. It can miss evidence, and a fresh run can differ, while a "
    "recorded run replays exactly."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceStance(str, Enum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    CONFLICTING = "conflicting"
    INSUFFICIENT = "insufficient"


class SourceProximity(str, Enum):
    PRIMARY_DOCUMENT = "primary_document"
    OFFICIAL_STATEMENT = "official_statement"
    DIRECT_REPORTING = "direct_reporting"
    SECONDHAND = "secondhand"
    WIRE_COPY = "wire_copy"
    SOCIAL_POST = "social_post"
    UNKNOWN = "unknown"


class OtherCount(_Strict):
    direction: Literal["higher", "lower"]
    figure: str
    claim_figure: str
    counted: Literal["killed", "injured"] | None = None
    earlier_report: bool = False


class EvidenceEdge(_Strict):
    edge_id: str
    claim_id: str
    evidence_document_id: str
    evidence_quote: str = Field(min_length=1)
    evidence_quote_start: int = Field(ge=0)
    evidence_quote_end: int = Field(ge=1)
    stance: EvidenceStance
    source_proximity: SourceProximity
    primary_hop_distance: int = Field(ge=0)
    cluster_id: str | None
    checker_method: CheckerMethod
    second_checker_stance: EvidenceStance | None
    checkers_disagree: bool = False
    disagreement_note: str | None = None
    rationale: str = Field(max_length=MAX_RATIONALE_CHARS)
    llm_call_id: str | None = None
    supported_part: str | None = None
    difference: DifferenceKind | None = None
    difference_note: str | None = None
    other_counts: list[OtherCount] = Field(default_factory=list)


class RejectedEvidenceEdge(_Strict):
    claim_id: str
    evidence_document_id: str
    proposed_quote: str = Field(max_length=MAX_PROPOSED_QUOTE_CHARS)
    proposed_stance: EvidenceStance
    reason: RejectionReason


class PriorFactCheckMatch(_Strict):
    match_id: str
    claim_id: str
    publisher: str
    published_at: str | None
    reviewed_claim: str
    publisher_verdict_verbatim: str
    source_url: str | None
    overlap_score: float = Field(ge=0, le=1)
    source_kind: Literal["claimreview_local_index", "prior_lumen_run"]
    disclaimer: Literal["Prior external examination shown as context only; not a Lumen verdict."] = PRIOR_CHECK_DISCLAIMER
    display_text: str = ""

    @model_validator(mode="after")
    def _derive_display_text(self) -> "PriorFactCheckMatch":
        self.display_text = (
            f"previously examined — {self.publisher}, {self.published_at or 'date not given'}, "
            f"publisher wording: {self.publisher_verdict_verbatim}"
        )
        return self


class SkippedPassage(_Strict):
    evidence_document_id: str
    passage_start: int = Field(ge=0)
    passage_end: int = Field(ge=1)
    reason: Literal["embedded_instruction"]


class ClaimEvidenceSummary(_Strict):
    claim_id: str
    overall_stance: EvidenceStance = EvidenceStance.INSUFFICIENT
    supporting_edges: list[EvidenceEdge]
    contradicting_edges: list[EvidenceEdge]
    context_edges: list[EvidenceEdge]
    supporting_independent_streams: int = Field(ge=0)
    contradicting_independent_streams: int = Field(ge=0)
    has_primary_support: bool
    has_primary_contradiction: bool
    any_checker_disagreement: bool
    prior_checks: list[PriorFactCheckMatch]
    skipped_passages: list[SkippedPassage] = Field(default_factory=list)


class EvidenceRun(_Strict):
    run_id: str
    subject_document_id: str
    claims_run_id: str
    coverage_report_id: str | None
    subject_cluster_id: str | None = None
    evidence_document_ids: list[str]
    method: RunMethod
    deterministic: bool
    model: str | None
    prompt_id: str | None
    prompt_version: int | None
    rule_version: str = RULE_VERSION
    claim_summaries: list[ClaimEvidenceSummary]
    rejected_edges: list[RejectedEvidenceEdge]
    llm_calls: list[LLMCallRecord]
    limitations: list[str] = Field(min_length=1)
    created_at: datetime


class EvidenceRequest(_Strict):
    evidence_document_ids: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_DOCUMENTS)
    use_latest_coverage: bool = True
    deterministic_only: bool = False
    model: str | None = Field(default=None, min_length=1, max_length=200)
    effort: Effort | None = None


class EvidenceLookup(_Strict):
    latest: EvidenceRun | None
    run_count: int = Field(ge=0)
    limitations: list[str] = Field(min_length=1)
