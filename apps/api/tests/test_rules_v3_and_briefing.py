from __future__ import annotations

import ast
import io
import itertools
import json
import re
import tokenize
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.briefing_v1 import MATRIX_UNAVAILABLE, NEWER_COVERAGE, UNMATCHED_STREAMS, BriefingError, build_document_briefing, unresolved_questions
from app.claims import extract_claims
from app.claims.types import ClaimKind, ExtractedClaim, ExtractionRun, ExtractionStats, VerifiabilityKind
from app.coverage import analyze_coverage
from app.coverage.matrix import MIXED_STREAM, CoverageSignal, build_coverage_matrix, require_neutral
from app.evidence import ClaimEvidenceSummary, EvidenceEdge, EvidenceRun, EvidenceStance, SourceProximity, check_evidence
from app.evidence.claimreview import INDEX_ENV_VAR
from app.evidence.types import OtherCount
from app.fetch import clear_robots_cache
from app.ingest import ingest_text
from app.llm import FakeLLM, LLMError
from app.pipeline import AnalysisError, analyze_document
from app.scoring_v3 import ATTACH_COVERAGE, RULE_VERSION_V3, ConfidenceBand, ScoredClaim, score_real_claims, status_for
from app.storage import Store

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)
DIMENSIONS = {
    "primary_evidence", "independent_streams", "anonymity", "attribution", "contradiction", "missing_denominator",
    "checker_agreement", "verifiability",
}
CLOSED = "The harbor authority closed the Salt Point ferry terminal on Friday."
BRACES = "Inspectors in Marlow counted nineteen rusted bolts beneath the northern gangway."
SUBJECT = f"{CLOSED} Travelers were told to expect delays.\n\n{BRACES} The gangway opened decades ago."
WIRE = (
    "BRINDLE HARBOR (AP) — The harbor authority closed the Salt Point ferry terminal on Friday after inspectors found "
    "cracks in two support beams. Crews from Tidewell Lines will fit temporary braces before any vessel docks again. "
    "About ninety travelers were moved to buses bound for Marlow."
)
WIRE_SENTENCE = (
    "The harbor authority closed the Salt Point ferry terminal on Friday after inspectors found cracks in two support beams."
)
DOCK_LOG = (
    "Our reporter read the dock log at the pier office. The harbor authority did not close the Salt Point ferry "
    "terminal on Friday, the log shows. Sailings ran at half past every hour."
)
COURT_ORDER = (
    "UNITED STATES DISTRICT COURT\nCase No. 24-118\nTidewell Lines, Plaintiff.\n\n"
    "The harbor authority closed the Salt Point ferry terminal on Friday. The motion is denied."
)


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.delenv(INDEX_ENV_VAR, raising=False)
    with Store(tmp_path / "data") as opened:
        yield opened


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def claim_of(**changes) -> ExtractedClaim:
    base = {
        "claim_id": "doc-a-c001", "text": CLOSED, "quote": CLOSED, "quote_start": 0, "quote_end": len(CLOSED),
        "paragraph_index": 1, "kind": ClaimKind.FACTUAL, "asserted_by": "the article", "checkable": True,
    }
    return ExtractedClaim(**{**base, **changes})


def extraction_of(*claims: ExtractedClaim) -> ExtractionRun:
    return ExtractionRun(
        run_id="run-1", document_id="doc-a", text_sha256="0" * 64, model="fake-model", prompt_id="claim_extraction",
        prompt_version="1", claims=list(claims), rejected=[],
        stats=ExtractionStats(paragraphs=1, words=1, proposed=1, accepted=1, rejected=0),
        llm_calls=[], limitations=["Synthetic."], created_at=NOW,
    )


def edges(stance: EvidenceStance, count: int, disagree: bool = False, dual: bool = False) -> list[EvidenceEdge]:
    return [
        EvidenceEdge(
            edge_id=f"edge-{stance.value}-{number}", claim_id="doc-a-c001", evidence_document_id=f"doc-{stance.value}-{number}",
            evidence_quote=CLOSED, evidence_quote_start=0, evidence_quote_end=len(CLOSED), stance=stance,
            source_proximity=SourceProximity.DIRECT_REPORTING, primary_hop_distance=1, cluster_id=f"{stance.value}-{number}",
            checker_method="dual_checked" if dual else "deterministic_rule",
            second_checker_stance=stance if dual else None, checkers_disagree=disagree, rationale="Synthetic.",
        )
        for number in range(count)
    ]


def evidence_of(
    supporting: int = 0, contradicting: int = 0, primary: bool = False, disagree: bool = False, dual: bool = False
) -> EvidenceRun:
    summary = ClaimEvidenceSummary(
        claim_id="doc-a-c001",
        supporting_edges=edges(EvidenceStance.SUPPORTED, supporting, disagree, dual),
        contradicting_edges=edges(EvidenceStance.CONTRADICTED, contradicting, disagree, dual),
        context_edges=[],
        supporting_independent_streams=supporting,
        contradicting_independent_streams=contradicting,
        has_primary_support=primary,
        has_primary_contradiction=False,
        any_checker_disagreement=disagree,
        prior_checks=[],
    )
    return EvidenceRun(
        run_id="evid-1", subject_document_id="doc-a", claims_run_id="run-1", coverage_report_id=None,
        evidence_document_ids=["doc-other"], method="deterministic_rule", deterministic=True, model=None, prompt_id=None,
        prompt_version=None, claim_summaries=[summary], rejected_edges=[], llm_calls=[], limitations=["Synthetic."],
        created_at=NOW,
    )


def score(claim: ExtractedClaim | None = None, **evidence) -> ScoredClaim:
    return score_real_claims(extraction_of(claim or claim_of()), evidence_of(**evidence), None)[0]


def chip(scored: ScoredClaim, rule_id: str):
    return next((item for item in scored.evidence_state_vector if item.rule_id == rule_id), None)


ANONYMOUS = {"anonymous_attribution": True}
BARE_FIGURE = {"missing_denominator": True, "verifiability": VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT}


@pytest.mark.parametrize(
    ("rule_id", "claim", "evidence", "state", "effect", "point", "width", "status", "capped"),
    [
        ("R3_INSUFFICIENT_EVIDENCE", {}, {}, "absent", "cap 0.25", 0.20, 0.24, "unknown", True),
        ("R3_INDEPENDENT_STREAMS", {}, {"supporting": 1}, "present", "+0.18", 0.38, 0.24, "unresolved", False),
        ("R3_INDEPENDENT_STREAMS", {}, {"supporting": 2}, "present", "+0.30", 0.50, 0.24, "plausible", False),
        ("R3_INDEPENDENT_STREAMS", {}, {"supporting": 3}, "present", "+0.36", 0.56, 0.24, "plausible", False),
        ("R3_INDEPENDENT_STREAMS", {}, {"supporting": 9}, "present", "+0.36", 0.56, 0.24, "plausible", False),
        ("R3_PRIMARY_SUPPORT", {}, {"supporting": 1, "primary": True}, "present", "+0.25", 0.63, 0.24, "plausible", False),
        ("R3_PRIMARY_SUPPORT", {}, {"supporting": 2, "primary": True}, "present", "+0.25", 0.75, 0.24, "probable", False),
        ("R3_PRIMARY_SUPPORT", {}, {"supporting": 3, "primary": True}, "present", "+0.25", 0.81, 0.24, "strongly_corroborated", False),
        ("R3_CONTRADICTION", {}, {"contradicting": 1}, "flagged", "+0.08", 0.10, 0.30, "contradicted", True),
        ("R3_CONTRADICTION", {}, {"supporting": 1, "contradicting": 1}, "flagged", "-0.12", 0.26, 0.40, "contested", True),
        ("R3_CONTRADICTION", {}, {"supporting": 3, "primary": True, "contradicting": 1}, "flagged", "cap 0.50", 0.38, 0.40, "contested", True),
        ("R3_CONTRADICTION", {}, {"supporting": 3, "primary": True, "contradicting": 2}, "flagged", "+0.16", 0.26, 0.54, "contested", True),
        ("R3_ANONYMOUS_CAP", ANONYMOUS, {"supporting": 3}, "flagged", "cap 0.45", 0.45, 0.36, "plausible", True),
        ("R3_ANONYMOUS_CAP", ANONYMOUS, {"supporting": 2, "primary": True}, "flagged", "no cap", 0.75, 0.36, "probable", False),
        ("R3_MISSING_DENOMINATOR_CAP", BARE_FIGURE, {"supporting": 3, "primary": True}, "flagged", "cap 0.40", 0.40, 0.36, "unresolved", True),
        ("R3_CHECKER_DISAGREEMENT", {}, {"supporting": 3, "primary": True, "disagree": True}, "disagreed", "cap 0.60", 0.60, 0.48, "plausible", True),
        (
            "R3_MISSING_CONTEXT", {"verifiability": VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT}, {"supporting": 2},
            "flagged", "+0.06", 0.50, 0.36, "plausible", False,
        ),
    ],
)
def test_each_rule(rule_id, claim, evidence, state, effect, point, width, status, capped):
    scored = score(claim_of(**claim), **evidence)

    fired = chip(scored, rule_id)
    assert fired is not None
    assert fired.state == state
    assert effect in fired.effect
    assert scored.confidence_band.point == point
    assert scored.confidence_band.width == pytest.approx(width)
    assert scored.status == status
    assert any(item.startswith(rule_id) for item in scored.applied_caps) is capped
    assert {item.dimension for item in scored.evidence_state_vector} == DIMENSIONS
    assert len(scored.evidence_state_vector) == len(DIMENSIONS)
    assert scored.confidence_reasons and scored.what_would_change_this


