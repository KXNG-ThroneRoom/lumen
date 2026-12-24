from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..claims.matching import paragraph_spans, sentence_spans
from ..claims.types import ExtractionRun
from ..evidence.language import Reading, read
from ..evidence.types import ClaimEvidenceSummary, EvidenceEdge, EvidenceRun, EvidenceStance
from ..storage import Store
from .documents import CoverageError
from .types import CoverageCluster, IndependenceReport

MATRIX_RULE_VERSION = "lumen.matrix.v0.3"
MIN_STREAMS_FOR_OMISSION = 2
MIN_SHARED_TERMS = 2
MAX_SENTENCE_CHARS = 2000

CellState = Literal["supported", "contradicted", "mentioned", "not_mentioned"]
Emphasis = Literal["headline", "lede", "body", "absent"]
SignalKind = Literal["omission", "divergence"]

_EMPHASIS_ORDER: tuple[Emphasis, ...] = ("headline", "lede", "body", "absent")
_INTENT_LANGUAGE = re.compile(
    r"\b(?:deliberate(?:ly)?|hid|hides?|hidden|hiding|censor\w*|cover(?:s|ed|ing)?[\s-]+up|lied|lies|liars?|lying|"
    r"conceal\w*|omit(?:s|ted|ting)?|suppress\w*|ignor(?:e[sd]?|ing)|downplay\w*)\b",
    re.I,
)

