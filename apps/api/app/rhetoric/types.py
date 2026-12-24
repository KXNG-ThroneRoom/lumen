from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ..llm.types import Effort, LLMCallRecord
from .neutral import contains_forbidden_intent_word, require_no_intent_words

ANALYSIS_LABEL = "analysis, not fact"
RESTATEMENT_LABEL = "illustrative neutral restatement"
RULE_VERSION = "lumen.framing.v0.3"
MAX_SPAN_WORDS = 50
MAX_SPAN_CHARS = 360
MAX_GAP_SPAN_CHARS = 240
MAX_REJECTED_QUOTE_CHARS = 300
MAX_REJECTED_TECHNIQUE_CHARS = 100
WITHHELD_SPAN = "[withheld: ungrounded span]"
WITHHELD_TECHNIQUE = "[withheld: unknown technique]"
WITHHELD_WORDING = "[withheld: blocked wording]"

AnalysisLabel = Literal["analysis, not fact"]
FramingMethod = Literal["deterministic_rule", "model_assisted"]
NeutralText = Annotated[str, AfterValidator(require_no_intent_words)]
GapType = Literal[
    "number_mismatch", "attribution_shift", "question_headline", "conditional_omission", "entity_absent_from_body"
]
DeviceRejection = Literal[
    "span_not_found",
    "span_too_short",
    "span_too_long",
    "forbidden_intent_word",
    "missing_required_cue",
    "unknown_technique",
    "duplicate_span",
]

FRAMING_LIMITATIONS: list[str] = [
    "This is analysis, not fact. A device or a headline difference describes wording. It does not show that anything is "
    "untrue, and it says nothing about anyone's motives or character.",
    "Nothing listed here changes any claim's status or confidence band.",
    "The same wording can be fair, quoted, ironic or part of a legal or technical term. The quoted text is shown so you "
    "can judge it.",
    "The fixed rules know a short list of English words and phrases. They miss most devices, and an empty list does not "
    "mean the wording is neutral.",
    "Quoted speech is separated from the article's own wording by its quotation marks and nearby reporting words. "
    "Reported speech without quotation marks is listed as the article's wording, with a note.",
    "Headline differences are found by comparing shared words, figures and fixed cue words. A paraphrase, an unusual unit "
    "or a figure written another way can be reported wrongly or missed.",
    "Sentences longer than 2,000 characters are checked only for loaded, fearful or exaggerated phrases.",
    "The error rate of this step has not been measured.",
]
NO_HEADLINE_LIMITATION = "No headline is stored for this document, so the headline was not compared with the text."
MODEL_LIMITATION = (
    "A language model proposed some of these devices and any restatements. Code checked every quote word for word, but not "
    "whether the technique was named well. A fresh run can differ, while a recorded run replays exactly."
)
PARTIAL_MODEL_LIMITATION = "The article is long, so the model read only its first part. The fixed rules read all of it."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TechniqueId(str, Enum):
    LOADED_LANGUAGE = "loaded_language"
    NAME_CALLING_LABELING = "name_calling_labeling"
    APPEAL_TO_FEAR_PREJUDICE = "appeal_to_fear_prejudice"
    FLAG_WAVING = "flag_waving"
    EXAGGERATION_MINIMISATION = "exaggeration_minimisation"
    CAUSAL_OVERSIMPLIFICATION = "causal_oversimplification"
    FALSE_DILEMMA = "false_dilemma"
    WHATABOUTISM = "whataboutism"
    RED_HERRING = "red_herring"
    STRAW_MAN = "straw_man"
    DOUBT_QUESTIONING_REPUTATION = "doubt_questioning_reputation"
    APPEAL_TO_AUTHORITY = "appeal_to_authority"
    APPEAL_TO_POPULARITY = "appeal_to_popularity"
    SLOGAN = "slogan"
    CONVERSATION_KILLER = "conversation_killer"
    GUILT_BY_ASSOCIATION = "guilt_by_association"
    APPEAL_TO_HYPOCRISY = "appeal_to_hypocrisy"
    OBFUSCATION_VAGUENESS = "obfuscation_vagueness"
    APPEAL_TO_TIME = "appeal_to_time"
    REPETITION = "repetition"
    APPEAL_TO_VALUES = "appeal_to_values"
    CONSEQUENTIALISM_SLIPPERY_SLOPE = "consequentialism_slippery_slope"
    BANDWAGON = "bandwagon"
    ANONYMOUS_ATTRIBUTION = "anonymous_attribution"
    MISSING_DENOMINATOR = "missing_denominator"
    HEADLINE_BODY_GAP = "headline_body_gap"


