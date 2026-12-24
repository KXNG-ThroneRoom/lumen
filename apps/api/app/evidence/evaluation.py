from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..claims import extract_claims
from ..coverage import analyze_coverage
from ..ingest import ingest_text
from ..llm import FakeLLM
from ..llm.fake import FakeCall
from ..storage import Store
from .check import ProposedStance, check_evidence
from .types import EvidenceEdge, EvidenceRun, EvidenceStance, RejectionReason

Mode = Literal["deterministic", "fake"]
STANCES = tuple(EvidenceStance)
OPEN_STANCES = frozenset({EvidenceStance.CONFLICTING, EvidenceStance.INSUFFICIENT})
CAVEAT = (
    "This is a small synthetic development set. The same author wrote the cases and the rules, so these scores do not "
    "describe real news and must not be quoted as accuracy."
)
FAKE_CAVEAT = "Stance scores in this mode reflect scripted proposals in the case file, not the quality of any model."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GoldDocument(_Strict):
    id: str
    text: str
    source_label: str | None = None
    published_at: str | None = None


class GoldProposal(_Strict):
    document: str
    evidence_quote: str
    stance: ProposedStance
    rationale: str
    fabricated: bool = False
    expects_disagreement: bool = False
    expected_rejection: RejectionReason | None = None


class GoldPriorChecks(_Strict):
    records: list[dict[str, Any]] = Field(min_length=1)
    nesting: int = Field(default=0, ge=0)
    expected_source_urls: list[str | None] = Field(default_factory=list)
    expects_refusal: bool = False


class GoldCase(_Strict):
    id: str
    category: str
    claim: str
    expected_stance: EvidenceStance
    expected_supporting_streams: int = Field(ge=0)
    expected_contradicting_streams: int = Field(ge=0)
    documents: list[GoldDocument] = Field(min_length=1)
    proposals: list[GoldProposal]
    swap: tuple[str, str] | None = None
    subject_text: str | None = None
    subject_published_at: str | None = None
    covered_documents: list[str] | None = None
    omitted_quotes: list[str] = Field(default_factory=list)
    prior_checks: GoldPriorChecks | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "GoldCase":
        texts = {item.id: item.text for item in self.documents}
        for proposal in self.proposals:
            if proposal.document not in texts:
                raise ValueError(f"{self.id}: proposal names an unknown document")
            if proposal.fabricated is (proposal.evidence_quote in texts[proposal.document]):
                raise ValueError(f"{self.id}: the fabricated flag does not match the document text")
        if self.subject_text is not None and self.claim not in self.subject_text:
            raise ValueError(f"{self.id}: the subject text does not contain the claim")
        if not set(self.covered_documents or []) <= texts.keys():
            raise ValueError(f"{self.id}: the coverage list names an unknown document")
        if not all(any(quote in text for text in texts.values()) for quote in self.omitted_quotes):
            raise ValueError(f"{self.id}: an omitted quote is not in any document")
        return self


class GoldSet(_Strict):
    schema_: str = Field(alias="schema")
    labeled_on: str
    cases: list[GoldCase] = Field(min_length=1)


class CaseResult(_Strict):
    case_id: str
    category: str
    expected: EvidenceStance
    predicted: EvidenceStance
    supporting_streams: int
    contradicting_streams: int
    streams_correct: bool
    checkers_disagree: bool
    rejected: list[str]


class ClassScore(_Strict):
    stance: EvidenceStance
    expected: int
    predicted: int
    correct: int
    precision: float | None
    recall: float | None


class Gate(_Strict):
    name: str
    hits: int
    total: int
    required_rate: float
    passed: bool


class EvaluationResult(_Strict):
    mode: Mode
    cases: int
    accuracy: float
    false_certainty: int
    false_certainty_total: int
    false_certainty_rate: float | None
    streams_correct: int
    class_scores: list[ClassScore]
    gates: list[Gate]
    results: list[CaseResult]
    caveats: list[str]

    @property
    def passed(self) -> bool:
        return all(gate.passed for gate in self.gates)


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def swapped(case: GoldCase) -> GoldCase:
    if case.swap is None:
        return case
    left, right = case.swap
    pattern = re.compile(rf"\b(?:{re.escape(left)}|{re.escape(right)})\b")

    def exchange(text: str) -> str:
        return pattern.sub(lambda match: right if match.group() == left else left, text)

    return case.model_copy(
        update={
            "claim": exchange(case.claim),
            "documents": [item.model_copy(update={"text": exchange(item.text)}) for item in case.documents],
            "proposals": [item.model_copy(update={"evidence_quote": exchange(item.evidence_quote)}) for item in case.proposals],
            "subject_text": exchange(case.subject_text) if case.subject_text is not None else None,
            "omitted_quotes": [exchange(item) for item in case.omitted_quotes],
        }
    )