MIXED_STREAM = "One independent stream contains both supporting and contradicting passages on this claim."
MATRIX_LIMITATIONS: list[str] = [
    "The coverage grid starts from this article's claims. It does not list what other accounts report and this one leaves out.",
    "\"Not mentioned\" means no headline or sentence in the stored text shared enough of the claim's words. A paraphrase or a "
    "translation can be missed, and a stream about a different event counts as not mentioning the claim.",
    "\"Mentioned\" means similar words appear. It is not support, and it is also used when one stream holds passages on "
    "both sides, or one passage that points both ways.",
    "A missing claim says nothing about why it is missing. Accounts differ in length, timing and focus.",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CoverageStream(_Strict):
    cluster_id: str
    root_document_id: str
    root_origin_label: str
    member_count: int = Field(ge=1)
    contains_subject: bool


class CoverageCell(_Strict):
    cluster_id: str
    state: CellState
    emphasis: Emphasis
    supporting_passages: int = Field(ge=0)
    contradicting_passages: int = Field(ge=0)
    conflicting_passages: int = Field(default=0, ge=0)
    checkers_disagree: bool
    mentioned_in_document_ids: list[str]


class CoverageSignal(_Strict):
    claim_id: str
    kind: SignalKind
    text: str

    @field_validator("text")
    @classmethod
    def _neutral(cls, value: str) -> str:
        return require_neutral(value)


class CoverageRow(_Strict):
    claim_id: str
    claim_text: str
    cells: list[CoverageCell]
    signals: list[CoverageSignal]


class CoverageMatrix(_Strict):
    subject_document_id: str
    claims_run_id: str
    coverage_report_id: str
    evidence_run_id: str | None
    rule_version: str = MATRIX_RULE_VERSION
    other_independent_streams: int = Field(ge=0)
    streams: list[CoverageStream]
    rows: list[CoverageRow]
    limitations: list[str] = Field(min_length=1)


@dataclass(frozen=True)
class _Window:
    keys: frozenset[str]
    emphasis: Emphasis


@dataclass(frozen=True)
class _Account:
    document_id: str
    windows: list[_Window]
    lede_end: int


def require_neutral(text: str) -> str:
    if _INTENT_LANGUAGE.search(text):
        raise ValueError("coverage signals must not suggest intent")
    return text


def _topic_keys(reading: Reading) -> frozenset[str]:
    return reading.keys | {f"axis:{item.axis}" for item in reading.axes}


def _mentions(claim: Reading, passage: frozenset[str]) -> bool:
    wanted = _topic_keys(claim)
    labels = {key for key in wanted if key.startswith("label:")}
    if not wanted or not labels <= passage or (claim.name_keys and not claim.name_keys & passage):
        return False
    return len(wanted & passage) >= max(min(MIN_SHARED_TERMS, len(wanted)), (len(wanted) + 1) // 2)


def _load_account(document_id: str, store: Store) -> _Account:
    document = store.get_document(document_id)
    if document is None or document.text_sha256 is None:
        raise CoverageError("document_not_found", f"No stored document with text has the ID {document_id}.")
    text = store.get_blob(document.text_sha256).decode("utf-8")
    lede_end = next((end for start, end in paragraph_spans(text) if text[start:end].strip()), len(text))
    windows = [_Window(_topic_keys(read(document.title)), "headline")] if document.title else []
    previous: tuple[int, frozenset[str]] | None = None
    for start, end in sentence_spans(text):
        if end - start > MAX_SENTENCE_CHARS:
            previous = None
            continue
        keys = _topic_keys(read(text[start:end]))
        follows = previous is not None and "\n\n" not in text[previous[0] : start]
        joined = keys | previous[1] if previous is not None and follows else keys
        windows.append(_Window(joined, "lede" if start < lede_end else "body"))
        previous = (end, keys)
    return _Account(document_id, windows, lede_end)


def _strongest(found: Iterable[Emphasis]) -> Emphasis:
    return min(found, key=_EMPHASIS_ORDER.index, default="absent")


def _state(supporting: int, contradicting: int, mentioned: bool) -> CellState:
    if supporting and not contradicting:
        return "supported"
    if contradicting and not supporting:
        return "contradicted"
    return "mentioned" if mentioned or supporting else "not_mentioned"


def _cell(
    claim: Reading,
    cluster: CoverageCluster,
    accounts: Mapping[str, _Account],
    summary: ClaimEvidenceSummary | None,
    subject_document_id: str,
    subject_emphasis: Emphasis,
) -> CoverageCell:
    members = set(cluster.member_document_ids)
    own = subject_document_id in members

    def within(edges: list[EvidenceEdge]) -> list[EvidenceEdge]:
        return [edge for edge in edges if edge.evidence_document_id in members]

    supporting = within(summary.supporting_edges) if summary else []
    contradicting = within([edge for edge in summary.contradicting_edges if edge.difference is None]) if summary else []
    context = within(summary.context_edges) if summary else []
    conflicting = [edge for edge in context if edge.stance is EvidenceStance.CONFLICTING]
    weighed = [*summary.contradicting_edges, *summary.context_edges] if summary else []
    unsure = within([edge for edge in weighed if edge.difference in ("unconfirmed", "part")])
    found: dict[str, list[Emphasis]] = {}
    for document_id in cluster.member_document_ids:
        matched = [item.emphasis for item in accounts[document_id].windows if _mentions(claim, item.keys)]
        if matched:
            found[document_id] = matched
    for edge in (*supporting, *contradicting, *conflicting, *unsure):
        lede = edge.evidence_quote_start < accounts[edge.evidence_document_id].lede_end
        found.setdefault(edge.evidence_document_id, []).append("lede" if lede else "body")
    if own:
        found.setdefault(subject_document_id, []).append(subject_emphasis)
    return CoverageCell(
        cluster_id=cluster.cluster_id,
        state="mentioned" if own else _state(len(supporting), len(contradicting), bool(found)),
        emphasis=_strongest(rank for ranks in found.values() for rank in ranks),
        supporting_passages=len(supporting),
        contradicting_passages=len(contradicting),
        conflicting_passages=len(conflicting),
        checkers_disagree=any(edge.checkers_disagree for edge in (*supporting, *contradicting, *context)),
        mentioned_in_document_ids=sorted(found),
    )


def _signals(claim_id: str, others: list[CoverageCell]) -> list[CoverageSignal]:
    signals = []
    total = len(others)
    absent = sum(cell.state == "not_mentioned" for cell in others)
    if total >= MIN_STREAMS_FOR_OMISSION and absent >= (total + 1) // 2:
        text = f"Mentioned in this account; not present in {absent} of {total} other independent streams."
        signals.append(CoverageSignal(claim_id=claim_id, kind="omission", text=text))
    supporting = {cell.cluster_id for cell in others if cell.supporting_passages}
    contradicting = {cell.cluster_id for cell in others if cell.contradicting_passages}
    if supporting and contradicting:
        text = MIXED_STREAM
        if len(supporting | contradicting) > 1:
            text = (
                f"Independent streams diverge on this claim ({len(supporting)} supporting, {len(contradicting)} contradicting)."
            )
        signals.append(CoverageSignal(claim_id=claim_id, kind="divergence", text=text))
    return signals


def _check_inputs(extraction_run: ExtractionRun, report: IndependenceReport, evidence_run: EvidenceRun | None) -> None:
    if report.subject_document_id != extraction_run.document_id:
        raise ValueError("the independence report is about a different document")
    if evidence_run is None:
        return
    if evidence_run.claims_run_id != extraction_run.run_id:
        raise ValueError("the evidence run was made for a different claim list")
    if evidence_run.evidence_document_ids and evidence_run.coverage_report_id != report.report_id:
        raise ValueError("the evidence run used a different independence report")


def build_coverage_matrix(
    extraction_run: ExtractionRun, report: IndependenceReport, evidence_run: EvidenceRun | None, store: Store
) -> CoverageMatrix:
    _check_inputs(extraction_run, report, evidence_run)
    subject = extraction_run.document_id
    accounts = {
        document_id: _load_account(document_id, store)
        for cluster in report.clusters
        for document_id in cluster.member_document_ids
    }
    summaries = {item.claim_id: item for item in evidence_run.claim_summaries} if evidence_run else {}
    own_streams = {item.cluster_id for item in report.clusters if subject in item.member_document_ids}
    rows = []
    for claim in extraction_run.claims:
        position: Emphasis = "lede" if claim.quote_start < accounts[subject].lede_end else "body"
        reading = read(claim.text)
        cells = [
            _cell(reading, cluster, accounts, summaries.get(claim.claim_id), subject, position)
            for cluster in report.clusters
        ]
        others = [cell for cell in cells if cell.cluster_id not in own_streams]
        rows.append(
            CoverageRow(claim_id=claim.claim_id, claim_text=claim.text, cells=cells, signals=_signals(claim.claim_id, others))
        )
    return CoverageMatrix(
        subject_document_id=subject,
        claims_run_id=extraction_run.run_id,
        coverage_report_id=report.report_id,
        evidence_run_id=evidence_run.run_id if evidence_run else None,
        other_independent_streams=len(report.clusters) - len(own_streams),
        streams=[
            CoverageStream(
                cluster_id=item.cluster_id,
                root_document_id=item.root_document_id,
                root_origin_label=item.root_origin_label,
                member_count=len(item.member_document_ids),
                contains_subject=subject in item.member_document_ids,
            )
            for item in report.clusters
        ],
        rows=rows,
        limitations=MATRIX_LIMITATIONS,
    )
