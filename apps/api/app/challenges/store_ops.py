from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from ..audit import RULE_VERSION as LEDGER_RULE_VERSION
from ..audit import canonical_json
from ..background import RULE_VERSION as BACKGROUND_RULE_VERSION
from ..briefing_v1 import CLAIMS_RECORD_KIND, BriefingError, build_document_briefing
from ..briefing_v1 import RECORD_KIND as BRIEFING_RECORD_KIND
from ..coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from ..coverage import RULE_VERSION as INDEPENDENCE_RULE_VERSION
from ..coverage.matrix import MATRIX_RULE_VERSION
from ..evidence import RECORD_KIND as EVIDENCE_RECORD_KIND
from ..evidence import RULE_VERSION as EVIDENCE_RULE_VERSION
from ..rhetoric import RECORD_KIND as FRAMING_RECORD_KIND
from ..rhetoric import RULE_VERSION as FRAMING_RULE_VERSION
from ..scoring_v3 import RULE_VERSION_V3
from ..unmentioned import RECORD_KIND as UNMENTIONED_RECORD_KIND
from ..unmentioned import RULE_VERSION as UNMENTIONED_RULE_VERSION
from ..storage import StorageError, Store
from .types import (
    ChallengeRecord,
    ChallengeResolution,
    ChallengeSubmission,
    ChallengeTargetKind,
    ChallengeView,
    ResolutionRequest,
)

RECORD_KIND = "challenge"
RESOLUTION_RECORD_KIND = "challenge_resolution"
SUBMITTED_OPERATION = "challenge_submitted"
RESOLVED_OPERATION = "challenge_resolved"

_RULE_VERSION = re.compile(r"lumen\.[a-z_]{1,40}\.v\d{1,4}(?:\.\d{1,4}){0,2}")
KNOWN_RULE_VERSIONS = frozenset(
    {
        LEDGER_RULE_VERSION,
        RULE_VERSION_V3,
        EVIDENCE_RULE_VERSION,
        INDEPENDENCE_RULE_VERSION,
        MATRIX_RULE_VERSION,
        FRAMING_RULE_VERSION,
        UNMENTIONED_RULE_VERSION,
        BACKGROUND_RULE_VERSION,
    }
)
_VERSIONED_RECORD_KINDS = (
    EVIDENCE_RECORD_KIND,
    COVERAGE_RECORD_KIND,
    FRAMING_RECORD_KIND,
    BRIEFING_RECORD_KIND,
    UNMENTIONED_RECORD_KIND,
)


class ChallengeError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _edges(run: dict[str, Any]) -> Iterator[str]:
    for summary in run.get("claim_summaries", []):
        for group in ("supporting_edges", "contradicting_edges", "context_edges"):
            yield from (edge["edge_id"] for edge in summary.get(group, []))


def _framing_ids(run: dict[str, Any]) -> Iterator[str]:
    yield from (item["detection_id"] for item in run.get("devices", []))
    yield from (item["gap_id"] for item in run.get("headline_gaps", []))


def _target_ids(store: Store, document_id: str, kind: ChallengeTargetKind) -> Iterator[str]:
    if kind is ChallengeTargetKind.CLAIM:
        for run in store.list_records(CLAIMS_RECORD_KIND, subject_id=document_id):
            yield from (claim["claim_id"] for claim in run.get("claims", []))
    elif kind is ChallengeTargetKind.EVIDENCE_EDGE:
        for run in store.list_records(EVIDENCE_RECORD_KIND, subject_id=document_id):
            yield from _edges(run)
    elif kind is ChallengeTargetKind.COVERAGE_REPORT:
        yield from (report["report_id"] for report in store.list_records(COVERAGE_RECORD_KIND, subject_id=document_id))
    elif kind is ChallengeTargetKind.FRAMING_DETECTION:
        for run in store.list_records(FRAMING_RECORD_KIND, subject_id=document_id):
            yield from _framing_ids(run)
    elif kind is ChallengeTargetKind.BRIEFING:
        yield from (item["briefing_id"] for item in store.list_records(BRIEFING_RECORD_KIND, subject_id=document_id))
        try:
            yield build_document_briefing(document_id, store).briefing_id
        except (BriefingError, StorageError):
            return


def _recorded_rule_versions(store: Store) -> Iterator[str]:
    for kind in _VERSIONED_RECORD_KINDS:
        for body in store.list_records(kind):
            for part in (body, body.get("coverage_matrix"), body.get("unmentioned_details"), body.get("result")):
                if isinstance(part, dict) and isinstance(part.get("rule_version"), str):
                    yield part["rule_version"]
    yield from (event.rule_version for event in store.events())


def _is_rule_version(store: Store, value: str) -> bool:
    if value in KNOWN_RULE_VERSIONS:
        return True
    return _RULE_VERSION.fullmatch(value) is not None and value in _recorded_rule_versions(store)


