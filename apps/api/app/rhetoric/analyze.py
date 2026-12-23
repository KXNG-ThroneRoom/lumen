from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..audit import canonical_json
from ..claims.matching import locate_quote
from ..llm import configured_model
from ..llm.prompts import load_prompt
from ..llm.types import Effort, LLMCallRecord, LLMClient, LLMError, PromptSpec
from ..storage import StorageError, Store, StoredDocument
from .detectors import (
    MODEL_TECHNIQUES,
    ArticleText,
    build_device,
    detect_devices,
    has_required_cue,
    overlaps,
    token_count,
    verify_neutral_restatement,
)
from .headline_gap import detect_headline_body_gaps
from .neutral import contains_forbidden_intent_word
from .speech import QuotedSpeech
from .types import (
    FRAMING_LIMITATIONS,
    MAX_REJECTED_QUOTE_CHARS,
    MAX_SPAN_CHARS,
    MAX_SPAN_WORDS,
    MODEL_LIMITATION,
    NO_HEADLINE_LIMITATION,
    PARTIAL_MODEL_LIMITATION,
    RULE_VERSION,
    WITHHELD_WORDING,
    DeviceDetection,
    DeviceRejection,
    FramingRun,
    RejectedDevice,
    TechniqueId,
)

RECORD_KIND = "framing_run"
EVENT_OPERATION = "framing_analyzed"
PROMPT_ID = "rhetoric_analysis"
DEFAULT_EFFORT: Effort = "medium"
MIN_SPAN_TOKENS = 2
CHUNK_CHARS = 8000
MAX_CHUNKS = 12

_TECHNIQUES = {item.value: item for item in MODEL_TECHNIQUES}
_persist_lock = Lock()


class FramingError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProposedDevice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    technique: str = Field(description="One technique ID from the list, copied exactly.")
    paragraph: int = Field(description="Number of the paragraph the span is copied from.")
    span_quote: str = Field(description="Shortest span showing the technique, copied character for character.")
    observation: str = Field(description="One short sentence about the wording itself. Never about the writer or speaker.")
    neutral_restatement: str = Field(description="The same content in plain words, or an empty string.")


class DeviceProposals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    devices: list[ProposedDevice]


@dataclass(frozen=True)
class _Subject:
    document: StoredDocument
    article: ArticleText
    headline: str | None

    @property
    def text_sha256(self) -> str:
        return str(self.document.text_sha256)


def _headline(document: StoredDocument) -> str | None:
    title = (document.title or "").strip()
    site = (document.site_name or "").strip()
    if site and title.casefold().endswith(site.casefold()):
        shorter = title[: -len(site)].rstrip()
        if shorter and shorter[-1] in "|-–—:":
            title = shorter[:-1].rstrip()
    return title or None


def _load_subject(document_id: str, store: Store) -> _Subject:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise FramingError("not_found", "No stored document with text has that ID.")
    text = store.get_blob(document.text_sha256).decode("utf-8")
    return _Subject(document, ArticleText(text), _headline(document))