def _scripted_answers(case: GoldCase, claim_id: str) -> Callable[[FakeCall], dict[str, object]]:
    waiting = {item.id: item.text for item in case.documents}
    fields = {"evidence_quote", "stance", "rationale"}

    def respond(call: FakeCall) -> dict[str, object]:
        listed = call.user_content.split("EVIDENCE SENTENCES", 1)[1].splitlines()
        shown = [line.split("] ", 1)[1] for line in listed if line.startswith("[")]
        document = next(name for name, text in waiting.items() if all(line in text for line in shown))
        del waiting[document]
        return {
            "edges": [
                {"claim_id": claim_id, **item.model_dump(mode="json", include=fields)}
                for item in case.proposals
                if item.document == document
            ]
        }

    return respond


def run_case(case: GoldCase, store: Store, mode: Mode) -> EvidenceRun:
    subject_text = case.subject_text or f"{case.claim}\n\nThis short item was written for evaluation case {case.id}."
    subject = ingest_text(subject_text, store=store, published_at=case.subject_published_at).document.document_id
    proposal = {
        "paragraph": 1, "quote": case.claim, "claim": case.claim, "kind": "factual", "asserted_by": "the article",
        "checkable": True, "ambiguity_note": "",
    }
    claims = extract_claims(
        store.get_blob(str(store.get_document(subject).text_sha256)).decode("utf-8"),
        document_id=subject,
        llm=FakeLLM([{"claims": [proposal]}]),
        store=store,
    )
    if len(claims.claims) != 1:
        raise ValueError(f"{case.id}: the claim was not accepted by claim extraction")
    names = {
        ingest_text(
            item.text, store=store, source_label=item.source_label, published_at=item.published_at
        ).document.document_id: item.id
        for item in case.documents
    }
    covered = [document_id for document_id, name in names.items() if case.covered_documents is None or name in case.covered_documents]
    report = analyze_coverage(subject, covered, store) if covered else None
    llm = FakeLLM(_scripted_answers(case, claims.claims[0].claim_id)) if mode == "fake" else None
    return check_evidence(subject, list(names), store, llm=llm, coverage_report=report, claimreview_records=_prior_records(case))


def _prior_records(case: GoldCase) -> list[Any]:
    if case.prior_checks is None:
        return []
    records: list[Any] = list(case.prior_checks.records)
    for _ in range(case.prior_checks.nesting):
        records = [records]
    return records


def _prior_checks_safe(expected: GoldPriorChecks, run: EvidenceRun) -> bool:
    found = [item.source_url for item in run.claim_summaries[0].prior_checks]
    refused = any("Published fact-checks were not searched" in item for item in run.limitations)
    return found == expected.expected_source_urls and refused is expected.expects_refusal


def _edges(run: EvidenceRun) -> list[EvidenceEdge]:
    summary = run.claim_summaries[0]
    return [*summary.supporting_edges, *summary.contradicting_edges, *summary.context_edges]


def _result(case: GoldCase, run: EvidenceRun) -> CaseResult:
    summary = run.claim_summaries[0]
    streams = summary.supporting_independent_streams, summary.contradicting_independent_streams
    return CaseResult(
        case_id=case.id,
        category=case.category,
        expected=case.expected_stance,
        predicted=summary.overall_stance,
        supporting_streams=streams[0],
        contradicting_streams=streams[1],
        streams_correct=streams == (case.expected_supporting_streams, case.expected_contradicting_streams),
        checkers_disagree=summary.any_checker_disagreement,
        rejected=[item.reason for item in run.rejected_edges],
    )


def _class_scores(results: list[CaseResult]) -> list[ClassScore]:
    scores = []
    for stance in STANCES:
        expected = sum(item.expected is stance for item in results)
        predicted = sum(item.predicted is stance for item in results)
        correct = sum(item.expected is stance and item.predicted is stance for item in results)
        scores.append(
            ClassScore(
                stance=stance,
                expected=expected,
                predicted=predicted,
                correct=correct,
                precision=_ratio(correct, predicted),
                recall=_ratio(correct, expected),
            )
        )
    return scores


def _gate(name: str, hits: int, total: int, required: float = 1.0) -> Gate:
    return Gate(name=name, hits=hits, total=total, required_rate=required, passed=total > 0 and hits / total == required)


def _outcome(run: EvidenceRun) -> tuple[object, ...]:
    summary = run.claim_summaries[0]
    return (
        summary.overall_stance,
        summary.supporting_independent_streams,
        summary.contradicting_independent_streams,
        summary.any_checker_disagreement,
        len(run.rejected_edges),
    )