def every_combination():
    for supporting, contradicting in itertools.product(range(0, 5), [*range(0, 11), 30]):
        for anonymous, bare, vague, primary in itertools.product((False, True), repeat=4):
            if primary and not supporting:
                continue
            missing = bare or vague
            kind = VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT if missing else VerifiabilityKind.CHECKABLE
            claim = claim_of(anonymous_attribution=anonymous, missing_denominator=bare, verifiability=kind)
            yield claim, {"supporting": supporting, "contradicting": contradicting, "primary": primary}


def test_checker_disagreement_always_widens_the_band():
    for claim, evidence in every_combination():
        agreed, disagreed = score(claim, **evidence), score(claim, **evidence, disagree=True)
        assert disagreed.confidence_band.width > agreed.confidence_band.width, evidence
        assert disagreed.confidence_band.point <= min(agreed.confidence_band.point, 0.60)
        assert disagreed.status != "strongly_corroborated"
        found = chip(disagreed, "R3_CHECKER_DISAGREEMENT")
        assert found.state == "disagreed"
        assert found.label == "Checkers disagreed on evidence stance; confidence band widened rather than picking a side"


def test_caps_and_bounds_hold_for_every_combination():
    for claim, evidence in every_combination():
        scored = score(claim, **evidence)
        band = scored.confidence_band
        assert 0 <= band.low <= band.point <= band.high <= 1
        assert band.width == pytest.approx(band.high - band.low)
        if claim.anonymous_attribution and not evidence["primary"]:
            assert band.point <= 0.45
        if claim.missing_denominator:
            assert band.point <= 0.40
        if evidence["contradicting"]:
            assert 0.10 <= band.point <= 0.50
            assert scored.status == ("contested" if evidence["supporting"] else "contradicted")
        if not evidence["supporting"] and not evidence["contradicting"]:
            assert band.point <= 0.25 and scored.status == "unknown"


def test_missing_context_and_unnamed_sources_widen_the_band():
    plain = score(supporting=2).confidence_band.width
    for changes in (ANONYMOUS, BARE_FIGURE, {"verifiability": VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT}):
        assert score(claim_of(**changes), supporting=2).confidence_band.width > plain


@pytest.mark.parametrize(
    ("point", "supporting", "contradicting", "disagree", "expected"),
    [
        (0.80, 2, 0, False, "strongly_corroborated"), (0.80, 1, 0, False, "probable"), (0.80, 2, 0, True, "probable"),
        (0.79, 3, 0, False, "probable"), (0.65, 1, 0, False, "probable"), (0.64, 1, 0, False, "plausible"),
        (0.45, 1, 0, False, "plausible"), (0.44, 1, 0, False, "unresolved"), (0.26, 1, 0, False, "unresolved"),
        (0.25, 0, 0, False, "unknown"), (0.90, 2, 1, False, "contested"), (0.90, 0, 1, False, "contradicted"),
    ],
)
def test_status_thresholds(point, supporting, contradicting, disagree, expected):
    assert status_for(point, supporting, contradicting, disagree) == expected


@pytest.mark.parametrize(
    "kind",
    [
        VerifiabilityKind.NOT_CHECKABLE_OPINION, VerifiabilityKind.NOT_CHECKABLE_FUTURE,
        VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE,
    ],
)
@pytest.mark.parametrize("supporting", [None, 3])
def test_uncheckable_claims_get_no_confidence(kind, supporting):
    run = None if supporting is None else evidence_of(supporting=supporting, primary=True)
    scored = score_real_claims(extraction_of(claim_of(verifiability=kind)), run, None)[0]

    assert scored.status == "not_checkable"
    assert scored.confidence_band == ConfidenceBand(low=0, high=0, point=0, width=0)
    assert "no confidence given" in chip(scored, "R3_NOT_CHECKABLE").effect
    assert unresolved_questions([scored]) == []


def test_claims_without_evidence_stay_unchecked():
    empty = evidence_of().model_copy(update={"evidence_document_ids": []})
    for run in (None, empty):
        scored = score_real_claims(extraction_of(claim_of(**ANONYMOUS)), run, None)[0]
        assert scored.status == "unchecked"
        assert scored.confidence_band == ConfidenceBand(low=0, high=0.5, point=0.2, width=0.5)
        assert scored.what_would_change_this == [ATTACH_COVERAGE]
        assert scored.applied_caps == []
        assert {item.dimension for item in scored.evidence_state_vector} == DIMENSIONS


def test_scoring_refuses_records_from_another_claim_list():
    for changes in ({"claims_run_id": "run-2"}, {"subject_document_id": "doc-b"}):
        with pytest.raises(ValueError, match="different claim list"):
            score_real_claims(extraction_of(claim_of()), evidence_of().model_copy(update=changes), None)


def test_bands_must_be_ordered_and_models_reject_extra_fields():
    for values in ((0.5, 0.4, 0.45, 0.1), (0.1, 0.4, 0.5, 0.3), (0.1, 0.4, 0.2, 0.5)):
        with pytest.raises(ValidationError):
            ConfidenceBand(**dict(zip(("low", "high", "point", "width"), values, strict=True)))
    with pytest.raises(ValidationError):
        ScoredClaim(**score().model_dump(), verdict="true")


def test_agreeing_checkers_are_shown_without_a_score_change():
    single, double = score(supporting=2), score(supporting=2, dual=True)
    assert chip(single, "R3_CHECKER_DISAGREEMENT").state == "not_applicable"
    assert chip(double, "R3_CHECKER_DISAGREEMENT").state == "present"
    assert single.confidence_band == double.confidence_band


def add(store: Store, text: str, **details) -> str:
    return ingest_text(text, store=store, **details).document.document_id


def text_of(store: Store, document_id: str) -> str:
    return store.get_blob(str(store.get_document(document_id).text_sha256)).decode("utf-8")


def proposals(*claims: str, kind: str = "factual", asserted_by: str = "the article") -> dict:
    return {
        "claims": [
            {"paragraph": 1, "quote": claim, "claim": claim, "kind": kind, "asserted_by": asserted_by, "checkable": True,
             "ambiguity_note": ""}
            for claim in claims
        ]
    }


def extract(store: Store, document_id: str, *claims: str, **details) -> ExtractionRun:
    run = extract_claims(
        text_of(store, document_id), document_id=document_id, llm=FakeLLM([proposals(*claims, **details)]), store=store
    )
    assert len(run.claims) == len(claims), run.rejected
    return run