def _check_target(store: Store, submission: ChallengeSubmission) -> None:
    document_id = submission.subject_document_id
    if document_id is not None and store.get_document(document_id) is None:
        raise ChallengeError("subject_document_not_found", "No stored document has the subject document ID given.")
    if submission.target_kind is ChallengeTargetKind.RULE_VERSION:
        if not _is_rule_version(store, submission.target_id):
            raise ChallengeError(
                "target_not_found", "Lumen has no such rule version. Current ones: " + ", ".join(sorted(KNOWN_RULE_VERSIONS)) + "."
            )
        return
    if document_id is None:
        raise ChallengeError("subject_document_required", "Name the document this output belongs to.")
    if submission.target_id not in _target_ids(store, document_id, submission.target_kind):
        raise ChallengeError(
            "target_not_found", f"That document has no stored {submission.target_kind.value} with the ID given."
        )


def _digest(payload: Any) -> str:
    return sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]


def _save_submission(store: Store, record: ChallengeRecord) -> ChallengeRecord:
    stored = store.put_record_with_event(
        RECORD_KIND,
        record.challenge_id,
        record.model_dump(mode="json"),
        subject_id=record.subject_document_id,
        operation=SUBMITTED_OPERATION,
        reason="Recorded a challenge as submitted. Its content and its author were not verified.",
        event_subject_id=record.subject_document_id or record.challenge_id,
        details={
            "challenge_id": record.challenge_id,
            "target_kind": record.target_kind.value,
            "target_id": record.target_id,
            "severity": record.severity.value,
            "submitted_by_label": record.submitted_by_label,
        },
        actor_type="human",
        actor_id="unverified.submitter",
    )
    return ChallengeRecord.model_validate(stored)


def _save_resolution(store: Store, record: ChallengeRecord, resolution: ChallengeResolution) -> ChallengeResolution:
    stored = store.put_record_with_event(
        RESOLUTION_RECORD_KIND,
        resolution.resolution_id,
        resolution.model_dump(mode="json"),
        subject_id=record.challenge_id,
        operation=RESOLVED_OPERATION,
        reason="Added a decision to a challenge. The original challenge and earlier decisions are unchanged.",
        event_subject_id=record.subject_document_id or record.challenge_id,
        details={
            "challenge_id": record.challenge_id,
            "resolution_id": resolution.resolution_id,
            "status": resolution.status.value,
            "resolver_label": resolution.resolver_label,
        },
        actor_type="human",
        actor_id="unverified.submitter",
    )
    return ChallengeResolution.model_validate(stored)


def submit_challenge(submission: ChallengeSubmission, store: Store) -> ChallengeRecord:
    _check_target(store, submission)
    content = submission.model_dump(mode="json")
    challenge_id = "chal-" + _digest(content)
    return _save_submission(
        store, ChallengeRecord(**content, challenge_id=challenge_id, created_at=datetime.now(timezone.utc))
    )


def _resolutions(store: Store, challenge_id: str | None = None) -> list[ChallengeResolution]:
    return [
        ChallengeResolution.model_validate(body)
        for body in store.list_records(RESOLUTION_RECORD_KIND, subject_id=challenge_id)
    ]


def _same_decision(resolution: ChallengeResolution, content: dict[str, Any]) -> bool:
    return resolution.model_dump(mode="json", include=set(content)) == content


def resolve_challenge(challenge_id: str, request: ResolutionRequest, store: Store) -> ChallengeResolution:
    stored = store.get_record(RECORD_KIND, challenge_id)
    if stored is None:
        raise ChallengeError("challenge_not_found", "No such challenge.")
    record = _save_submission(store, ChallengeRecord.model_validate(stored))
    history = _resolutions(store, challenge_id)
    latest = history[-1] if history else None
    content = request.model_dump(mode="json", exclude={"idempotency_key"})
    if request.idempotency_key is not None:
        identity = {"challenge_id": challenge_id, "idempotency_key": request.idempotency_key}
    elif latest is not None and _same_decision(latest, content):
        return _save_resolution(store, record, latest)
    else:
        identity = {"challenge_id": challenge_id, "previous": latest.resolution_id if latest else None, **content}
    resolution_id = "res-" + _digest(identity)
    prior = next((item for item in history if item.resolution_id == resolution_id), None)
    resolution = _save_resolution(
        store,
        record,
        prior
        or ChallengeResolution(
            **content, resolution_id=resolution_id, challenge_id=challenge_id, resolved_at=datetime.now(timezone.utc)
        ),
    )
    if not _same_decision(resolution, content):
        raise ChallengeError(
            "idempotency_key_reused", "This idempotency key already belongs to a different decision. Use a new key."
        )
    return resolution


def list_challenges(
    store: Store, subject_document_id: str | None = None, target_id: str | None = None
) -> list[ChallengeView]:
    records = [
        ChallengeRecord.model_validate(body)
        for body in store.list_records(RECORD_KIND, subject_id=subject_document_id)
    ]
    history: dict[str, list[ChallengeResolution]] = {}
    for item in _resolutions(store):
        history.setdefault(item.challenge_id, []).append(item)
    return [
        ChallengeView(
            challenge=record,
            effective_status=history[record.challenge_id][-1].status if record.challenge_id in history else record.status,
            resolutions=history.get(record.challenge_id, []),
        )
        for record in records
        if target_id is None or record.target_id == target_id
    ]
