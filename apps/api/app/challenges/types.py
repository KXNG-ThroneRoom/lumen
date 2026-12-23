from __future__ import annotations

import unicodedata
from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

MAX_QUOTED_CHARS = 300
MAX_EVIDENCE_CHARS = 1000
MAX_EXPLANATION_CHARS = 1000
MAX_REFERENCE_CHARS = 200

CHALLENGE_LIMITATIONS: list[str] = [
    "A challenge records what someone submitted. Lumen has not checked it, and an open challenge does not show that an "
    "output is wrong.",
    "Submitter and resolver labels are self-described. Lumen has no accounts and did not confirm who wrote an entry.",
    "Filing or resolving a challenge never changes a claim, a score or a stored result. An accepted correction needs a "
    "separate, versioned change.",
    "Entries are permanent and shown as written. A later decision is added beside earlier ones and never replaces them.",
]


def _written_text(value: str) -> str:
    if any(unicodedata.category(ch) == "Cs" or ch == "\x00" for ch in value):
        raise ValueError("the text contains characters that cannot be stored")
    if all(unicodedata.category(ch)[0] in "CZ" for ch in value):
        raise ValueError("the text is empty")
    return value.strip()


Written = AfterValidator(_written_text)
Reference = Annotated[str, Field(min_length=1, max_length=MAX_REFERENCE_CHARS), Written]
Explanation = Annotated[str, Field(min_length=1, max_length=MAX_EXPLANATION_CHARS), Written]


class ChallengeTargetKind(str, Enum):
    CLAIM = "claim"
    EVIDENCE_EDGE = "evidence_edge"
    COVERAGE_REPORT = "coverage_report"
    FRAMING_DETECTION = "framing_detection"
    RULE_VERSION = "rule_version"
    BRIEFING = "briefing"


class ChallengeSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    BLOCKING = "blocking"


class ChallengeStatus(str, Enum):
    OPEN = "open"
    ACCEPTED = "accepted"
    PARTIALLY_ACCEPTED = "partially_accepted"
    REJECTED_WITH_REASON = "rejected_with_reason"
    DEFERRED = "deferred"
    NEEDS_HUMAN_DECISION = "needs_human_decision"


SubmitterLabel = Literal["public_submitter", "publisher_right_of_reply", "auditor"]


def _decided(value: ChallengeStatus) -> ChallengeStatus:
    if value is ChallengeStatus.OPEN:
        raise ValueError("a resolution cannot set a challenge back to open")
    return value


ResolvedStatus = Annotated[ChallengeStatus, AfterValidator(_decided)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChallengeSubmission(_Strict):
    subject_document_id: Reference | None = None
    target_kind: ChallengeTargetKind
    target_id: Reference
    quoted_text: Annotated[str, Field(min_length=1, max_length=MAX_QUOTED_CHARS), Written]
    failure_mode: Explanation
    evidence_submitted: Annotated[str, Field(min_length=1, max_length=MAX_EVIDENCE_CHARS), Written]
    rule_version_referenced: Reference
    proposed_correction: Explanation
    severity: ChallengeSeverity
    reproducible: bool
    audit_ref: Reference | None = None
    submitted_by_label: SubmitterLabel = "public_submitter"


class ChallengeRecord(ChallengeSubmission):
    challenge_id: str
    status: ChallengeStatus = ChallengeStatus.OPEN
    created_at: datetime


class _Decision(_Strict):
    status: ResolvedStatus
    reason: Explanation
    resolver_label: Reference
    audit_ref: Reference | None = None


class ResolutionRequest(_Decision):
    idempotency_key: Reference | None = None


class ChallengeResolution(_Decision):
    resolution_id: str
    challenge_id: str
    resolved_at: datetime


class ChallengeView(_Strict):
    challenge: ChallengeRecord
    effective_status: ChallengeStatus
    resolutions: list[ChallengeResolution]


class ChallengeList(_Strict):
    schema_version: str = "lumen.challenges.v1"
    challenges: list[ChallengeView]
    total: int = Field(ge=0)
    limitations: list[str] = Field(min_length=1)