def wire_copies(store: Store, count: int) -> list[str]:
    names = ("Alder Post", "Birch Times", "Cedar News", "Dune Herald", "Elm Courier")
    return [
        add(store, f"{WIRE}\n\n{name} serves readers near the coast.", source_label=name, published_at=f"2026-03-14T0{hour}:00:00Z")
        for hour, name in enumerate(names[:count], start=1)
    ]


def scripted(*claims: str, store: Store | None = None) -> FakeLLM:
    def respond(call):
        if call.prompt.prompt_id == "claim_extraction":
            return proposals(*claims)
        if call.prompt.prompt_id == "unmentioned_details":
            return {"groups": []}
        claim_id = re.search(r"claim_id: (\S+)", call.user_content).group(1)
        quotes = [(WIRE_SENTENCE, "supported")] if WIRE_SENTENCE in call.user_content else []
        return {
            "edges": [
                {"claim_id": claim_id, "evidence_quote": quote, "stance": stance, "rationale": "Same wording."}
                for quote, stance in quotes
            ]
        }

    return FakeLLM(respond, store=store)


def test_five_wire_copies_score_the_same_as_one(tmp_path, monkeypatch):
    monkeypatch.delenv(INDEX_ENV_VAR, raising=False)
    found = []
    for count in (1, 5):
        with Store(tmp_path / str(count)) as opened:
            subject = add(opened, SUBJECT)
            extract(opened, subject, CLOSED)
            briefing = analyze_document(subject, opened, related_document_ids=wire_copies(opened, count))
            assert briefing.independence_summary.total_articles == count + 1
            assert briefing.independence_summary.independent_evidence_streams == 2
            found.append(briefing.scored_claims[0])

    one, five = found
    assert one.supporting_independent_streams == five.supporting_independent_streams == 1
    assert len(five.supporting_quotes) == 5
    assert one.confidence_band == five.confidence_band
    assert one.status == five.status
    assert one.evidence_state_vector == five.evidence_state_vector


PARTY = {
    "subject": (
        "Party A cut taxes 10% in Norvale last year. Party A doubled fuel subsidies. "
        "Officials said Party A closed the Marlow clinic.\n\nPeople in Norvale discussed the budget."
    ),
    "claims": (
        "Party A cut taxes 10% in Norvale last year.", "Party A doubled fuel subsidies.",
        "Officials said Party A closed the Marlow clinic.",
    ),
    "others": (
        "Treasury tables reviewed by our desk are clear. Party A cut taxes 10% in Norvale last year, they show.",
        "Our correspondent spoke with accountants. Party A raised taxes 10% in Norvale last year, they found.",
        "Nurses gathered at dawn near the river. Party A did not close the Marlow clinic, a duty roster shows.",
    ),
}


def exchanged(text: str) -> str:
    return re.sub(r"\bParty ([AB])\b", lambda match: f"Party {'B' if match.group(1) == 'A' else 'A'}", text)


def test_swapping_parties_changes_nothing_but_the_names(tmp_path, monkeypatch):
    monkeypatch.delenv(INDEX_ENV_VAR, raising=False)
    views = []
    for name, change in (("original", str), ("swapped", exchanged)):
        with Store(tmp_path / name) as opened:
            subject = add(opened, change(PARTY["subject"]))
            extract(opened, subject, *map(change, PARTY["claims"]))
            briefing = analyze_document(
                subject, opened, related_document_ids=[add(opened, change(text)) for text in PARTY["others"]]
            )
            views.append(
                json.dumps(
                    {
                        "claims": [
                            item.model_dump(
                                mode="json",
                                include={
                                    "status", "confidence_band", "evidence_state_vector", "confidence_reasons",
                                    "applied_caps", "what_would_change_this", "supporting_independent_streams",
                                    "contradicting_independent_streams",
                                },
                            )
                            for item in briefing.scored_claims
                        ],
                        "questions": briefing.unresolved_questions,
                        "signals": [[signal.text for signal in row.signals] for row in briefing.coverage_matrix.rows],
                    },
                    sort_keys=True,
                ).encode("utf-8")
            )

    assert views[0] == views[1]
    statuses = [item["status"] for item in json.loads(views[0])["claims"]]
    assert statuses == ["contested", "unknown", "contradicted"]


def test_matrix_shows_states_emphasis_and_neutral_signals(store):
    subject = add(store, SUBJECT)
    run = extract(store, subject, CLOSED, BRACES)
    wire = wire_copies(store, 2)
    log = add(store, DOCK_LOG, title="Harbor authority did not close Salt Point terminal")
    other = add(store, "Marlow bakers held their yearly fair.\n\nThe Salt Point ferry terminal was closed by the harbor authority?")
    report = analyze_coverage(subject, [*wire, log, other], store)
    evidence = check_evidence(subject, [*wire, log, other], store)

    matrix = build_coverage_matrix(run, report, evidence, store)

    assert matrix.other_independent_streams == 3
    assert sorted(item.member_count for item in matrix.streams) == [1, 1, 1, 2]
    where = {member: item.cluster_id for item in report.clusters for member in item.member_document_ids}
    closed, braces = ({cell.cluster_id: cell for cell in row.cells} for row in matrix.rows)
    shown = {name: (closed[where[key]].state, closed[where[key]].emphasis) for name, key in
             (("subject", subject), ("wire", wire[0]), ("log", log), ("other", other))}
    assert shown == {
        "subject": ("mentioned", "lede"), "wire": ("supported", "lede"), "log": ("contradicted", "headline"),
        "other": ("mentioned", "body"),
    }
    assert [item.text for item in matrix.rows[0].signals] == [
        "Independent streams diverge on this claim (1 supporting, 1 contradicting)."
    ]
    assert (braces[where[subject]].state, braces[where[subject]].emphasis) == ("mentioned", "body")
    assert all(braces[where[key]].state == "not_mentioned" for key in (wire[0], log, other))
    assert all(braces[where[key]].emphasis == "absent" for key in (wire[0], log, other))
    assert [item.text for item in matrix.rows[1].signals] == [
        "Mentioned in this account; not present in 3 of 3 other independent streams."
    ]


def test_omission_needs_two_other_streams_and_half_of_them(store):
    subject = add(store, SUBJECT)
    run = extract(store, subject, CLOSED)
    silent = [
        add(store, "Marlow bakers held their yearly fair and sold every loaf before noon."),
        add(store, "Rowers in Tidewell trained through heavy rain for a race."),
    ]
    log = add(store, DOCK_LOG)
    expected = {
        (silent[0],): [],
        (silent[0], log): ["Mentioned in this account; not present in 1 of 2 other independent streams."],
        (*silent, log): ["Mentioned in this account; not present in 2 of 3 other independent streams."],
        (silent[0], log, *wire_copies(store, 1)): [],
    }
    for related, texts in expected.items():
        matrix = build_coverage_matrix(run, analyze_coverage(subject, related, store), None, store)
        assert [item.text for item in matrix.rows[0].signals if item.kind == "omission"] == texts


@pytest.mark.parametrize(
    "word",
    [
        "deliberately", "hid", "censored", "covered up", "lied", "Covered-Up", "LIED", "conceal", "concealed", "concealing",
        "omit", "omitted", "omitting", "suppress", "suppressed", "suppressing", "ignore", "ignored", "ignoring", "downplay",
        "downplayed", "downplaying",
    ],
)
def test_signals_cannot_suggest_intent(word):
    with pytest.raises(ValidationError):
        CoverageSignal(claim_id="c", kind="omission", text=f"This outlet {word} the claim.")
    assert require_neutral("Not present in 2 of 3 other independent streams.")