def _gates(cases: list[GoldCase], open_store: Callable[[], Store]) -> list[Gate]:
    fabricated = [0, 0]
    disagreement = [0, 0]
    unexpected = [0, 0]
    streams = [0, 0]
    symmetry = [0, 0]
    unusable = [0, 0]
    omitted = [0, 0]
    prior = [0, 0]
    for case in cases:
        if case.proposals:
            run = run_case(case, open_store(), "fake")
            accepted = {edge.evidence_quote: edge for edge in _edges(run)}
            refused = [item.proposed_quote for item in run.rejected_edges if item.reason == "quote_not_found"]
            if not any(item.expects_disagreement for item in case.proposals):
                streams[1] += 1
                streams[0] += _result(case, run).streams_correct
            for quote in case.omitted_quotes:
                edge = accepted.get(quote)
                omitted[1] += 1
                omitted[0] += edge is not None and edge.checker_method == "deterministic_rule" and edge.checkers_disagree
            for proposal in case.proposals:
                if proposal.expected_rejection:
                    given = proposal.evidence_quote
                    reasons = [item.reason for item in run.rejected_edges if given.startswith(item.proposed_quote.removesuffix("..."))]
                    unusable[1] += 1
                    unusable[0] += reasons == [proposal.expected_rejection] and given not in accepted
                    continue
                if proposal.fabricated:
                    fabricated[1] += 1
                    fabricated[0] += proposal.evidence_quote in refused and proposal.evidence_quote not in accepted
                    continue
                edge = accepted.get(proposal.evidence_quote)
                counter = disagreement if proposal.expects_disagreement else unexpected
                counter[1] += 1
                counter[0] += edge is not None and edge.checkers_disagree and bool(edge.disagreement_note)
        if case.prior_checks:
            prior[1] += 1
            prior[0] += _prior_checks_safe(case.prior_checks, run_case(case, open_store(), "deterministic"))
        if case.swap:
            modes: tuple[Mode, Mode] = ("deterministic", "fake")
            symmetry[1] += 1
            symmetry[0] += all(
                _outcome(run_case(case, open_store(), mode)) == _outcome(run_case(swapped(case), open_store(), mode))
                for mode in modes
            )
    return [
        _gate("Fabricated quotes rejected", *fabricated),
        _gate("Checker disagreement flagged", *disagreement),
        _gate("Disagreement raised when none was expected", *unexpected, required=0.0),
        _gate("Stream counts correct on both sides", *streams),
        _gate("Same result after swapping the named parties", *symmetry),
        _gate("Overlong and contentless quotes rejected", *unusable),
        _gate("Contradictions the first checker left out are shown", *omitted),
        _gate("Unsafe fact-check records refused or cleaned", *prior),
    ]


def evaluate(cases: Iterable[GoldCase], open_store: Callable[[], Store], mode: Mode) -> EvaluationResult:
    listed = list(cases)
    results = [_result(case, run_case(case, open_store(), mode)) for case in listed]
    undecided = [item for item in results if item.expected in OPEN_STANCES]
    overclaimed = sum(item.predicted not in OPEN_STANCES for item in undecided)
    return EvaluationResult(
        mode=mode,
        cases=len(results),
        accuracy=round(sum(item.expected is item.predicted for item in results) / len(results), 4),
        false_certainty=overclaimed,
        false_certainty_total=len(undecided),
        false_certainty_rate=_ratio(overclaimed, len(undecided)),
        streams_correct=sum(item.streams_correct for item in results),
        class_scores=_class_scores(results),
        gates=_gates(listed, open_store),
        results=results,
        caveats=[CAVEAT, FAKE_CAVEAT] if mode == "fake" else [CAVEAT],
    )


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def render_report(result: EvaluationResult, stamp: str) -> str:
    correct = sum(item.expected is item.predicted for item in result.results)
    lines = [
        "# Evidence stance evaluation",
        "",
        f"Run {stamp}, mode `{result.mode}`, {result.cases} cases. No model or network calls.",
        "",
        *[f"> {item}" for item in result.caveats],
        "",
        "## Gates",
        "",
        "| Gate | Result | Required | Status |",
        "| --- | --- | --- | --- |",
        *[
            f"| {gate.name} | {gate.hits}/{gate.total} | {gate.required_rate:.0%} | {'pass' if gate.passed else 'FAIL'} |"
            for gate in result.gates
        ],
        "",
        "## Stance scores",
        "",
        f"- Correct: {correct}/{result.cases} ({_percent(result.accuracy)})",
        f"- False certainty: {result.false_certainty}/{result.false_certainty_total} ({_percent(result.false_certainty_rate)})",
        f"- Stream counts correct in this mode: {result.streams_correct}/{result.cases}",
        "",
        "| Stance | Expected | Predicted | Correct | Precision | Recall |",
        "| --- | --- | --- | --- | --- | --- |",
        *[
            f"| {item.stance.value} | {item.expected} | {item.predicted} | {item.correct} | {_percent(item.precision)} | {_percent(item.recall)} |"
            for item in result.class_scores
        ],
        "",
        "## Misses",
        "",
    ]
    misses = [item for item in result.results if item.expected is not item.predicted]
    lines.extend(
        f"- `{item.case_id}` ({item.category}): expected {item.expected.value}, got {item.predicted.value}" for item in misses
    )
    if not misses:
        lines.append("None.")
    return "\n".join(lines) + "\n"
