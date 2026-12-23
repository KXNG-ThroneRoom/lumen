from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any

from pydantic import BaseModel

from ..audit import canonical_json
from ..briefing_v1 import CLAIMS_RECORD_KIND, BriefingError, build_document_briefing
from ..briefing_v1 import RECORD_KIND as BRIEFING_RECORD_KIND
from ..coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from ..evidence import RECORD_KIND as EVIDENCE_RECORD_KIND
from ..rhetoric import RECORD_KIND as FRAMING_RECORD_KIND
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
_lock = Lock()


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


def _check_target(store: Store, submission: ChallengeSubmission) -> None:
    document_id = submission.subject_document_id
    if document_id is not None and store.get_document(document_id) is None:
        raise ChallengeError("subject_document_not_found", "No stored document has the subject document ID given.")
    if submission.target_kind is ChallengeTargetKind.RULE_VERSION:
        if not _RULE_VERSION.fullmatch(submission.target_id):
            raise ChallengeError("target_not_found", "A rule version looks like lumen.rules.v0.3.")
        return
    if document_id is None:
        raise ChallengeError("subject_document_required", "Name the document this output belongs to.")
    if submission.target_id not in _target_ids(store, document_id, submission.target_kind):
        raise ChallengeError(
            "target_not_found", f"That document has no stored {submission.target_kind.value} with the ID given."
        )


def _digest(payload: Any) -> str:
    return sha256(canonical_json(payload).encode("utf-8")).hexdigest()[:16]


def _append_event_once(
    store: Store, *, operation: str, reason: str, kind: str, record_id: str, subject_id: str, body: BaseModel, details: dict[str, Any]
) -> None:
    if any(
        event.operation == operation and event.metadata.get("entry_id") == record_id
        for event in store.events(subject_id=subject_id)
    ):
        return
    store.append_event(
        operation=operation,
        reason=reason,
        input_payload={"entry_id": record_id},
        output_payload=body.model_dump(mode="json"),
        subject_id=subject_id,
        metadata={"entry_id": record_id, **details, "record_refs": [store.record_ref(kind, record_id)]},
        actor_type="human",
        actor_id="unverified.submitter",
    )


def _log_submission(store: Store, record: ChallengeRecord) -> None:
    _append_event_once(
        store,
        operation=SUBMITTED_OPERATION,
        reason="Recorded a challenge as submitted. Its content and its author were not verified.",
        kind=RECORD_KIND,
        record_id=record.challenge_id,
        subject_id=record.subject_document_id or record.challenge_id,
        body=record,
        details={
            "challenge_id": record.challenge_id,
            "target_kind": record.target_kind.value,
            "target_id": record.target_id,
            "severity": record.severity.value,
            "submitted_by_label": record.submitted_by_label,
        },
    )


def _log_resolution(store: Store, record: ChallengeRecord, resolution: ChallengeResolution) -> None:
    _append_event_once(
        store,
        operation=RESOLVED_OPERATION,
        reason="Added a decision to a challenge. The original challenge and earlier decisions are unchanged.",
        kind=RESOLUTION_RECORD_KIND,
        record_id=resolution.resolution_id,
        subject_id=record.subject_document_id or record.challenge_id,
        body=resolution,
        details={
            "challenge_id": record.challenge_id,
            "resolution_id": resolution.resolution_id,
            "status": resolution.status.value,
            "resolver_label": resolution.resolver_label,
        },
    )


def submit_challenge(submission: ChallengeSubmission, store: Store) -> ChallengeRecord:
    _check_target(store, submission)
    content = submission.model_dump(mode="json")
    challenge_id = "chal-" + _digest(content)
    with _lock:
        stored = store.get_record(RECORD_KIND, challenge_id)
        if stored is None:
            fresh = ChallengeRecord(**content, challenge_id=challenge_id, created_at=datetime.now(timezone.utc))
            stored = _insert(store, RECORD_KIND, challenge_id, fresh, submission.subject_document_id)
        record = ChallengeRecord.model_validate(stored)
        _log_submission(store, record)
    return record


def _insert(store: Store, kind: str, record_id: str, body: BaseModel, subject_id: str | None) -> dict[str, Any]:
    try:
        store.put_record(kind, record_id, body.model_dump(mode="json"), subject_id=subject_id)
    except StorageError:
        if store.get_record(kind, record_id) is None:
            raise
    stored = store.get_record(kind, record_id)
    if stored is None:
        raise StorageError(f"record {kind}/{record_id} was not stored")
    return stored


def _resolutions(store: Store, challenge_id: str | None = None) -> list[ChallengeResolution]:
    return [
        ChallengeResolution.model_validate(body)
        for body in store.list_records(RESOLUTION_RECORD_KIND, subject_id=challenge_id)
    ]


def resolve_challenge(challenge_id: str, request: ResolutionRequest, store: Store) -> ChallengeResolution:
    with _lock:
        stored = store.get_record(RECORD_KIND, challenge_id)
        if stored is None:
            raise ChallengeError("challenge_not_found", "No such challenge.")
        record = ChallengeRecord.model_validate(stored)
        _log_submission(store, record)
        history = _resolutions(store, challenge_id)
        latest = history[-1] if history else None
        content = request.model_dump(mode="json")
        repeated = latest is not None and latest.model_dump(mode="json", include=set(content)) == content
        if latest is not None and repeated:
            resolution = latest
        else:
            previous = latest.resolution_id if latest else None
            resolution_id = "res-" + _digest({"challenge_id": challenge_id, "previous": previous, **content})
            fresh = ChallengeResolution(
                **content, resolution_id=resolution_id, challenge_id=challenge_id, resolved_at=datetime.now(timezone.utc)
            )
            resolution = ChallengeResolution.model_validate(
                _insert(store, RESOLUTION_RECORD_KIND, resolution_id, fresh, challenge_id)
            )
        _log_resolution(store, record, resolution)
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