def test_analyze_and_briefing_routes_end_to_end(store, client):
    subject = add(store, SUBJECT, title="Terminal closed", unverified_source_url="https://news.example.org/story")
    related = [*wire_copies(store, 3), add(store, DOCK_LOG)]
    llm = scripted(CLOSED, BRACES, store=store)
    main.app.dependency_overrides[main.get_llm] = lambda: llm

    first = client.post(f"/documents/{subject}/analyze", json={"related_document_ids": related})

    assert first.status_code == 200, first.text
    body = first.json()
    made = len(llm.calls)
    assert made > 1
    assert body["schema_version"] == "lumen.briefing.v1"
    assert body["rule_version"] == RULE_VERSION_V3 == "lumen.rules.v0.5"
    assert body["model_assisted"] is True and "fake-model" in " ".join(body["model_disclosures"])
    assert body["ledger_verified"] is True
    assert body["limitations"] and not any("No claim has been checked" in item for item in body["limitations"])
    receipt = body["provenance_receipt"]
    assert receipt["document_id"] == subject and receipt["url_was_fetched"] is False
    assert "unverified" in receipt["notice"]
    contested = body["scored_claims"][0]
    assert contested["status"] == "contested"
    assert (contested["supporting_independent_streams"], contested["contradicting_independent_streams"]) == (1, 1)
    assert contested["supporting_quotes"][0]["same_stream_as_article"] is False
    assert chip(ScoredClaim.model_validate(contested), "R3_CHECKER_DISAGREEMENT").state == "disagreed"
    assert any(item.startswith("Claim 1: independent sources point both ways") for item in body["unresolved_questions"])
    assert any(item.startswith("Claim 1: the checkers read") for item in body["unresolved_questions"])
    assert any(item.startswith("Claim 2: nothing compared") for item in body["unresolved_questions"])
    assert body["coverage_matrix"]["rows"][0]["signals"][0]["kind"] == "divergence"
    for prefix in ("extraction_run/", "coverage_report/", "evidence_run/", "ledger_event/"):
        assert any(item.startswith(prefix) for item in body["audit_refs"])

    events = len(store.events())
    again = client.post(f"/documents/{subject}/analyze", json={"related_document_ids": related})
    read_back = client.get(f"/documents/{subject}/briefing")

    assert again.json() == body and read_back.json() == body
    assert len(llm.calls) == made
    assert len(store.events()) == events
    assert len(store.list_records("briefing_v1", subject_id=subject)) == 1
    generated = [item for item in store.events(subject_id=subject) if item.operation == "briefing_generated"]
    assert [item["kind"] for item in generated[0].metadata["record_refs"]] == [
        "briefing_v1", "extraction_run", "coverage_report", "evidence_run", "unmentioned_details",
    ]
    assert store.verify_ledger().valid
    for document_id in (subject, *related):
        assert text_of(store, document_id) not in first.text
    for unquoted in ("told to expect delays", "gangway opened decades", "fit temporary braces", "Sailings ran at half past"):
        assert unquoted not in first.text
    assert not re.search(r'"(?:verdict|truth|is_true|article_status|overall_score)"', first.text)


def test_replay_reuses_the_recorded_run_even_if_the_client_records_nothing(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    llm = scripted(CLOSED)
    first = analyze_document(subject, store, llm, related_document_ids=[log])
    made = len(llm.calls)

    assert analyze_document(subject, store, llm, related_document_ids=[log]) == first
    assert len(llm.calls) == made == 2

    analyze_document(subject, store, llm, related_document_ids=[log], model="another-model")
    assert len(llm.calls) == made + 1


def test_repeating_an_older_analysis_returns_that_analysis(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    against = analyze_document(subject, store, related_document_ids=[log])
    support = analyze_document(subject, store, related_document_ids=wire_copies(store, 2))

    assert (against.scored_claims[0].status, support.scored_claims[0].status) == ("contradicted", "unresolved")
    assert against.scored_claims[0].contradicting_independent_streams == 1
    assert support.scored_claims[0].supporting_independent_streams == 1
    assert analyze_document(subject, store, related_document_ids=[log]) == against
    assert build_document_briefing(subject, store) == support


def test_a_primary_document_lifts_the_band(store):
    subject = add(store, SUBJECT)
    extract(store, subject, CLOSED)

    scored = analyze_document(subject, store, related_document_ids=[add(store, COURT_ORDER)]).scored_claims[0]

    assert chip(scored, "R3_PRIMARY_SUPPORT").state == "present"
    assert (scored.confidence_band.point, scored.status) == (0.63, "plausible")


def test_a_reprint_of_the_article_gives_no_support(store):
    subject = add(store, f"{WIRE}\n\nFir Gazette serves readers inland.", published_at="2026-03-14T09:00:00Z")
    extract(store, subject, CLOSED.removesuffix("."))

    briefing = analyze_document(subject, store, related_document_ids=wire_copies(store, 3))

    scored = briefing.scored_claims[0]
    assert (scored.status, scored.supporting_independent_streams) == ("unknown", 0)
    assert len(scored.supporting_quotes) == 3
    assert all(item["same_stream_as_article"] for item in scored.supporting_quotes)
    assert briefing.independence_summary.independent_evidence_streams == 1
    assert "article count is not proof" in briefing.independence_summary.warnings[0]


def test_rules_only_analysis_needs_no_model(store, client):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)

    def unavailable():
        raise HTTPException(status_code=503, detail={"code": "no_credentials"})

    main.app.dependency_overrides[main.get_llm] = unavailable
    address = f"/documents/{subject}/analyze"
    rules = {"deterministic_only": True, "related_document_ids": [log]}

    missing = client.post(address, json=rules)
    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "not_extracted")
    extract(store, subject, CLOSED)
    assert client.post(address).status_code == 200
    assert client.post(address, json={"related_document_ids": [log]}).status_code == 503
    done = client.post(address, json=rules)
    assert done.status_code == 200
    assert done.json()["scored_claims"][0]["contradicting_independent_streams"] == 1
    assert "fixed rules only" in " ".join(done.json()["model_disclosures"])


def test_analysis_without_other_documents_stays_unchecked(store):
    subject = add(store, SUBJECT)
    llm = scripted(CLOSED, store=store)

    briefing = analyze_document(subject, store, llm)

    assert [call.effort for call in llm.calls] == ["low"]
    assert briefing.scored_claims[0].status == "unchecked"
    assert briefing.coverage_matrix is None
    assert briefing.unresolved_questions == ["Claim 1: what do other sources or primary documents say?"]
    assert briefing.independence_summary.total_articles == 1


def test_briefing_before_any_stage_and_for_unknown_documents(store, client):
    subject = add(store, SUBJECT)

    body = client.get(f"/documents/{subject}/briefing").json()

    assert body["scored_claims"] == [] and body["coverage_matrix"] is None and body["model_assisted"] is False
    assert any("No claims have been extracted" in item for item in body["limitations"])
    assert client.get("/documents/doc-none/briefing").status_code == 404
    assert client.post("/documents/doc-none/analyze", json={"deterministic_only": True}).status_code == 404
    unknown = client.post(f"/documents/{subject}/analyze", json={"deterministic_only": True, "confidence": 1})
    assert unknown.status_code == 422


def test_unknown_related_documents_are_refused(store, client):
    subject = add(store, SUBJECT)
    extract(store, subject, CLOSED)
    response = client.post(
        f"/documents/{subject}/analyze", json={"deterministic_only": True, "related_document_ids": ["doc-none"]}
    )
    assert (response.status_code, response.json()["detail"]["code"]) == (422, "related_document_not_found")


def test_related_links_are_fetched_and_failures_are_shown(store):
    clear_robots_cache()
    page = (Path(__file__).parent / "fixtures" / "articles" / "jsonld_article.html").read_bytes()

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/story":
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=page)
        return httpx.Response(404, content=b"not found")

    subject = add(store, SUBJECT)
    extract(store, subject, CLOSED)
    briefing = analyze_document(
        subject,
        store,
        related_urls=["https://news.example.com/story", "https://news.example.com/missing"],
        fetch_transport=httpx.MockTransport(respond),
        fetch_resolver=lambda host, port: ["93.184.216.34"],
    )

    assert briefing.independence_summary.total_articles == 2
    assert any("Could not read https://news.example.com/missing" in item for item in briefing.independence_summary.warnings)
    assert briefing.scored_claims[0].status == "unknown"