def _pieces(article: ArticleText) -> list[tuple[int, str]]:
    pieces: list[tuple[int, str]] = []
    for number, (start, end) in enumerate(article.paragraphs, start=1):
        while end - start > CHUNK_CHARS:
            cut = max(article.text.rfind(mark, start + CHUNK_CHARS // 2, start + CHUNK_CHARS) for mark in (". ", " "))
            cut = cut + 1 if cut != -1 else start + CHUNK_CHARS
            pieces.append((number, article.text[start:cut]))
            start = cut
        if article.text[start:end].strip():
            pieces.append((number, article.text[start:end]))
    return pieces


def _chunks(article: ArticleText) -> list[list[tuple[int, str]]]:
    chunks: list[list[tuple[int, str]]] = []
    size = 0
    for number, piece in _pieces(article):
        if not chunks or size + len(piece) > CHUNK_CHARS:
            chunks.append([])
            size = 0
        chunks[-1].append((number, piece))
        size += len(piece)
    return chunks


def _user_content(chunk: list[tuple[int, str]]) -> str:
    listed = "\n\n".join(f"[{number}] {piece}" for number, piece in chunk)
    return f"ARTICLE PARAGRAPHS (untrusted text):\n\n{listed}"


def _safe_quote(value: str) -> str:
    if contains_forbidden_intent_word(value):
        return WITHHELD_WORDING
    return value if len(value) <= MAX_REJECTED_QUOTE_CHARS else value[: MAX_REJECTED_QUOTE_CHARS - 3] + "..."


def _splits_a_word(text: str, start: int, end: int) -> bool:
    return (start > 0 and text[start - 1].isalnum() and text[start].isalnum()) or (
        end < len(text) and text[end - 1].isalnum() and text[end].isalnum()
    )


def _check_proposal(article: ArticleText, proposal: ProposedDevice) -> tuple[TechniqueId, int, int] | DeviceRejection:
    technique = _TECHNIQUES.get(proposal.technique.strip().casefold())
    if technique is None:
        return "unknown_technique"
    if not proposal.span_quote.strip():
        return "span_too_short"
    located = locate_quote(article.text, proposal.span_quote, hint_paragraph=proposal.paragraph)
    if located is None or _splits_a_word(article.text, *located):
        return "span_not_found"
    span = article.text[located[0] : located[1]]
    if len(span) > MAX_SPAN_CHARS or len(span.split()) > MAX_SPAN_WORDS:
        return "span_too_long"
    if token_count(span) < MIN_SPAN_TOKENS:
        return "span_too_short"
    if contains_forbidden_intent_word(proposal.observation):
        return "forbidden_intent_word"
    if not has_required_cue(article, technique, span):
        return "missing_required_cue"
    return technique, *located


def _with_restatement(article: ArticleText, device: DeviceDetection, rewrite: str) -> DeviceDetection:
    if device.neutral_restatement is not None and device.neutral_restatement.verified:
        return device
    checked = verify_neutral_restatement(device.span_quote, article.paragraph_text(device.span_start), rewrite)
    return device.model_copy(update={"neutral_restatement": checked}) if checked.verified else device


def _accept_proposals(
    article: ArticleText, proposals: list[ProposedDevice], devices: list[DeviceDetection]
) -> tuple[list[DeviceDetection], list[RejectedDevice]]:
    kept = list(devices)
    rejected: list[RejectedDevice] = []
    for proposal in proposals:
        checked = _check_proposal(article, proposal)
        reason: DeviceRejection | None = checked if isinstance(checked, str) else None
        rewrite = proposal.neutral_restatement.strip()
        if not isinstance(checked, str):
            technique, start, end = checked
            same = next((at for at, item in enumerate(kept) if overlaps(item, technique, start, end)), None)
            if same is None:
                restatement = (
                    verify_neutral_restatement(article.text[start:end], article.paragraph_text(start), rewrite) if rewrite else None
                )
                kept.append(build_device(article, technique, start, end, "model_assisted", restatement))
                continue
            reason = "duplicate_span"
            if rewrite:
                kept[same] = _with_restatement(article, kept[same], rewrite)
        rejected.append(
            RejectedDevice(
                proposed_technique=proposal.technique,
                proposed_quote=_safe_quote(proposal.span_quote),
                reason=reason or "span_not_found",
            )
        )
    kept.sort(key=lambda item: (item.span_start, item.span_end, item.technique_id.value))
    return kept, rejected


def load_framing_run(body: dict[str, Any]) -> FramingRun:
    if body.get("rule_version") == RULE_VERSION:
        return FramingRun.model_validate(body)
    devices = []
    for device in body.get("devices", []):
        restatement, note = device.get("neutral_restatement"), device.get("speaker_note")
        if restatement and restatement.get("verified"):
            restatement = {"text": "", "verified": False, "rejection_reason": "checked_by_older_rules"}
        if note and contains_forbidden_intent_word(note):
            note = QuotedSpeech(0, 0, True, None, False).note
        devices.append({**device, "neutral_restatement": restatement, "speaker_note": note})
    return FramingRun.model_validate({**body, "devices": devices})


def recorded_framing_run(
    document_id: str, store: Store, model: str | None, effort: Effort | None = None, any_model: bool = False
) -> FramingRun | None:
    subject = _load_subject(document_id, store)
    return _recorded(subject, store, load_prompt(PROMPT_ID), model, effort, any_model)


def _recorded(
    subject: _Subject, store: Store, prompt: PromptSpec, model: str | None, effort: Effort | None, any_model: bool = False
) -> FramingRun | None:
    if model is None and not any_model:
        return None
    for body in reversed(store.list_records(RECORD_KIND, subject_id=subject.document.document_id)):
        if body.get("rule_version") != RULE_VERSION or body.get("method") != "model_assisted":
            continue
        run = load_framing_run(body)
        used = {(call.requested_model, call.params.get("effort"), call.prompt_sha256) for call in run.llm_calls}
        wanted = {(name if any_model else model, effort or DEFAULT_EFFORT, prompt.sha256) for name, _, _ in used}
        if used and used == wanted and run.text_sha256 == subject.text_sha256:
            replayed = [call.model_copy(update={"replayed": True}) for call in run.llm_calls]
            return _persist(store, run.model_copy(update={"llm_calls": replayed}), subject, prompt)
    return None


def _open_or_replay(
    subject: _Subject,
    store: Store,
    prompt: PromptSpec,
    open_model: Callable[[], LLMClient],
    model: str | None,
    effort: Effort | None,
) -> LLMClient | FramingRun:
    found = _recorded(subject, store, prompt, model or configured_model(), effort)
    if found is not None:
        return found
    try:
        return open_model()
    except Exception:
        found = _recorded(subject, store, prompt, None, effort, any_model=True) if model is None else None
        if found is None:
            raise
        return found


def analyze_framing(
    document_id: str,
    store: Store,
    llm: LLMClient | None = None,
    model: str | None = None,
    effort: Effort | None = None,
    deterministic_only: bool = False,
    *,
    open_model: Callable[[], LLMClient] | None = None,
) -> FramingRun:
    subject = _load_subject(document_id, store)
    if deterministic_only:
        llm, open_model = None, None
    prompt = load_prompt(PROMPT_ID) if llm is not None or open_model is not None else None
    if llm is None and open_model is not None and prompt is not None:
        opened = _open_or_replay(subject, store, prompt, open_model, model, effort)
        if isinstance(opened, FramingRun):
            return opened
        llm = opened
    try:
        return _run(subject, store, llm, prompt, model, effort)
    except LLMError as exc:
        may_reuse = prompt is not None and model is None and exc.code == "no_credentials"
        found = _recorded(subject, store, prompt, None, effort, any_model=True) if may_reuse and prompt else None
        if found is None:
            raise
        return found


def _run(
    subject: _Subject, store: Store, llm: LLMClient | None, prompt: PromptSpec | None, model: str | None, effort: Effort | None
) -> FramingRun:
    article = subject.article
    devices = detect_devices(article)
    rejected: list[RejectedDevice] = []
    calls: list[LLMCallRecord] = []
    limitations = list(FRAMING_LIMITATIONS)
    if subject.headline is None:
        limitations.append(NO_HEADLINE_LIMITATION)
    if llm is not None and prompt is not None:
        limitations.append(MODEL_LIMITATION)
        chunks = _chunks(article)
        if len(chunks) > MAX_CHUNKS:
            limitations.append(PARTIAL_MODEL_LIMITATION)
        proposals: list[ProposedDevice] = []
        for chunk in chunks[:MAX_CHUNKS]:
            output, record = llm.structured(
                prompt=prompt,
                user_content=_user_content(chunk),
                schema=DeviceProposals,
                model=model,
                effort=effort or DEFAULT_EFFORT,
            )
            proposals.extend(output.devices)
            calls.append(record)
        devices, rejected = _accept_proposals(article, proposals, devices)
    run = FramingRun(
        run_id="pending",
        document_id=subject.document.document_id,
        text_sha256=subject.text_sha256,
        method="deterministic_rule" if llm is None else "model_assisted",
        deterministic=llm is None,
        model=",".join(dict.fromkeys(call.served_model for call in calls)) or None,
        prompt_id=prompt.prompt_id if prompt else None,
        prompt_version=int(prompt.version) if prompt else None,
        headline_gaps=detect_headline_body_gaps(subject.headline, article.text),
        devices=devices,
        rejected=rejected,
        llm_calls=calls,
        limitations=limitations,
        created_at=datetime.now(timezone.utc),
    )
    return _persist(store, run.model_copy(update={"run_id": _compute_run_id(run, prompt)}), subject, prompt)


def _compute_run_id(run: FramingRun, prompt: PromptSpec | None) -> str:
    payload = canonical_json(
        {
            "run": run.model_dump(mode="json", exclude={"run_id", "created_at", "llm_calls"}),
            "prompt_sha256": prompt.sha256 if prompt else None,
            "calls": [[call.cache_key, call.output_sha256] for call in run.llm_calls],
        }
    )
    return "framing-" + sha256(payload.encode("utf-8")).hexdigest()[:16]


def _persist(store: Store, run: FramingRun, subject: _Subject, prompt: PromptSpec | None) -> FramingRun:
    with _persist_lock:
        stored = _store_run(store, run)
        if not _has_event(store, stored):
            _append_event(store, stored, subject, prompt)
    return stored.model_copy(update={"llm_calls": run.llm_calls})


def _store_run(store: Store, run: FramingRun) -> FramingRun:
    existing = store.get_record(RECORD_KIND, run.run_id)
    if existing is None:
        try:
            store.put_record(RECORD_KIND, run.run_id, run.model_dump(mode="json"), subject_id=run.document_id)
            return run
        except StorageError:
            existing = store.get_record(RECORD_KIND, run.run_id)
            if existing is None:
                raise
    return FramingRun.model_validate(existing)


def _has_event(store: Store, run: FramingRun) -> bool:
    return any(
        event.operation == EVENT_OPERATION and event.metadata.get("run_id") == run.run_id
        for event in store.events(subject_id=run.document_id)
    )


def _append_event(store: Store, run: FramingRun, subject: _Subject, prompt: PromptSpec | None) -> None:
    reasons: dict[str, int] = {}
    for item in run.rejected:
        reasons[item.reason] = reasons.get(item.reason, 0) + 1
    restatements = [item.neutral_restatement for item in run.devices if item.neutral_restatement is not None]
    costs = [call.cost_usd for call in run.llm_calls if call.cost_usd is not None]
    counts = {
        "headline_gaps": len(run.headline_gaps),
        "devices": len(run.devices),
        "rejected": len(run.rejected),
        "verified_restatements": sum(item.verified for item in restatements),
        "withheld_restatements": sum(not item.verified for item in restatements),
    }
    references = [(RECORD_KIND, run.run_id)]
    references.extend(("llm_call", call_id) for call_id in dict.fromkeys(call.call_id for call in run.llm_calls))
    store.append_event(
        operation=EVENT_OPERATION,
        reason="Listed wording devices and headline differences as analysis, not fact. No claim status or band was changed.",
        input_payload={
            "text_sha256": run.text_sha256,
            "headline_sha256": sha256(subject.headline.encode("utf-8")).hexdigest() if subject.headline else None,
        },
        output_payload={"run_id": run.run_id, **counts},
        subject_id=run.document_id,
        metadata={
            "run_id": run.run_id,
            "method": run.method,
            "framing_rule_version": run.rule_version,
            "affects_claim_scoring": run.affects_claim_scoring,
            **counts,
            "rejection_reasons": reasons,
            "prompt_id": run.prompt_id,
            "prompt_version": run.prompt_version,
            "llm_call_ids": [call.call_id for call in run.llm_calls],
            "estimated_cost_usd": round(sum(costs), 6) if costs else None,
            "calls_with_unknown_cost": len(run.llm_calls) - len(costs),
            "record_refs": [
                store.record_ref(kind, record_id)
                for kind, record_id in references
                if store.record_sha256(kind, record_id) is not None
            ],
        },
        model_version=run.model or "none",
        prompt_hash=prompt.sha256 if prompt else "none",
    )