class DeviceScope(str, Enum):
    ARTICLE_DEVICE = "article_device"
    ATTRIBUTED_DEVICE = "attributed_device"


class NeutralRestatement(_Strict):
    text: NeutralText
    label: Literal["illustrative neutral restatement"] = RESTATEMENT_LABEL
    verified: bool
    rejection_reason: str | None = None

    @model_validator(mode="after")
    def _only_verified_text_is_shown(self) -> "NeutralRestatement":
        if self.verified and (not self.text.strip() or self.rejection_reason is not None):
            raise ValueError("a verified restatement needs text and no rejection reason")
        if not self.verified and (self.text or not self.rejection_reason):
            raise ValueError("an unverified restatement shows no text and says why")
        return self


class DeviceDetection(_Strict):
    detection_id: str
    technique_id: TechniqueId
    family: NeutralText
    span_quote: str = Field(min_length=1, max_length=MAX_SPAN_CHARS)
    span_start: int = Field(ge=0)
    span_end: int = Field(ge=1)
    paragraph_index: int = Field(ge=1)
    device_scope: DeviceScope
    speaker_note: NeutralText | None = None
    mechanism_explanation: NeutralText
    detection_method: FramingMethod
    neutral_restatement: NeutralRestatement | None = None
    analysis_label: AnalysisLabel = ANALYSIS_LABEL

    @model_validator(mode="after")
    def _offsets_fit_the_quote(self) -> "DeviceDetection":
        if self.span_end - self.span_start != len(self.span_quote):
            raise ValueError("the offsets do not match the quoted span")
        if self.device_scope is DeviceScope.ATTRIBUTED_DEVICE and not self.speaker_note:
            raise ValueError("an attributed device needs a speaker note")
        return self


_KNOWN_TECHNIQUES = frozenset(item.value for item in TechniqueId)
_PLACEHOLDERS = frozenset({WITHHELD_SPAN, WITHHELD_TECHNIQUE, WITHHELD_WORDING})
_WITHHELD_BY_REASON = {
    "span_not_found": WITHHELD_SPAN,
    "unknown_technique": WITHHELD_TECHNIQUE,
    "forbidden_intent_word": WITHHELD_WORDING,
}


class RejectedDevice(_Strict):
    proposed_technique: str = Field(max_length=MAX_REJECTED_TECHNIQUE_CHARS)
    proposed_quote: str = Field(max_length=MAX_REJECTED_QUOTE_CHARS)
    reason: DeviceRejection

    @model_validator(mode="before")
    @classmethod
    def _withhold_unchecked_text(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        technique, quote = data.get("proposed_technique"), data.get("proposed_quote")
        if not isinstance(technique, str) or not isinstance(quote, str):
            return data
        withheld = _WITHHELD_BY_REASON.get(str(data.get("reason")))
        shown = technique.strip().casefold()
        if technique in _PLACEHOLDERS:
            shown = technique
        elif shown not in _KNOWN_TECHNIQUES or data.get("reason") == "unknown_technique":
            shown = WITHHELD_WORDING if contains_forbidden_intent_word(technique) else WITHHELD_TECHNIQUE
        if contains_forbidden_intent_word(quote):
            withheld = withheld or WITHHELD_WORDING
        return {**data, "proposed_technique": shown, "proposed_quote": withheld or quote}


class HeadlineBodyGap(_Strict):
    gap_id: str
    gap_type: GapType
    headline_span: str = Field(min_length=1, max_length=MAX_GAP_SPAN_CHARS)
    body_span: str | None = Field(max_length=MAX_GAP_SPAN_CHARS)
    explanation: NeutralText
    analysis_label: AnalysisLabel = ANALYSIS_LABEL


class FramingRun(_Strict):
    run_id: str
    document_id: str
    text_sha256: str
    analysis_label: AnalysisLabel = ANALYSIS_LABEL
    affects_claim_scoring: Literal[False] = False
    rule_version: str = RULE_VERSION
    method: FramingMethod
    deterministic: bool
    model: str | None
    prompt_id: str | None
    prompt_version: int | None
    headline_gaps: list[HeadlineBodyGap]
    devices: list[DeviceDetection]
    rejected: list[RejectedDevice]
    llm_calls: list[LLMCallRecord]
    limitations: list[str] = Field(min_length=1)
    created_at: datetime


class FramingRequest(_Strict):
    deterministic_only: bool = False
    model: str | None = Field(default=None, min_length=1, max_length=200)
    effort: Effort | None = None


class FramingLookup(_Strict):
    analysis_label: AnalysisLabel = ANALYSIS_LABEL
    latest: FramingRun | None
    run_count: int = Field(ge=0)
    limitations: list[str] = Field(min_length=1)