@pytest.mark.parametrize("stage", ["claims", "evidence"])
def test_model_failures_are_recorded_and_store_no_briefing(store, client, stage):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    if stage == "evidence":
        extract(store, subject, CLOSED)
    main.app.dependency_overrides[main.get_llm] = lambda: FakeLLM([LLMError("overloaded", "Busy.")], store=store)

    failed = client.post(f"/documents/{subject}/analyze", json={"related_document_ids": [log]})

    assert (failed.status_code, failed.json()["detail"]["stage"]) == (503, stage)
    operation = {"claims": "claims_extraction_failed", "evidence": "evidence_check_failed"}[stage]
    assert any(item.operation == operation for item in store.events(subject_id=subject))
    assert store.list_records("briefing_v1") == []
    assert store.verify_ledger().valid


def test_briefing_follows_the_newest_stages_and_says_when_coverage_moved_on(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    analyze_document(subject, store, related_document_ids=[log])
    analyze_coverage(subject, [log, *wire_copies(store, 1)], store)

    stale = build_document_briefing(subject, store)
    assert NEWER_COVERAGE in stale.limitations
    assert stale.independence_summary.total_articles == 2

    fresh = analyze_document(subject, store)
    assert NEWER_COVERAGE not in fresh.limitations
    assert fresh.independence_summary.total_articles == 3
    assert fresh.scored_claims[0].status == "contested"

    extract(store, subject, BRACES)
    assert build_document_briefing(subject, store).scored_claims[0].status == "unchecked"


def test_evidence_without_a_covering_report_shows_no_stream_total(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    check_evidence(subject, [log], store)

    briefing = build_document_briefing(subject, store)

    assert briefing.independence_summary.independent_evidence_streams is None
    assert briefing.coverage_matrix is None
    assert UNMATCHED_STREAMS in briefing.limitations
    assert briefing.scored_claims[0].contradicting_independent_streams == 1


def test_stages_from_other_documents_are_refused(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    foreign = extract(store, log, "Sailings ran at half past every hour.")
    with pytest.raises(BriefingError, match="belongs to this document"):
        build_document_briefing(subject, store, claims_run_id=foreign.run_id)
    with pytest.raises(AnalysisError):
        analyze_document("doc-none", store)


def test_a_damaged_ledger_is_reported(store):
    subject = add(store, SUBJECT)
    extract(store, subject, CLOSED)
    assert build_document_briefing(subject, store).ledger_verified is True
    connection = store._connect()
    connection.execute("DROP TRIGGER IF EXISTS ledger_events_no_update")
    names = [row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")]
    for name in names:
        connection.execute(f"DROP TRIGGER {name}")
    connection.execute("UPDATE ledger_events SET reason = 'changed' WHERE seq = 1")
    assert build_document_briefing(subject, store).ledger_verified is False


NOTHING_FOUND = "supports or contradicts it"
NO_CONTRADICTION = "No independent stream contradicts this"


def run_with(*found: EvidenceEdge, primary: bool = False, own: str | None = None) -> EvidenceRun:
    counted = [edge for edge in found if edge.cluster_id != own]

    def streams(stance: EvidenceStance) -> int:
        return len({edge.cluster_id for edge in counted if edge.stance is stance})

    run = evidence_of()
    summary = run.claim_summaries[0].model_copy(
        update={
            "supporting_edges": [edge for edge in found if edge.stance is EvidenceStance.SUPPORTED],
            "contradicting_edges": [edge for edge in found if edge.stance is EvidenceStance.CONTRADICTED],
            "context_edges": [
                edge for edge in found if edge.stance in (EvidenceStance.CONFLICTING, EvidenceStance.INSUFFICIENT)
            ],
            "supporting_independent_streams": streams(EvidenceStance.SUPPORTED),
            "contradicting_independent_streams": streams(EvidenceStance.CONTRADICTED),
            "has_primary_support": primary,
            "any_checker_disagreement": any(edge.checkers_disagree for edge in found),
        }
    )
    return run.model_copy(update={"claim_summaries": [summary], "subject_cluster_id": own})


def disputed(count: int, second: EvidenceStance, stance: EvidenceStance = EvidenceStance.SUPPORTED) -> list[EvidenceEdge]:
    return [
        edge.model_copy(
            update={
                "edge_id": f"{edge.edge_id}-disputed", "evidence_document_id": f"{edge.evidence_document_id}-disputed",
                "cluster_id": f"{edge.cluster_id}-disputed", "second_checker_stance": second,
            }
        )
        for edge in edges(stance, count, disagree=True, dual=True)
    ]


def scored_with(*found: EvidenceEdge, claim: ExtractedClaim | None = None, **details) -> ScoredClaim:
    return score_real_claims(extraction_of(claim or claim_of()), run_with(*found, **details), None)[0]


def wording(scored: ScoredClaim) -> str:
    return " ".join([*scored.confidence_reasons, *(item.label for item in scored.evidence_state_vector)])


def footprint(store: Store) -> tuple[int, int]:
    return len(store.events()), len(store.list_records("briefing_v1"))


def test_reading_a_briefing_never_writes(store, client):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    address = f"/documents/{subject}/briefing"

    def read_twice() -> dict:
        before = footprint(store)
        first, second = client.get(address), client.get(address)
        assert first.status_code == second.status_code == 200
        assert first.json()["briefing_id"] == second.json()["briefing_id"]
        assert footprint(store) == before
        return second.json()

    read_twice()
    extract(store, subject, CLOSED)
    assert read_twice()["scored_claims"][0]["status"] == "unchecked"
    analyze_coverage(subject, [log], store)
    read_twice()
    check_evidence(subject, [log], store)
    unsaved = read_twice()
    assert unsaved["scored_claims"][0]["contradicting_independent_streams"] == 1
    assert footprint(store)[1] == 0

    posted = client.post(f"/documents/{subject}/analyze", json={"deterministic_only": True}).json()
    assert posted["briefing_id"] == unsaved["briefing_id"]
    assert footprint(store)[1] == 1
    assert read_twice() == posted
    extract(store, subject, BRACES)
    assert read_twice()["briefing_id"] != posted["briefing_id"]
    assert footprint(store)[1] == 1


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_reading_a_briefing_survives_lost_article_text(store, client, damage):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    analyze_document(subject, store, related_document_ids=[log])
    path = store._blob_path(str(store.get_document(log).text_sha256))
    path.chmod(0o600)
    if damage == "missing":
        path.rename(path.with_name("moved"))
    else:
        path.write_bytes(b"changed")
    before = footprint(store)

    response = client.get(f"/documents/{subject}/briefing")

    assert response.status_code == 200
    assert response.json()["coverage_matrix"] is None
    assert MATRIX_UNAVAILABLE in response.json()["limitations"]
    assert response.json()["scored_claims"][0]["contradicting_independent_streams"] == 1
    assert footprint(store) == before


@pytest.mark.parametrize("error", [KeyError("doc"), OSError("unreadable")])
def test_reading_a_briefing_survives_other_matrix_failures(store, client, monkeypatch, error):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    extract(store, subject, CLOSED)
    analyze_document(subject, store, related_document_ids=[log])

    def broken(*_):
        raise error

    monkeypatch.setattr("app.briefing_v1.build_coverage_matrix", broken)
    response = client.get(f"/documents/{subject}/briefing")
    assert response.status_code == 200 and MATRIX_UNAVAILABLE in response.json()["limitations"]


@pytest.mark.parametrize("supporting", [0, 1, 3])
@pytest.mark.parametrize("contradicting", [0, 1])
def test_conflicting_evidence_makes_a_claim_contested(supporting, contradicting):
    clear = [*edges(EvidenceStance.SUPPORTED, supporting), *edges(EvidenceStance.CONTRADICTED, contradicting)]
    plain, scored = scored_with(*clear), scored_with(*clear, *edges(EvidenceStance.CONFLICTING, 1))

    assert scored.status == "contested"
    assert chip(scored, "R3_CONFLICTING_EVIDENCE").state == "flagged"
    assert scored.confidence_band.width > plain.confidence_band.width
    assert scored.confidence_band.point <= 0.50
    assert [item["edge_id"] for item in scored.conflicting_quotes] == ["edge-conflicting-0"]
    assert scored.conflicting_quotes[0]["quote"] == CLOSED
    assert scored.conflicting_independent_streams == 1
    assert NOTHING_FOUND not in wording(scored) and NO_CONTRADICTION not in wording(scored)
    questions = " ".join(unresolved_questions([scored]))
    assert "point both ways" in questions or "points both ways" in questions
    assert "nothing compared" not in questions


def test_a_conflicting_passage_in_the_articles_own_stream_is_listed_but_not_counted():
    scored = scored_with(*edges(EvidenceStance.CONFLICTING, 1), own="conflicting-0")

    assert (scored.status, scored.conflicting_independent_streams) == ("unknown", 0)
    assert chip(scored, "R3_CONFLICTING_EVIDENCE") is None
    assert scored.conflicting_quotes[0]["same_stream_as_article"] is True


def test_a_reprints_conflicting_passage_is_not_counted_without_a_stored_report(store):
    subject = add(store, f"{WIRE}\n\nFir Gazette serves readers inland.")
    extract(store, subject, CLOSED.removesuffix("."))
    copies = wire_copies(store, 1)
    run = check_evidence(subject, copies, store, llm=answering(WIRE_SENTENCE, "conflicting"))
    assert run.coverage_report_id is None

    scored = build_document_briefing(subject, store).scored_claims[0]

    assert scored.conflicting_quotes[0]["same_stream_as_article"] is True
    assert scored.conflicting_independent_streams == 0 and scored.status != "contested"


def answering(quote: str, stance: str) -> FakeLLM:
    def respond(call):
        claim_id = re.search(r"claim_id: (\S+)", call.user_content).group(1)
        found = [{"claim_id": claim_id, "evidence_quote": quote, "stance": stance, "rationale": "Mixed wording."}]
        return {"edges": found if quote in call.user_content else []}

    return FakeLLM(respond)


def test_conflicting_evidence_reaches_the_briefing_and_the_grid(store):
    subject = add(store, SUBJECT)
    extract(store, subject, CLOSED)
    note = "Port staff gave two accounts of whether the harbor authority closed the Salt Point ferry terminal on Friday."
    related = [add(store, f"{note} Gulls circled."), add(store, "Marlow bakers held their yearly fair before noon.")]

    briefing = analyze_document(subject, store, answering(note, "conflicting"), related_document_ids=related)

    scored = briefing.scored_claims[0]
    assert scored.status == "contested"
    assert [item["quote"] for item in scored.conflicting_quotes] == [note]
    assert scored.conflicting_quotes[0]["same_stream_as_article"] is False
    cells = {tuple(cell.mentioned_in_document_ids): cell for cell in briefing.coverage_matrix.rows[0].cells}
    assert (cells[(related[0],)].state, cells[(related[0],)].conflicting_passages) == ("mentioned", 1)


def grid(store: Store, texts: list[str], found: dict[int, list[EvidenceStance]], difference: str | None = None):
    subject = add(store, SUBJECT)
    run = extract(store, subject, CLOSED)
    related = [add(store, text) for text in texts]
    report = analyze_coverage(subject, related, store)
    base = check_evidence(subject, related, store)
    made = [
        edge.model_copy(update={"evidence_document_id": related[number], "difference": difference})
        for number, stances in found.items()
        for stance in stances
        for edge in edges(stance, 1)
    ]
    summary = run_with(*made).claim_summaries[0].model_copy(update={"claim_id": run.claims[0].claim_id})
    row = build_coverage_matrix(run, report, base.model_copy(update={"claim_summaries": [summary]}), store).rows[0]
    where = {member: item.cluster_id for item in report.clusters for member in item.member_document_ids}
    cells = {cell.cluster_id: cell for cell in row.cells}
    return [cells[where[item]] for item in related], [(item.kind, item.text) for item in row.signals]


UNRELATED = [
    "Marlow bakers held their yearly fair and sold every loaf before noon.",
    "Rowers in Tidewell trained through heavy rain for a race.",
]


def test_conflicting_passages_count_as_mentions_and_insufficient_ones_do_not(store):
    cells, signals = grid(store, UNRELATED, {0: [EvidenceStance.CONFLICTING], 1: [EvidenceStance.CONFLICTING]})
    assert [cell.state for cell in cells] == ["mentioned", "mentioned"]
    assert all(cell.emphasis != "absent" for cell in cells) and signals == []


def test_insufficient_passages_alone_stay_not_mentioned(store):
    cells, signals = grid(store, UNRELATED, {0: [EvidenceStance.INSUFFICIENT], 1: [EvidenceStance.INSUFFICIENT]})
    assert [cell.state for cell in cells] == ["not_mentioned", "not_mentioned"]
    assert signals == [("omission", "Mentioned in this account; not present in 2 of 2 other independent streams.")]


@pytest.mark.parametrize("difference", ["part", "unconfirmed"])
def test_part_and_unconfirmed_contradictions_count_as_mentions_not_divergence(store, difference):
    cells, signals = grid(store, UNRELATED, {0: [EvidenceStance.CONTRADICTED], 1: [EvidenceStance.CONTRADICTED]}, difference)
    assert [(cell.state, cell.contradicting_passages) for cell in cells] == [("mentioned", 0), ("mentioned", 0)]
    assert signals == []


BOTH = [EvidenceStance.SUPPORTED, EvidenceStance.CONTRADICTED]


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ({0: BOTH}, MIXED_STREAM),
        ({0: BOTH[:1], 1: BOTH[1:]}, "Independent streams diverge on this claim (1 supporting, 1 contradicting)."),
        ({0: BOTH, 1: BOTH[:1]}, "Independent streams diverge on this claim (2 supporting, 1 contradicting)."),
    ],
)
def test_divergence_wording_needs_two_streams(store, found, expected):
    _, signals = grid(store, UNRELATED, found)
    assert [text for kind, text in signals if kind == "divergence"] == [expected]


@pytest.mark.parametrize("second", [EvidenceStance.CONTRADICTED, EvidenceStance.CONFLICTING])
def test_disputed_support_earns_no_points(second):
    agreed = scored_with(*edges(EvidenceStance.SUPPORTED, 3, dual=True), primary=True)
    scored = scored_with(*disputed(3, second), primary=True)

    assert agreed.status == "strongly_corroborated"
    assert (scored.confidence_band.point, scored.status) == (0.20, "unresolved")
    assert (scored.undisputed_supporting_streams, scored.disputed_supporting_streams) == (0, 3)
    assert scored.confidence_band.width > agreed.confidence_band.width
    assert chip(scored, "R3_INDEPENDENT_STREAMS").state == "disagreed"
    assert chip(scored, "R3_PRIMARY_SUPPORT").state == "disagreed"
    assert chip(scored, "R3_CHECKER_DISAGREEMENT").state == "disagreed"
    assert second.value in chip(scored, "R3_CONTRADICTION").label
    assert any(second.value in item for item in scored.confidence_reasons)
    assert NO_CONTRADICTION not in wording(scored) and NOTHING_FOUND not in wording(scored)
    assert scored.supporting_quotes[0]["second_checker_stance"] == second.value


def test_only_undisputed_streams_earn_points():
    clear = edges(EvidenceStance.SUPPORTED, 1)
    scored = scored_with(*clear, *disputed(2, EvidenceStance.CONTRADICTED))

    assert scored.confidence_band.point == scored_with(*clear).confidence_band.point == 0.38
    assert (scored.undisputed_supporting_streams, scored.disputed_supporting_streams) == (1, 2)
    assert "+0.18" in chip(scored, "R3_INDEPENDENT_STREAMS").effect
    assert NO_CONTRADICTION not in wording(scored)


def test_disputed_primary_support_earns_no_primary_points():
    record = [
        edge.model_copy(update={"source_proximity": SourceProximity.PRIMARY_DOCUMENT})
        for edge in disputed(1, EvidenceStance.CONTRADICTED)
    ]
    scored = scored_with(*edges(EvidenceStance.SUPPORTED, 3), *record, primary=True, claim=claim_of(**ANONYMOUS))
    assert chip(scored, "R3_PRIMARY_SUPPORT").state == "disagreed"
    assert scored.confidence_band.point == 0.45


def test_disputed_support_widens_the_band_and_never_reaches_probable():
    for claim, evidence in every_combination():
        against = edges(EvidenceStance.CONTRADICTED, evidence["contradicting"])
        for number in range(1, evidence["supporting"] + 1):
            clear = edges(EvidenceStance.SUPPORTED, evidence["supporting"] - number)
            agreed = score(claim, **evidence)
            scored = scored_with(
                *clear, *disputed(number, EvidenceStance.CONTRADICTED), *against, claim=claim, primary=evidence["primary"]
            )
            assert scored.confidence_band.width > agreed.confidence_band.width, evidence
            assert scored.confidence_band.point <= min(agreed.confidence_band.point, 0.60)
            assert scored.status not in ("probable", "strongly_corroborated")


def test_disagreement_still_widens_the_band_when_evidence_conflicts():
    for claim, evidence in every_combination():
        found = [
            *edges(EvidenceStance.SUPPORTED, evidence["supporting"]), *edges(EvidenceStance.CONTRADICTED, evidence["contradicting"]),
        ]
        for count in (1, 3, 9):
            mixed = edges(EvidenceStance.CONFLICTING, count)
            flagged = [mixed[0].model_copy(update={"checkers_disagree": True}), *mixed[1:]]
            agreed = scored_with(*found, *mixed, claim=claim, primary=evidence["primary"])
            differed = scored_with(*found, *flagged, claim=claim, primary=evidence["primary"])
            assert agreed.status == differed.status == "contested"
            assert differed.confidence_band.width > agreed.confidence_band.width, (evidence, count)


def test_a_contradiction_only_the_second_checker_saw_is_disclosed():
    scored = scored_with(*disputed(1, EvidenceStance.CONTRADICTED, EvidenceStance.INSUFFICIENT))

    assert scored.status == "unresolved" and scored.confidence_band.point == 0.20
    assert "contradicted" in chip(scored, "R3_CONTRADICTION").label
    assert NOTHING_FOUND not in wording(scored) and NO_CONTRADICTION not in wording(scored)
    assert not any("nothing compared" in item for item in unresolved_questions([scored]))


def test_an_unsettled_second_reading_is_not_called_uncontradicted():
    scored = scored_with(*disputed(2, EvidenceStance.INSUFFICIENT))

    assert (scored.undisputed_supporting_streams, scored.disputed_supporting_streams) == (2, 0)
    assert chip(scored, "R3_CONTRADICTION").state == "disagreed"
    assert NO_CONTRADICTION not in wording(scored)


def stating_a_part(count: int, cluster: str = "part") -> list[EvidenceEdge]:
    return [
        edge.model_copy(update={"supported_part": "closed the ferry terminal", "cluster_id": f"{cluster}-{number}"})
        for number, edge in enumerate(edges(EvidenceStance.INSUFFICIENT, count, dual=True))
    ]


def test_partial_support_is_named_but_earns_nothing():
    plain = scored_with(*edges(EvidenceStance.INSUFFICIENT, 3, dual=True))
    scored = scored_with(*stating_a_part(3))

    assert (plain.status, scored.status) == ("unknown", "partly_supported")
    assert scored.confidence_band == plain.confidence_band
    assert (scored.partial_independent_streams, scored.supporting_independent_streams) == (3, 0)
    assert "no points" in chip(scored, "R3_PARTIAL_SUPPORT").effect and chip(plain, "R3_PARTIAL_SUPPORT") is None
    assert NOTHING_FOUND not in wording(scored)
    assert unresolved_questions([scored]) == ["Claim 1: other sources support only part of it. Does any source cover all of it?"]


def test_partial_support_changes_no_other_status_or_band():
    for found in ([], edges(EvidenceStance.SUPPORTED, 1), edges(EvidenceStance.CONTRADICTED, 2), edges(EvidenceStance.CONFLICTING, 1)):
        base, added = scored_with(*found), scored_with(*found, *stating_a_part(2))
        assert added.confidence_band == base.confidence_band
        assert added.status == (base.status if found else "partly_supported")
        assert added.partial_independent_streams == 2


def test_a_source_that_already_takes_a_side_is_not_counted_again_for_a_part():
    support = edges(EvidenceStance.SUPPORTED, 1)
    scored = scored_with(*support, *stating_a_part(1, "supported"))
    assert support[0].cluster_id == "supported-0" and scored.partial_independent_streams == 0
    assert scored.partial_quotes == [] and len(scored.related_quotes) == 1


def test_the_page_never_says_nothing_was_found_beside_related_passages():
    related = scored_with(*edges(EvidenceStance.INSUFFICIENT, 2, dual=True))
    empty = score()

    assert related.related_quotes and NOTHING_FOUND not in wording(related)
    assert unresolved_questions([related]) == ["Claim 1: the related passages found do not settle it. Where could it be checked?"]
    assert NOTHING_FOUND in wording(empty)
    assert unresolved_questions([empty]) == [
        "Claim 1: nothing compared so far supports or contradicts it. Where could it be checked?"
    ]


def test_a_part_stated_only_by_the_articles_own_stream_is_not_called_nothing():
    (edge,) = stating_a_part(1)
    scored = score_real_claims(extraction_of(claim_of()), run_with(edge, own=edge.cluster_id), None)[0]
    assert scored.partial_quotes and scored.partial_independent_streams == 0 and scored.status == "unknown"
    assert "share an origin with this article" in unresolved_questions([scored])[0]


def test_contradicted_claims_are_told_apart_from_thinly_supported_ones():
    against, thin = score(contradicting=4), score(supporting=1)
    assert (against.status, thin.status) == ("contradicted", "unresolved")
    assert "contradict it and none supports it" in unresolved_questions([against])[0]
    assert unresolved_questions([thin]) == [
        "Claim 1: only one independent source supports it. Is there another that did its own reporting?"
    ]
    mixed = scored_with(*edges(EvidenceStance.CONTRADICTED, 1), *stating_a_part(1))
    assert mixed.status == "contradicted" and "none supports all of it" in unresolved_questions([mixed])[0]


@pytest.mark.parametrize("second", [EvidenceStance.SUPPORTED, EvidenceStance.CONFLICTING])
def test_a_contradiction_the_checkers_read_in_opposite_ways_picks_no_side(second):
    doubted = [
        edge.model_copy(update={"checkers_disagree": True, "second_checker_stance": second})
        for edge in edges(EvidenceStance.CONTRADICTED, 2, dual=True)
    ]
    scored = scored_with(*doubted)
    assert scored.status == "unresolved" and scored.contradicting_independent_streams == 2
    assert unresolved_questions([scored]) == ["Claim 1: the checkers read a passage differently. What does the passage say in context?"]
    assert scored_with(doubted[0], edges(EvidenceStance.CONTRADICTED, 2, dual=True)[1]).status == "contradicted"


def differing(kind: str, count: int = 1, stance: EvidenceStance = EvidenceStance.CONTRADICTED) -> list[EvidenceEdge]:
    return [
        edge.model_copy(update={"difference": kind, "edge_id": f"edge-{kind}-{number}", "cluster_id": f"{kind}-{number}"})
        for number, edge in enumerate(edges(stance, count, dual=True))
    ]


def with_context(run: EvidenceRun, *context: EvidenceEdge) -> EvidenceRun:
    summary = run.claim_summaries[0]
    return run.model_copy(update={"claim_summaries": [summary.model_copy(update={"context_edges": [*summary.context_edges, *context]})]})


def test_a_part_difference_caps_and_widens_but_takes_no_points():
    supported = edges(EvidenceStance.SUPPORTED, 3)
    plain = score_real_claims(extraction_of(claim_of()), run_with(*supported), None)[0]
    scored = score_real_claims(extraction_of(claim_of()), with_context(run_with(*supported), *differing("part", 2)), None)[0]
    assert (plain.status, scored.status) == ("plausible", "partly_contradicted")
    assert scored.confidence_band.point == 0.50 and scored.confidence_band.width == pytest.approx(plain.confidence_band.width + 0.16)
    assert "different figure for part of it" in unresolved_questions([scored])[0]
    firm = score_real_claims(extraction_of(claim_of()), with_context(run_with(*edges(EvidenceStance.CONTRADICTED, 1)), *differing("part")), None)[0]
    assert firm.status == "contradicted"


def test_unconfirmed_contradictions_cap_and_widen_without_lowering_the_point():
    for supporting, primary, status, point in ((0, False, "unresolved", 0.20), (1, False, "unresolved", 0.38), (3, True, "plausible", 0.60)):
        scored = scored_with(*edges(EvidenceStance.SUPPORTED, supporting), *differing("unconfirmed"), primary=primary)
        assert (scored.status, scored.confidence_band.point) == (status, point)
        assert NO_CONTRADICTION not in wording(scored) and NOTHING_FOUND not in wording(scored)
        assert any("possibly against" in question for question in unresolved_questions([scored]))
    both = scored_with(*edges(EvidenceStance.CONTRADICTED, 1), *differing("unconfirmed"))
    assert (both.status, both.contradicting_independent_streams, both.unconfirmed_contradicting_streams) == ("contradicted", 2, 1)


def test_passages_the_fixed_rules_could_not_read_are_named_beside_the_agreement():
    silent = [edge.model_copy(update={"second_checker_stance": EvidenceStance.INSUFFICIENT}) for edge in edges(EvidenceStance.SUPPORTED, 2, dual=True)]
    assert "on 2 passages for or against, the fixed rules reached no reading" in chip(scored_with(*silent), "R3_CHECKER_DISAGREEMENT").label
    agreed = scored_with(*edges(EvidenceStance.SUPPORTED, 2, dual=True))
    assert chip(agreed, "R3_CHECKER_DISAGREEMENT").label == "The two checkers gave no opposite readings"


def test_every_open_claim_has_a_question():
    still_open = {"unchecked", "unknown", "other_count", "partly_supported", "unresolved", "partly_contradicted", "contradicted", "contested"}
    seen = set()
    for claim, evidence in every_combination():
        scored = score(claim, **evidence)
        seen.add(scored.status)
        assert scored.status not in still_open or unresolved_questions([scored]), evidence
    counted = edges(EvidenceStance.INSUFFICIENT, 1, dual=True)[0]
    other = OtherCount(direction="higher", figure="at least 9", claim_figure="at least 4", counted="killed")
    another = counted.model_copy(update={"difference": "other_count", "other_counts": [other]})
    for context in (differing("part"), [another]):
        scored = score_real_claims(extraction_of(claim_of()), with_context(run_with(), *context), None)[0]
        seen.add(scored.status)
        assert len(unresolved_questions([scored])) == 1
    assert {"unknown", "unresolved", "contradicted", "contested", "partly_contradicted", "other_count"} <= seen


def test_checker_disagreement_on_a_future_claim_is_disclosed_without_a_band():
    claim = claim_of(verifiability=VerifiabilityKind.NOT_CHECKABLE_FUTURE)
    plain = scored_with(*edges(EvidenceStance.SUPPORTED, 1), claim=claim)
    scored = scored_with(*disputed(1, EvidenceStance.CONTRADICTED), claim=claim)

    assert chip(plain, "R3_CHECKER_DISAGREEMENT") is None
    assert (scored.status, scored.confidence_band.width) == ("not_checkable", 0)
    assert "no band to widen" in chip(scored, "R3_CHECKER_DISAGREEMENT").effect
    assert any("no band to widen" in item for item in scored.confidence_reasons)


def no_model():
    raise HTTPException(status_code=503, detail={"code": "no_credentials"})


def test_replay_works_without_a_model_provider(store, client):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    address, body = f"/documents/{subject}/analyze", {"related_document_ids": [log]}
    main.app.dependency_overrides[main.get_llm] = no_model
    assert client.post(address, json=body).status_code == 503
    llm = scripted(CLOSED, store=store)
    main.app.dependency_overrides[main.get_llm] = lambda: llm
    first = client.post(address, json=body)
    before = footprint(store)

    main.app.dependency_overrides[main.get_llm] = no_model
    again = client.post(address, json=body)

    assert first.status_code == again.status_code == 200
    assert again.json() == first.json() and first.json()["model_assisted"] is True
    assert footprint(store) == before
    assert client.post(address, json={**body, "model": "another-model"}).status_code == 503
    assert client.post(address, json={**body, "deterministic_only": True}).status_code == 200


def test_replay_works_when_the_model_call_has_no_credentials(store):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    first = analyze_document(subject, store, scripted(CLOSED), related_document_ids=[log])
    signed_out = FakeLLM(lambda call: LLMError("no_credentials", "Not signed in."), default_model="other-model")

    assert analyze_document(subject, store, signed_out, related_document_ids=[log]) == first
    with pytest.raises(AnalysisError) as refused:
        analyze_document(subject, store, signed_out, related_document_ids=[log, add(store, COURT_ORDER)])
    assert refused.value.code == "no_credentials"


def test_the_model_client_is_opened_only_when_a_stage_needs_it(store, monkeypatch):
    monkeypatch.setenv("LUMEN_MODEL", "fake-model")
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    llm, opened = scripted(CLOSED), []

    def open_model():
        opened.append(True)
        return llm

    analyze_document(subject, store, llm_factory=open_model)
    assert len(opened) == 1
    analyze_document(subject, store, llm_factory=open_model)
    assert len(opened) == 1
    first = analyze_document(subject, store, llm_factory=open_model, related_document_ids=[log])
    assert len(opened) == 2
    assert analyze_document(subject, store, llm_factory=open_model, related_document_ids=[log]) == first
    analyze_document(subject, store, llm_factory=open_model, related_document_ids=[log], deterministic_only=True)
    assert len(opened) == 2


def test_new_code_carries_no_comments_or_docstrings():
    package = Path(main.__file__).parent
    names = ("scoring_v3.py", "briefing_v1.py", "pipeline.py", "coverage/matrix.py")
    for path in [*(package / name for name in names), Path(__file__)]:
        source = path.read_text(encoding="utf-8")
        assert not [item for item in tokenize.generate_tokens(io.StringIO(source).readline) if item.type == tokenize.COMMENT]
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))]
        assert not any(ast.get_docstring(node) for node in nodes)


def test_evidence_recorded_under_older_rules_is_kept_but_not_replayed(store, monkeypatch):
    subject, log = add(store, SUBJECT), add(store, DOCK_LOG)
    with monkeypatch.context() as older:
        older.setattr("app.evidence.check.RULE_VERSION", "lumen.evidence.v0.2")
        older.setattr("app.pipeline.EVIDENCE_RULE_VERSION", "lumen.evidence.v0.2")
        analyze_document(subject, store, scripted(CLOSED), related_document_ids=[log])
    signed_out = FakeLLM(lambda call: LLMError("no_credentials", "Not signed in."), default_model="fake-model")
    with pytest.raises(AnalysisError) as refused:
        analyze_document(subject, store, signed_out, related_document_ids=[log])
    assert refused.value.code == "no_credentials"

    llm = scripted(CLOSED)
    analyze_document(subject, store, llm, related_document_ids=[log])

    assert len(llm.calls) == 1
    runs = [EvidenceRun.model_validate(item) for item in store.list_records("evidence_run", subject_id=subject)]
    assert [item.rule_version for item in runs] == ["lumen.evidence.v0.2", "lumen.evidence.v0.6"]


def test_a_lettered_name_before_a_full_stop_counts_as_a_mention_in_the_grid(store):
    subject = add(store, "The Orrin seat went to Party A.\n\nThe count ended at dawn.")
    run = extract(store, subject, "The Orrin seat went to Party A.")
    notice = add(store, "Rain fell. The Orrin seat went to Party A. Sweepers were clearing up.")

    matrix = build_coverage_matrix(run, analyze_coverage(subject, [notice], store), None, store)

    assert matrix.rule_version == "lumen.matrix.v0.3"
    assert [cell.state for cell in matrix.rows[0].cells] == ["mentioned", "mentioned"]
