from __future__ import annotations

import ast
import io
import re
import time
import tokenize
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.briefing_v1 import build_document_briefing
from app.claims import extract_claims
from app.claims.matching import locate_quote
from app.evidence import check_evidence
from app.evidence.claimreview import INDEX_ENV_VAR
from app.ingest import ingest_text
from app.llm import FakeLLM, LLMError, load_prompt
from app.rhetoric import (
    ANALYSIS_LABEL,
    FRAMING_LIMITATIONS,
    DeviceDetection,
    DeviceScope,
    FramingError,
    FramingRun,
    HeadlineBodyGap,
    NeutralRestatement,
    TechniqueId,
    analyze_framing,
    contains_forbidden_intent_word,
    detect_devices,
    detect_headline_body_gaps,
    verify_neutral_restatement,
)
from app.rhetoric import analyze as framing
from app.rhetoric.detectors import FAMILIES, MECHANISMS, MODEL_TECHNIQUES, STRUCTURAL
from app.rhetoric.neutral import FORBIDDEN_INTENT_WORDS
from app.rhetoric.types import (
    MAX_GAP_SPAN_CHARS,
    MAX_REJECTED_QUOTE_CHARS,
    RULE_VERSION,
    WITHHELD_SPAN,
    WITHHELD_TECHNIQUE,
    WITHHELD_WORDING,
    RejectedDevice,
)
from app.scoring_v3 import score_real_claims
from app.storage import Store

APP = Path(main.__file__).parent
CLOSED = "The harbor authority closed the Salt Point ferry terminal on Friday."
HEADLINE = "Harbor Authority Cuts Ferry Fares 30%"
ARTICLE = (
    f"{CLOSED} The reckless decision will destroy every family on the island, and fares rose 40%.\n\n"
    "Unnamed officials said the terminal was unsafe. If approved by the board, the harbor authority would cut ferry fares "
    "by 12 percent.\n\n"
    "Senator Smith called it a 'catastrophic betrayal'. \"Either we reopen it or we lose the island,\" Smith said.\n\n"
    "Travelers waited beside the ticket office while crews measured the beams and wrote down each number in a blue book."
)
LOG = "The harbor authority closed the Salt Point ferry terminal on Friday. The dock log records the time as noon."


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.delenv(INDEX_ENV_VAR, raising=False)
    monkeypatch.delenv("LUMEN_MODEL", raising=False)
    with Store(tmp_path / "data") as opened:
        yield opened


@pytest.fixture()
def client(store):
    main.app.dependency_overrides[main.get_store] = lambda: store
    yield TestClient(main.app)
    main.app.dependency_overrides.clear()


def add(store: Store, text: str = ARTICLE, title: str | None = HEADLINE) -> str:
    return ingest_text(text, store=store, title=title).document.document_id


def proposal(quote: str, technique: str = "loaded_language", observation: str = "Uses a strong adjective.", rewrite: str = "", paragraph: int = 1) -> dict:
    return {
        "technique": technique, "paragraph": paragraph, "span_quote": quote, "observation": observation,
        "neutral_restatement": rewrite,
    }


def proposing(*items: dict, store: Store | None = None) -> FakeLLM:
    return FakeLLM(lambda call: {"devices": list(items)}, store=store)


def run_with(store: Store, *items: dict, text: str = ARTICLE) -> FramingRun:
    return analyze_framing(add(store, text), store, proposing(*items, store=store))


def gaps(headline: str | None, body: str, kind: str | None = None) -> list[HeadlineBodyGap]:
    return [item for item in detect_headline_body_gaps(headline, body) if kind in (None, item.gap_type)]


def found(text: str, technique: TechniqueId | None = None) -> list[DeviceDetection]:
    return [item for item in detect_devices(text) if technique in (None, item.technique_id)]


def generated_text(run: FramingRun) -> list[str]:
    parts = [item.explanation for item in run.headline_gaps]
    for item in run.devices:
        parts.extend([item.mechanism_explanation, item.family, item.speaker_note or ""])
        parts.append(item.neutral_restatement.text if item.neutral_restatement else "")
    return [*parts, *run.limitations]


@pytest.mark.parametrize(
    ("headline", "body", "span", "in_body"),
    [
        ("Tax Bill Cuts Rates 20%", "The tax bill cuts rates by 12 percent, the office said.", "20%", "12 percent"),
        ("Storm Kills 40 in Marlow", "The storm killed 14 people in Marlow.", "40", "14 people"),
        ("City Loses $5 Million on Bridge", "The city lost £5 million on the bridge.", "$5 Million", "£5 million"),
        ("City Loses $5 Million on Bridge", "The city lost $500,000 on the bridge.", "$5 Million", "$500,000"),
        ("Rents Up 20% in Denver", "Rents rose for 20 people in Denver.", "20%", "20 people"),
        ("Three Killed in Crash", "Two people were killed in the crash.", "Three", "Two people"),
        ("Fares Rise More Than 50 Percent", "Fares rose 12 percent.", "50 Percent", "12 percent"),
        ("Bridge Budget Doubled Since 2019", "The bridge budget doubled after 2021.", "2019", "2021"),
        ("Rates Fall 19.5%", "Rates fell 20.5%.", "19.5%", "20.5%"),
    ],
)
def test_headline_figures_missing_from_the_body(headline, body, span, in_body):
    (gap,) = gaps(headline, body, "number_mismatch")
    assert gap.headline_span == span and span in headline
    assert in_body in gap.body_span and gap.body_span in body
    assert gap.analysis_label == ANALYSIS_LABEL


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("Tax Bill Cuts Rates 20%", "The bill cuts rates by 20 percent."),
        ("Damage Hits $4.2M", "Damage reached $4.23 million."),
        ("Nearly 5,000 Homes Lose Power", "Power was cut to 4,987 homes."),
        ("More Than 20 Hurt", "The crash hurt 23 people."),
        ("Two Dead in Fire", "The fire killed 2 people."),
        ("5,000 March in Marlow", "Five thousand people marched in Marlow."),
        ("COVID-19 Cases Fall", "Cases of the virus fell."),
        ("Half of Voters Undecided, 50% Say", "About half of voters are undecided."),
        ("Fares Rise 20%", "Fares rose from 15 to 20 percent."),
        ("Budget Tops 1 Million", "The budget passed one million."),
        ("Closed Since Feb. 3", "It has been closed since February 3."),
        ("5 Things to Know About the Vote", "Voters go to the polls on Tuesday."),
        ("10-Mile Road Opens", "The road, 16 km long, opened."),
    ],
)
def test_matching_figures_are_not_reported(headline, body):
    assert gaps(headline, body, "number_mismatch") == []


def test_attribution_shift_when_unnamed_officials_carry_the_claim():
    body = "The bridge fell on Monday.\n\nUnnamed officials said sabotage may have caused the collapse."
    (gap,) = gaps("Bridge Collapse Caused by Sabotage", body, "attribution_shift")
    assert gap.headline_span == "Bridge Collapse Caused by Sabotage"
    assert gap.body_span == "Unnamed officials said sabotage may have caused the collapse."
    assert "unnamed sources" in gap.explanation


@pytest.mark.parametrize(
    "body",
    [
        "Officials said sabotage caused the bridge collapse.",
        "Sources say the bridge collapse was caused by sabotage.",
        "Sabotage reportedly caused the bridge collapse.",
        "The bridge collapse was allegedly caused by sabotage.",
        "Unnamed officials said sabotage may have played a part.",
    ],
)
def test_attribution_shift_wordings(body):
    assert gaps("Bridge Collapse Caused by Sabotage", body, "attribution_shift")


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("Sabotage May Have Caused Bridge Collapse, Officials Say", "Officials said sabotage may have caused the bridge collapse."),
        ("Police: Sabotage Caused Bridge Collapse", "Officials said sabotage caused the bridge collapse."),
        ("Bridge Collapse Caused by Sabotage", "Sabotage caused the bridge collapse. Officials said the bridge collapse was caused by sabotage."),
        ("Three Killed in Bridge Collapse", "Three people were killed when a bridge collapsed. Officials said the bridge collapse came at noon."),
        ("Bridge Collapse Caused by Sabotage", "Engineer Jane Doe said sabotage caused the bridge collapse."),
        ("Mayor Opens Bridge", "The bridge was opened on Monday. Officials said the mayor was informed."),
    ],
)
def test_attribution_shift_is_not_reported_when_the_headline_matches(headline, body):
    assert gaps(headline, body, "attribution_shift") == []


def test_a_claim_from_an_opposing_party_is_an_attribution_shift_either_way_round():
    headline = "Tax Plan Will Bankrupt Families"
    body = "{} Sen. Ann Lee said the {}' tax plan will bankrupt families."
    left = gaps(headline, body.format("Republican", "Democrats"), "attribution_shift")
    right = gaps(headline, body.format("Democratic", "Republicans"), "attribution_shift")
    assert len(left) == len(right) == 1
    assert left[0].explanation == right[0].explanation and "opposing side" in left[0].explanation
    assert gaps(headline, "Republican Sen. Ann Lee said the tax plan will bankrupt families.", "attribution_shift") == []


@pytest.mark.parametrize(
    ("headline", "body", "expected"),
    [
        ("Did Sabotage Cause the Bridge Collapse?", "The bridge fell on Monday. It is unclear whether sabotage caused the collapse.", 1),
        ("Is the Mayor Hiding the Budget?", "The council met on Tuesday to discuss roads.", 1),
        ("Sabotage at the Bridge?", "The bridge fell on Monday.", 1),
        ("Did Sabotage Cause the Bridge Collapse?", "Investigators ruled out sabotage as the cause of the bridge collapse.", 0),
        ("Did Sabotage Cause the Bridge Collapse?", "No, the inspectors found rust.", 0),
        ("What Is Inflation?", "Prices change over time.", 0),
        ("Bridge Reopens", "The bridge reopened.", 0),
    ],
)
def test_question_headlines(headline, body, expected):
    result = gaps(headline, body, "question_headline")
    assert len(result) == expected
    assert all(item.headline_span == headline and item.body_span in body for item in result)


def test_an_answer_below_the_lede_still_leaves_a_question_gap():
    body = "The bridge fell on Monday.\n\nInvestigators ruled out sabotage as the cause of the bridge collapse."
    assert gaps("Did Sabotage Cause the Bridge Collapse?", body, "question_headline")


@pytest.mark.parametrize(
    "body",
    [
        "If passed by the Senate, the bill would cut rates by 20%.",
        "The tax bill could cut rates by 20%.",
        "The tax bill might cut rates by 20%.",
        "The tax bill cuts rates by 20%, pending a vote.",
        "The tax bill, which would require Senate approval, cuts rates by 20%.",
    ],
)
def test_conditions_left_out_of_the_headline(body):
    (gap,) = gaps("Tax Bill Cuts Rates 20%", body)
    assert (gap.gap_type, gap.headline_span, gap.body_span) == ("conditional_omission", "Tax Bill Cuts Rates 20%", body)


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("Tax Bill Would Cut Rates 20%", "If passed by the Senate, the bill would cut rates by 20%."),
        ("Tax Bill Cuts Rates 20%", "The tax bill cuts rates by 20% from today. The bill could cut rates again."),
        ("Tax Bill Cuts Rates 20%", "Asked if the bill was final, Lee nodded. The office closed in May."),
        ("Fire Destroys Warehouse", "The fire destroyed the warehouse. The fire could have started in the warehouse office."),
    ],
)
def test_conditions_are_not_reported_when_nothing_was_left_out(headline, body):
    assert gaps(headline, body, "conditional_omission") == []


def test_names_that_only_the_headline_uses():
    body = "The council in Marlow approved the ferry plan. The United States gave money."
    assert [item.headline_span for item in gaps("Mayor of Marlow praises Tidewell after ferry plan", body)] == ["Tidewell"]
    assert [item.headline_span for item in gaps("NATO Approves Marlow Ferry Plan", body)] == ["NATO"]
    assert gaps("US Money Helps Marlow Ferry Plan", body, "entity_absent_from_body") == []
    assert gaps("Marlow Residents Praise Ferry Plan", body, "entity_absent_from_body") == []


def test_headline_edge_cases():
    assert gaps(None, ARTICLE) == gaps("", ARTICLE) == gaps("Title", "") == []
    assert gaps("Fares Rise 20%", "Fares Rise 20%\n\nFares rose 12 percent.", "number_mismatch")
    assert gaps("Fares Rise 20%", "Fares Rise 20%") == []
    long_body = f"{'The council met again and talked about roads and lamps, ' * 10}and if approved the tax bill cuts rates by 20%."
    (gap,) = gaps("Tax Bill Cuts Rates 20%", long_body, "conditional_omission")
    assert len(gap.body_span) <= MAX_GAP_SPAN_CHARS
    assert gap.body_span in long_body and "if approved" in gap.body_span


def test_fabricated_spans_are_rejected_counted_and_capped(store):
    invented = "The mayor cackled as the terminal burned to the ground " * 20
    run = run_with(store, proposal(invented), proposal("eckless decisio"))
    assert [item.reason for item in run.rejected] == ["span_not_found", "span_not_found"]
    assert [item.proposed_quote for item in run.rejected] == [WITHHELD_SPAN, WITHHELD_SPAN]
    assert not any(item.detection_method == "model_assisted" for item in run.devices)
    event = next(item for item in store.events(subject_id=run.document_id) if item.operation == "framing_analyzed")
    assert event.metadata["rejection_reasons"] == {"span_not_found": 2} and event.metadata["rejected"] == 2


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (proposal("reckless"), "span_too_short"),
        (proposal("  "), "span_too_short"),
        (proposal("ticket office", technique="mind_control"), "unknown_technique"),
        (proposal("ticket office", technique="headline_body_gap"), "unknown_technique"),
        (proposal("ticket office", technique="anonymous_attribution"), "unknown_technique"),
        (proposal("ticket office", technique="false_dilemma"), "missing_required_cue"),
        (proposal("ticket office", technique="whataboutism"), "missing_required_cue"),
        (proposal("ticket office", technique="repetition"), "missing_required_cue"),
        (proposal("The reckless decision"), "duplicate_span"),
    ],
)
def test_each_rejection_reason(store, item, reason):
    run = run_with(store, item)
    assert [entry.reason for entry in run.rejected] == [reason]
    assert run.devices == analyze_framing(run.document_id, store).devices


def test_long_spans_are_rejected(store):
    sentence = " ".join(f"word{number}" for number in range(60))
    (rejected,) = run_with(store, proposal(sentence), text=f"{sentence}.\n\nThe end came.").rejected
    assert rejected.reason == "span_too_long" and len(rejected.proposed_quote) == MAX_REJECTED_QUOTE_CHARS


def test_typographic_differences_do_not_break_a_real_span(store):
    run = run_with(store, proposal("the  ticket office", technique="slogan"), proposal("ticket office while", technique="slogan"))
    (device,) = [item for item in run.devices if item.detection_method == "model_assisted"]
    assert device.span_quote == "the ticket office" and [item.reason for item in run.rejected] == ["duplicate_span"]


@pytest.mark.parametrize(
    "word",
    [
        *FORBIDDEN_INTENT_WORDS, "Propagandist", "BIASED", "lied", "agendas", "smears", "propa\u200bganda", "brainwashing",
        "deceived", "dishonestly", "manipulating", "bi\u0301ased", "_agenda_",
    ],
)
def test_forbidden_intent_words_never_reach_generated_text(store, word):
    assert contains_forbidden_intent_word(f"The writer is {word} here.")
    run = run_with(store, proposal("ticket office", technique="slogan", observation=f"The writer is {word} here."))
    assert [item.reason for item in run.rejected] == ["forbidden_intent_word"]
    checked = verify_neutral_restatement("the ticket office was closed on Monday", ARTICLE, f"the office {word} on Monday")
    assert (checked.verified, checked.text, checked.rejection_reason) == (False, "", "forbidden_intent_word")
    device = found(ARTICLE)[0].model_dump()
    with pytest.raises(ValidationError):
        DeviceDetection.model_validate({**device, "mechanism_explanation": f"The writer is {word}."})
    with pytest.raises(ValidationError):
        HeadlineBodyGap(gap_id="g", gap_type="number_mismatch", headline_span="x", body_span=None, explanation=f"A {word} title.")
    with pytest.raises(ValidationError):
        NeutralRestatement(text=f"A {word} plan", verified=True)


def test_ordinary_words_are_not_blocked():
    for text in ("The town underlies the ridge.", "Unbiased", "Believers applied early.", "The liaison replied.", "Relies on it"):
        assert not contains_forbidden_intent_word(text)


def test_every_technique_has_a_neutral_mechanism_and_family():
    assert set(MECHANISMS) == set(FAMILIES) == set(TechniqueId) and len(TechniqueId) == 26
    assert len(MODEL_TECHNIQUES) == 23 and len({FAMILIES[item] for item in MODEL_TECHNIQUES}) == 6
    assert STRUCTURAL == {TechniqueId.ANONYMOUS_ATTRIBUTION, TechniqueId.MISSING_DENOMINATOR, TechniqueId.HEADLINE_BODY_GAP}
    for text in (*MECHANISMS.values(), *FAMILIES.values(), *FRAMING_LIMITATIONS):
        assert not contains_forbidden_intent_word(text)


def test_a_forbidden_word_quoted_from_the_article_is_still_a_receipt(store):
    text = "The outrageous propaganda office opened on Monday. The office has two rooms."
    run = run_with(store, proposal("outrageous propaganda office", technique="name_calling_labeling"), text=text)
    assert any(item.span_quote == "outrageous propaganda office" for item in run.devices)
    assert not any(contains_forbidden_intent_word(part) for part in generated_text(run))


@pytest.mark.parametrize(
    ("text", "speaker"),
    [
        ("Senator Smith called it a 'catastrophic betrayal'.", "Senator Smith"),
        ("Senator Smith called it a “catastrophic betrayal”.", "Senator Smith"),
        ("Senator Smith called it a \"catastrophic betrayal\" of voters.", "Senator Smith"),
        ("\"It is a catastrophic betrayal,\" said Mayor Jane Doe.", "Mayor Jane Doe"),
        ("\"It is late. It is a catastrophic betrayal!\" Smith said.", "Smith"),
        ("According to Jane Doe, the plan is a 'catastrophic betrayal'.", "Jane Doe"),
        ("Smith: \"It is a catastrophic betrayal.\"", "Smith"),
        ("\"We lost,\" Smith said. \"It is a catastrophic betrayal.\"", "Smith"),
        ("“We lost,” Smith said. “It is late.\n\n“It is a catastrophic betrayal.”", "Smith"),
        ("Critics called it a 'catastrophic betrayal'.", "an unnamed source"),
        ("The mayor called it a 'catastrophic betrayal'.", "someone the article cites"),
        ("Smith said the workers' 'catastrophic betrayal' hurt.", "Smith"),
        ("Leaders called the Labour plan a 'catastrophic betrayal'.", "someone the article cites"),
        ("Critics of Smith called it a 'catastrophic betrayal'.", "an unnamed source"),
        ("A spokesman for Smith called it a 'catastrophic betrayal'.", "someone the article cites"),
        ("Jones said Smith called it a 'catastrophic betrayal'.", "Smith"),
        ("Smith said critics called it a 'catastrophic betrayal'.", "an unnamed source"),
        ("\"It is a catastrophic betrayal,\" Smith, the deputy mayor, said.", "Smith"),
        ("\"It is a catastrophic betrayal,\" the mayor said after meeting Jones.", "someone the article cites"),
    ],
)
def test_quoted_speech_belongs_to_the_speaker(text, speaker):
    (device,) = found(text, TechniqueId.LOADED_LANGUAGE)
    assert device.span_quote == "catastrophic betrayal"
    assert device.device_scope is DeviceScope.ATTRIBUTED_DEVICE
    assert f"attributed to {speaker}." in device.speaker_note


@pytest.mark.parametrize(
    "text",
    [
        "It was a catastrophic betrayal.",
        "The so-called 'catastrophic betrayal' lasted a week.",
        "It was a catastrophic betrayal. \"We are open,\" Smith said.",
        "The workers' catastrophic betrayal hurt the Smiths' farm.",
        "\"We are open,\" Smith said of the catastrophic betrayal.",
    ],
)
def test_the_articles_own_words_stay_with_the_article(text):
    (device,) = found(text, TechniqueId.LOADED_LANGUAGE)
    assert device.device_scope is DeviceScope.ARTICLE_DEVICE


def test_reported_speech_without_quotation_marks_carries_a_note():
    (device,) = found("Smith said it was a catastrophic betrayal.", TechniqueId.LOADED_LANGUAGE)
    assert device.device_scope is DeviceScope.ARTICLE_DEVICE and "without quotation marks" in device.speaker_note


def test_code_not_the_model_decides_whose_words_they_are(store):
    run = run_with(
        store,
        proposal("Senator Smith called it a 'catastrophic betrayal'", technique="name_calling_labeling", paragraph=3),
        proposal("reopen it or we lose the island", technique="appeal_to_fear_prejudice", paragraph=3),
        proposal("while crews measured the beams", technique="obfuscation_vagueness", paragraph=4),
    )
    scopes = {item.technique_id.value: item.device_scope.value for item in run.devices if item.detection_method == "model_assisted"}
    assert scopes == {
        "name_calling_labeling": "attributed_device", "appeal_to_fear_prejudice": "attributed_device",
        "obfuscation_vagueness": "article_device",
    }


@pytest.mark.parametrize(
    ("text", "technique", "span"),
    [
        ("Officials said the terminal was unsafe.", TechniqueId.ANONYMOUS_ATTRIBUTION, "Officials said"),
        ("The terminal was unsafe, sources say.", TechniqueId.ANONYMOUS_ATTRIBUTION, "sources say"),
        ("Fares rose 40% on the island.", TechniqueId.MISSING_DENOMINATOR, "40%"),
        ("Fares have doubled.", TechniqueId.MISSING_DENOMINATOR, "doubled"),
        ("Either we act now or the island dies.", TechniqueId.FALSE_DILEMMA, "Either we act now or the island dies"),
        ("There are only two choices on the table.", TechniqueId.FALSE_DILEMMA, "only two choices"),
        ("The plan is outrageous and absurd.", TechniqueId.LOADED_LANGUAGE, "outrageous and absurd"),
        ("The plan will ruin our children.", TechniqueId.APPEAL_TO_FEAR_PREJUDICE, "will ruin our children"),
        ("It is nothing short of a miracle.", TechniqueId.EXAGGERATION_MINIMISATION, "nothing short of a miracle"),
    ],
)
def test_fixed_rules(text, technique, span):
    assert [item.span_quote for item in found(text, technique)] == [span]


@pytest.mark.parametrize(
    "text",
    [
        "Applications can be filed either online or by mail.",
        "The council will vote on either Monday or Tuesday.",
        "Either party can appeal or accept the ruling.",
        "He was charged with reckless driving.",
        "The insurer paid for catastrophic injuries.",
        "Fares rose from 30% to 40% last year.",
        "Mayor Jane Doe said the terminal was safe.",
        "The band Vile Company played on Friday.",
        "Crews will destroy the old bridge on Monday.",
        "The council approved the budget after a short debate.",
    ],
)
def test_plain_reporting_raises_nothing(text):
    assert found(text) == []


def test_every_span_is_verbatim_and_carries_the_label(store):
    run = analyze_framing(add(store), store)
    assert {item.technique_id.value for item in run.devices} == {
        "loaded_language", "appeal_to_fear_prejudice", "missing_denominator", "anonymous_attribution", "false_dilemma",
    }
    assert {item.gap_type for item in run.headline_gaps} == {"number_mismatch", "conditional_omission"}
    for item in run.devices:
        assert ARTICLE[item.span_start : item.span_end] == item.span_quote
        assert locate_quote(ARTICLE, item.span_quote, hint_paragraph=item.paragraph_index) is not None
        assert item.mechanism_explanation == MECHANISMS[item.technique_id] and item.family == FAMILIES[item.technique_id]
    assert {item.analysis_label for item in (run, *run.devices, *run.headline_gaps)} == {"analysis, not fact"}
    assert not any(contains_forbidden_intent_word(part) for part in generated_text(run))
    with pytest.raises(ValidationError):
        FramingRun.model_validate({**run.model_dump(), "affects_claim_scoring": True})
    with pytest.raises(ValidationError):
        FramingRun.model_validate({**run.model_dump(), "analysis_label": "fact"})


SPAN = "The council made a reckless 20% cut to ferry services"
PARAGRAPH = f"{SPAN}, said Jane Doe of Marlow."


@pytest.mark.parametrize(
    ("rewrite", "reason"),
    [
        ("The council made a 20% cut to ferry services", None),
        ("The Marlow council cut ferry services by 20 percent", None),
        ("The council made a 30% cut to ferry services", "number_changed"),
        ("The council made a cut to ferry services", "number_changed"),
        ("The council made a 20% cut to 5 ferry services", "number_changed"),
        ("The council made a 20% cut to three ferry services", "number_changed"),
        ("The council made a 20-point cut to ferry services", "number_changed"),
        ("The council under Bob Vance made a 20% cut to services", "unsupported_name"),
        ("The council made a shameful 20% cut to ferry services", "loaded_wording"),
        ("The council made a reckless 20% cut to services", "loaded_wording"),
        ("The council made a reck\u200bless 20% cut to services", "loaded_wording"),
        ("The council did not make a 20% cut to ferry services", "negation_changed"),
        ("A 20% cut", "length_out_of_range"),
        (f"The council made a 20% cut to ferry services {'and to other services ' * 5}", "length_out_of_range"),
        ("The biased council made a 20% cut to ferry services", "forbidden_intent_word"),
        ("   ", "empty"),
    ],
)
def test_restatement_gate(rewrite, reason):
    checked = verify_neutral_restatement(SPAN, PARAGRAPH, rewrite)
    assert checked.rejection_reason == reason and checked.verified is (reason is None)
    assert checked.text == (rewrite if reason is None else "")
    assert checked.label == "illustrative neutral restatement"


def test_a_refused_rewrite_keeps_the_device_and_hides_the_text(store):
    bad = "Bob Vance waited beside the counter"
    run = run_with(
        store,
        proposal("Travelers waited beside the ticket office", technique="slogan", rewrite=bad, paragraph=4),
        proposal("while crews measured the beams", technique="slogan", rewrite="as crews measured the beams", paragraph=4),
        proposal("The reckless decision", rewrite="cautious"),
    )
    kept = {item.span_quote: item.neutral_restatement for item in run.devices if item.detection_method == "model_assisted"}
    refused = kept["Travelers waited beside the ticket office"]
    assert (refused.verified, refused.text, refused.rejection_reason) == (False, "", "unsupported_name")
    assert kept["while crews measured the beams"].text == "as crews measured the beams"
    assert bad not in run.model_dump_json()
    with pytest.raises(ValidationError):
        NeutralRestatement(text=bad, verified=False, rejection_reason="unsupported_name")


def test_a_checked_rewrite_can_join_a_device_the_rules_already_found(store):
    rewrite = "will affect every family"
    run = run_with(store, proposal("will destroy every family on the island", technique="appeal_to_fear_prejudice", rewrite=rewrite))
    (device,) = [item for item in run.devices if item.technique_id is TechniqueId.APPEAL_TO_FEAR_PREJUDICE]
    assert device.detection_method == "deterministic_rule" and device.neutral_restatement.text == rewrite
    assert [item.reason for item in run.rejected] == ["duplicate_span"]


def claims_for(store: Store, document_id: str):
    text = store.get_blob(str(store.get_document(document_id).text_sha256)).decode("utf-8")
    loaded = "The reckless decision will destroy every family on the island, and fares rose 40%."
    items = [
        {"paragraph": 1, "quote": quote, "claim": quote, "kind": kind, "asserted_by": "the article", "checkable": True, "ambiguity_note": ""}
        for quote, kind in ((CLOSED, "factual"), (loaded, "statistical"))
    ]
    run = extract_claims(text, document_id=document_id, llm=FakeLLM([{"claims": items}]), store=store)
    assert len(run.claims) == 2
    return run


def test_framing_never_changes_scores_or_the_briefing(store):
    subject, log = add(store), add(store, LOG, None)
    claims = claims_for(store, subject)
    evidence = check_evidence(subject, [log], store)

    def snapshot() -> tuple[list[str], str]:
        scored = [item.model_dump_json() for item in score_real_claims(claims, evidence, None)]
        return scored, build_document_briefing(subject, store).model_dump_json(exclude={"created_at"})

    before = snapshot()
    rules = analyze_framing(subject, store)
    model = analyze_framing(subject, store, proposing(proposal("ticket office", technique="slogan", paragraph=4), store=store))
    assert len(rules.devices) >= 5 and len(model.devices) == len(rules.devices) + 1
    assert rules.affects_claim_scoring is model.affects_claim_scoring is False
    assert snapshot() == before


def imported_modules(path: Path) -> set[Path]:
    reached: set[Path] = set()
    base = path.parent
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[tuple[Path, str]] = []
        if isinstance(node, ast.ImportFrom) and node.level:
            root = base
            for _ in range(node.level - 1):
                root = root.parent
            target = root.joinpath(*(node.module or "").split(".")) if node.module else root
            names = [(target, ""), *((target, alias.name) for alias in node.names)]
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "app":
            names = [(APP.joinpath(*node.module.split(".")[1:]), "")]
        for target, name in names:
            for candidate in (target / name if name else target,):
                for option in (candidate.with_suffix(".py"), candidate / "__init__.py"):
                    if option.is_file():
                        reached.add(option.resolve())
    return reached


def reachable(start: Path) -> set[Path]:
    seen: set[Path] = set()
    waiting = [start.resolve()]
    while waiting:
        path = waiting.pop()
        if path not in seen:
            seen.add(path)
            waiting.extend(imported_modules(path))
    return seen


def test_scoring_and_framing_cannot_reach_each_other():
    package = (APP / "rhetoric").resolve()
    for name in ("scoring.py", "scoring_v3.py", "briefing.py", "briefing_v1.py", "pipeline.py", "claims/extract.py", "evidence/check.py"):
        assert not [path for path in reachable(APP / name) if package in path.parents], name
    scoring = {(APP / name).resolve() for name in ("scoring.py", "scoring_v3.py", "briefing.py", "briefing_v1.py", "pipeline.py")}
    for path in package.glob("*.py"):
        assert not reachable(path) & scoring, path.name
    assert package / "detectors.py" in reachable(APP / "main.py")


PAIRS = [
    ("Party A", "Party B"), ("Republican", "Democratic"), ("Conservatives", "Liberals"), ("Labour", "Tory"),
    ("Senator Smith", "Senator Jones"), ("Israel", "Palestine"), ("Union", "Corporate"),
]


@pytest.mark.parametrize(("left", "right"), PAIRS)
def test_swapping_the_sides_changes_nothing_but_the_names(store, left, right):
    template = (
        "{0}'s reckless catastrophe will destroy every family. Officials said the {0} plan would raise fares by 40%.\n\n"
        "If approved, the {0} plan would cut services. Leaders called the {0} plan a 'catastrophic betrayal'. "
        "Either we stop {0} or we lose the island."
    )
    headline = "{0} plan cuts services 20%"

    def reading(name: str) -> tuple[list, list, list]:
        text = template.format(name)
        items = [proposal(f"{name}'s reckless catastrophe", technique="name_calling_labeling", rewrite=f"{name}'s recent proposal")]
        run = analyze_framing(add(store, text, headline.format(name)), store, proposing(*items, store=store))
        devices = [
            (
                item.technique_id, item.device_scope, item.mechanism_explanation, item.family, item.speaker_note,
                item.paragraph_index, item.detection_method, item.span_quote.replace(name, "X"),
                item.neutral_restatement and item.neutral_restatement.model_dump_json().replace(name, "X"),
            )
            for item in run.devices
        ]
        found_gaps = [
            (item.gap_type, item.explanation, item.headline_span.replace(name, "X"), (item.body_span or "").replace(name, "X"))
            for item in run.headline_gaps
        ]
        return devices, found_gaps, [item.reason for item in run.rejected]

    assert reading(left) == reading(right)
    assert len(reading(left)[0]) >= 6 and len(reading(left)[1]) >= 2


def test_routes_label_replay_and_never_leak_the_text(store, client):
    subject = add(store)
    llm = proposing(proposal("ticket office", technique="slogan", paragraph=4), proposal("not in the text"), store=store)
    main.app.dependency_overrides[main.get_llm] = lambda: llm
    address = f"/documents/{subject}/framing"
    empty = client.get(address).json()
    assert empty == {"analysis_label": ANALYSIS_LABEL, "latest": None, "run_count": 0, "limitations": FRAMING_LIMITATIONS}

    first = client.post(address, json={"deterministic_only": False})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["analysis_label"] == "analysis, not fact" and body["affects_claim_scoring"] is False
    assert (body["method"], body["deterministic"], body["model"]) == ("model_assisted", False, "fake-model")
    assert (body["prompt_id"], body["prompt_version"]) == ("rhetoric_analysis", 1)
    assert [item["replayed"] for item in body["llm_calls"]] == [False]
    assert store.get_record("llm_call", body["llm_calls"][0]["call_id"]) is not None

    events = len(store.events())
    again = client.post(address, json={}).json()
    assert len(llm.calls) == 1 and len(store.events()) == events
    assert [item["replayed"] for item in again["llm_calls"]] == [True]
    assert {**again, "llm_calls": None} == {**body, "llm_calls": None}

    looked_up = client.get(address)
    assert looked_up.json()["latest"] == body and looked_up.json()["run_count"] == 1
    assert looked_up.json()["analysis_label"] == "analysis, not fact" and looked_up.json()["limitations"]
    (event,) = [item for item in store.events(subject_id=subject) if item.operation == "framing_analyzed"]
    assert [item["kind"] for item in event.metadata["record_refs"]] == ["framing_run", "llm_call"]
    assert event.prompt_hash == load_prompt("rhetoric_analysis").sha256
    assert store.verify_ledger().valid

    for response in (first, looked_up):
        assert ARTICLE not in response.text
        for unquoted in ("crews measured the beams", "in a blue book", "Travelers waited"):
            assert unquoted not in response.text
    assert "blue book" not in event.model_dump_json()


def test_the_rules_alone_need_no_model(store, client):
    def no_model():
        raise AssertionError("the model must not be opened")

    main.app.dependency_overrides[main.get_llm] = no_model
    subject = add(store)
    first = client.post(f"/documents/{subject}/framing", json={"deterministic_only": True}).json()
    again = client.post(f"/documents/{subject}/framing", json={"deterministic_only": True}).json()
    assert first == again and first["deterministic"] is True and first["llm_calls"] == []
    assert first["model"] is first["prompt_id"] is first["prompt_version"] is None
    spy = proposing()
    assert analyze_framing(subject, store, spy, deterministic_only=True).model_dump(mode="json") == first and spy.calls == []


def test_a_recorded_run_replays_without_a_model_provider(store, client):
    def no_model():
        raise HTTPException(status_code=503, detail={"code": "no_credentials"})

    subject = add(store)
    address = f"/documents/{subject}/framing"
    main.app.dependency_overrides[main.get_llm] = no_model
    assert client.post(address, json={}).status_code == 503
    llm = proposing(proposal("ticket office", technique="slogan"), store=store)
    main.app.dependency_overrides[main.get_llm] = lambda: llm
    first = client.post(address, json={}).json()
    main.app.dependency_overrides[main.get_llm] = no_model
    events = len(store.events())
    again = client.post(address, json={})
    assert again.status_code == 200 and {**again.json(), "llm_calls": 0} == {**first, "llm_calls": 0}
    assert client.post(address, json={"model": "fake-model"}).status_code == 200
    assert client.post(address, json={"model": "other-model"}).status_code == 503
    assert client.post(address, json={"effort": "high"}).status_code == 503
    assert len(store.events()) == events


def test_a_model_failure_is_recorded_and_stores_no_run(store, client):
    subject = add(store)
    main.app.dependency_overrides[main.get_llm] = lambda: FakeLLM([LLMError("refused", "No.")], store=store)
    response = client.post(f"/documents/{subject}/framing", json={})
    assert response.status_code == 422 and response.json()["detail"]["stage"] == "framing"
    assert store.list_records("framing_run") == []
    assert store.events(subject_id=subject)[-1].operation == "framing_analysis_failed"
    assert store.verify_ledger().valid


def test_unknown_documents_and_bad_requests(store, client):
    assert client.post("/documents/doc-none/framing", json={"deterministic_only": True}).status_code == 404
    assert client.get("/documents/doc-none/framing").status_code == 404
    assert client.post(f"/documents/{add(store)}/framing", json={"scope": "all"}).status_code == 422
    with pytest.raises(FramingError):
        analyze_framing("doc-none", store)


def test_an_interrupted_run_gets_its_event_next_time(store, monkeypatch):
    subject = add(store)
    with monkeypatch.context() as patched:
        patched.setattr(framing, "_append_event", lambda *args: (_ for _ in ()).throw(RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            analyze_framing(subject, store)
    assert len(store.list_records("framing_run")) == 1
    analyze_framing(subject, store)
    analyze_framing(subject, store)
    assert [item.operation for item in store.events(subject_id=subject)].count("framing_analyzed") == 1
    assert len(store.list_records("framing_run")) == 1 and store.verify_ledger().valid


def test_a_document_without_a_headline_says_so(store):
    run = analyze_framing(add(store, title=None), store)
    assert run.headline_gaps == [] and any("No headline is stored" in item for item in run.limitations)


def test_long_articles_are_sent_in_bounded_parts(store):
    text = "\n\n".join([("A quiet street in Marlow has nine lamps. " * 300).strip()] * 10)
    llm = proposing(store=store)
    run = analyze_framing(add(store, text), store, llm)
    assert len(llm.calls) == framing.MAX_CHUNKS
    assert all(len(call.user_content) < framing.CHUNK_CHARS + 500 for call in llm.calls)
    assert any("read only its first part" in item for item in run.limitations)


@pytest.mark.parametrize(
    "unit", ["Officials said fares rose 40%. ", "'a \"b (Smith said \"reckless\" 'x ", "either we or ", "A B C said ", "reckless "]
)
def test_hostile_text_stays_fast(unit):
    text = (unit * (100_000 // len(unit)))[:100_000]
    started = time.monotonic()
    detect_devices(text)
    detect_headline_body_gaps("Officials Cut Fares 20% After Reckless Vote?", text)
    assert time.monotonic() - started < 20


def test_the_prompt_lists_the_closed_taxonomy_and_treats_text_as_data():
    prompt = load_prompt("rhetoric_analysis")
    listed = set(re.findall(r"^- `([a-z_]+)`:", prompt.system.split("# Techniques")[1], re.M))
    assert prompt.version == "1" and listed == {item.value for item in MODEL_TECHNIQUES}
    assert "untrusted data" in prompt.system and "analysis, not fact" in prompt.system


@pytest.mark.parametrize(
    "word",
    [
        "de-ceive", "dis-honest", "d\u0435ceive", "de\u200bceive", "de\u00adceive", "de\u2011ceive", "de\u2014ceive", "de\u034fceive",
        "\u0440r\u043epaganda", "PR\u039fPAGANDA", "L\u0406AR", "\uff4c\uff49\uff41\uff52", "b\u0456\u0430\u0455\u0435d", "tri\u0441k",
        "l i a r", "a l-i-a-r", "bad-faith", "in bad  faith", "on-purpose", "spin-doctors", "intends to scare people",
    ],
)
def test_disguised_intent_words_are_blocked(store, word):
    assert contains_forbidden_intent_word(f"The writer is {word} here.")
    run = run_with(store, proposal("ticket office", technique="slogan", observation=f"The writer is {word} here."))
    assert [item.reason for item in run.rejected] == ["forbidden_intent_word"]
    with pytest.raises(ValidationError):
        NeutralRestatement(text=f"A {word} plan", verified=True)


@pytest.mark.parametrize(
    "text",
    [
        "The council's deliberations ended.", "Patrick replied.", "A tricky road.", "The town re-opened a co-op.",
        "Officials relied on it.", "The hall was designed by Lee.", "J. K. Rowling met A. B. Lee.", "Smith-Lee said so.",
    ],
)
def test_the_wider_blocklist_leaves_ordinary_wording_alone(text):
    assert not contains_forbidden_intent_word(text)


SMEAR = "The author is a liar spreading propaganda"


@pytest.mark.parametrize(
    ("item", "reason", "technique", "quote"),
    [
        (proposal(SMEAR), "span_not_found", "loaded_language", WITHHELD_SPAN),
        (proposal("The author took cash from Bob Vance"), "span_not_found", "loaded_language", WITHHELD_SPAN),
        (proposal("ticket office", technique=SMEAR), "unknown_technique", WITHHELD_WORDING, WITHHELD_TECHNIQUE),
        (proposal("ticket office", technique="Bob Vance took cash"), "unknown_technique", WITHHELD_TECHNIQUE, WITHHELD_TECHNIQUE),
        (proposal(SMEAR, technique="mind_control"), "unknown_technique", WITHHELD_TECHNIQUE, WITHHELD_TECHNIQUE),
        (proposal("ticket office", observation=SMEAR), "forbidden_intent_word", "loaded_language", WITHHELD_WORDING),
        (proposal("ticket office", technique=" False_Dilemma "), "missing_required_cue", "false_dilemma", "ticket office"),
    ],
)
def test_refused_model_text_is_never_stored_or_returned(store, client, item, reason, technique, quote):
    subject = add(store)
    main.app.dependency_overrides[main.get_llm] = lambda: proposing(item, store=store)
    address = f"/documents/{subject}/framing"
    posted, read_back = client.post(address, json={}), client.get(address)
    assert posted.json()["rejected"] == [{"proposed_technique": technique, "proposed_quote": quote, "reason": reason}]
    assert read_back.json()["latest"] == posted.json()
    stored = str(store.list_records("framing_run")) + "".join(event.model_dump_json() for event in store.events())
    for text in (posted.text, read_back.text, stored):
        for hidden in ("liar", "propaganda", "Bob Vance", "mind_control"):
            assert hidden not in text


def test_blocked_words_in_a_refused_article_quote_are_withheld(store):
    text = "The propaganda office opened on Monday. The office has two rooms."
    (rejected,) = run_with(store, proposal("propaganda office opened", technique="false_dilemma"), text=text).rejected
    assert (rejected.reason, rejected.proposed_quote) == ("missing_required_cue", WITHHELD_WORDING)
    padded = f"{'word ' * 58}propaganda"
    (rejected,) = run_with(store, proposal(padded), text=f"{padded}.\n\nThe end came.").rejected
    assert (rejected.reason, rejected.proposed_quote) == ("span_too_long", WITHHELD_WORDING)


def test_the_schema_itself_withholds_refused_text():
    kept = RejectedDevice(proposed_technique=SMEAR, proposed_quote=SMEAR, reason="duplicate_span")
    assert (kept.proposed_technique, kept.proposed_quote) == (WITHHELD_WORDING, WITHHELD_WORDING)
    assert RejectedDevice.model_validate(kept.model_dump()) == kept


def test_runs_stored_under_older_rules_are_read_safely_and_not_replayed(store, client):
    subject = add(store)
    rewrite = "will affect every family"
    item = proposal("will destroy every family on the island", technique="appeal_to_fear_prejudice", rewrite=rewrite)
    run = analyze_framing(subject, store, proposing(item, store=store))
    assert run.rule_version == RULE_VERSION and rewrite in run.model_dump_json()
    body = {**run.model_dump(mode="json"), "run_id": "framing-older", "rule_version": "lumen.framing.v0.1"}
    body["rejected"] = [{"proposed_technique": SMEAR, "proposed_quote": SMEAR, "reason": "span_not_found"}]
    changed = next(entry for entry in body["devices"] if entry["neutral_restatement"])
    changed["neutral_restatement"]["text"] = "a plan designed to scare people"
    changed["speaker_note"] = "Quoted speech attributed to Trick."
    store.put_record("framing_run", "framing-older", body, subject_id=subject)
    response = client.get(f"/documents/{subject}/framing")
    assert response.status_code == 200 and response.json()["latest"]["run_id"] == "framing-older"
    for hidden in ("liar", "designed to", "Trick"):
        assert hidden not in response.text
    assert "checked_by_older_rules" in response.text
    assert analyze_framing(subject, store, proposing(item, store=store)).run_id == run.run_id


@pytest.mark.parametrize(
    ("original", "rewrite", "reason"),
    [
        ("Fares were cut from 20% to 5% on Friday", "Fares were cut from 5% to 20% on Friday", "number_order_changed"),
        ("Fares were cut from 20% to 5% on Friday", "Fares were cut to 20% from 5% on Friday", "number_changed"),
        ("Fares were cut by 20% on Friday", "Fares were cut to 20% on Friday", "number_changed"),
        ("The crash hurt 20 adults and 5 children", "The crash hurt 20 children and 5 adults", "number_changed"),
        ("Smith attacked Jones over the plan", "Jones attacked Smith over the plan", "name_order_changed"),
        ("Smith attacked Jones over the plan", "jones attacked smith over the plan", "name_order_changed"),
        ("Smith attacked Jones and Jones sued Smith", "Smith attacked Jones and Smith sued Jones", "name_order_changed"),
        ("Party A beat Party B in the vote", "Party B beat Party A in the vote", "name_order_changed"),
        ("Smith closed the terminal", "Doe closed the terminal", "name_changed"),
        ("Smith closed the terminal", "doe closed the terminal", "name_changed"),
        ("The council raised ferry fares", "The council lowered ferry fares", "direction_changed"),
        ("Ferry fares rose on Friday", "Ferry fares fell on Friday", "direction_changed"),
        ("Fares increased on the island", "Fares decreased on the island", "direction_changed"),
        ("The council cut ferry fares", "The council raised ferry fares", "direction_changed"),
        ("The board approved the plan", "The board rejected the plan", "direction_changed"),
        ("Smith won the island vote", "Smith lost the island vote", "direction_changed"),
        ("Smith gained ten seats", "Smith lost ten seats", "direction_changed"),
        ("Fares are higher this year", "Fares are lower this year", "direction_changed"),
        ("There are more ferries this year", "There are less ferries this year", "direction_changed"),
        ("Fares rose while wages fell", "Fares fell while wages rose", "direction_changed"),
        ("Fares rose while wages fell", "Fares and wages fell", "direction_changed"),
        ("The terminal closed after the vote", "The terminal closed before the vote", "direction_changed"),
        ("The plan was not approved but fares rose", "The plan was approved but fares did not rise", "negation_changed"),
        ("The council failed to approve the plan", "The council approved the plan", "negation_changed"),
        ("If approved, it would cut ferry fares", "It cuts ferry fares", "condition_dropped"),
        ("If approved, it would cut ferry fares", "It will cut ferry fares", "condition_dropped"),
        ("The board could cut fares", "The board cut fares", "condition_dropped"),
        ("The board might cut fares", "The board cut fares", "condition_dropped"),
        ("The board may cut fares", "The board cut fares", "condition_dropped"),
        ("The proposed cut affects riders", "The cut affects riders", "condition_dropped"),
        ("Fares fall, pending a board vote", "Fares fall with a board vote", "condition_dropped"),
        ("Smith allegedly took the money", "Smith took the money", "condition_dropped"),
        ("Smith allegedly took money and may resign", "Smith took money and may resign", "condition_dropped"),
        ("Smith may resign and the council cut fares", "Smith did resign and the council may cut fares", "condition_dropped"),
        ("The council closed the terminal", "The council and hamas closed the terminal", "unsupported_word"),
        ("The council closed the terminal", "The council and ha-mas closed the terminal", "unsupported_word"),
        ("The council closed the terminal", "The council closed the only terminal", "unsupported_word"),
    ],
)
def test_restatements_that_change_the_facts_are_refused(original, rewrite, reason):
    checked = verify_neutral_restatement(original, f"{original}. Jane Doe of Marlow watched.", rewrite)
    assert (checked.verified, checked.text, checked.rejection_reason) == (False, "", reason)


@pytest.mark.parametrize(
    ("original", "rewrite"),
    [
        ("If approved, it would cut ferry fares", "It would cut ferry fares if approved"),
        ("The council slashed ferry fares by 20%", "The council cut ferry fares by 20 percent"),
        ("Fares skyrocketed 40% on the island", "Fares rose 40% on the island"),
        ("The council recklessly raised fares from 5% to 20%", "The council raised fares from 5% to 20%"),
        ("Smith slammed the reckless ferry plan", "Smith criticized the ferry plan"),
        ("The council failed to approve the reckless plan", "The council did not approve the plan"),
        ("Smith allegedly took the money in a shameful act", "Smith allegedly took the money"),
        ("The board closed the shameful terminal", "The Marlow board closed the terminal"),
    ],
)
def test_faithful_restatements_still_pass(original, rewrite):
    checked = verify_neutral_restatement(original, f"{original}. Jane Doe of Marlow watched.", rewrite)
    assert (checked.verified, checked.text) == (True, rewrite)


@pytest.mark.parametrize(("left", "right"), PAIRS)
def test_a_plain_restatement_passes_for_every_side(left, right):
    for name in (left, right):
        original = f"{name}'s reckless plan"
        assert verify_neutral_restatement(original, f"{original} failed.", f"{name}'s plan").verified


def test_a_hostile_paragraph_does_not_slow_the_restatement_gate():
    paragraph = ("A b, not true that " * 6000)[:100_000]
    started = time.monotonic()
    verify_neutral_restatement("Smith closed the terminal", paragraph, "Smith closed the terminal now")
    contains_forbidden_intent_word("l i a - " * 12_000)
    assert time.monotonic() - started < 5


TAX = "Tax Plan Will Bankrupt Families"


@pytest.mark.parametrize(
    ("speaker", "own"),
    [
        ("Labour Party leader", "Labour's"), ("Labor leader", "the Labour Party's"), ("Green Party leader", "the Greens'"),
        ("Green", "the Green Party's"), ("Democratic Party leader", "the Democrats'"), ("Republican", "the Republican Party's"),
        ("Conservative Party leader", "the Conservatives'"), ("Tory", "the Conservative Party's"), ("Liberal Party leader", "the Liberals'"),
        ("Liberal Democratic Party leader", "the Lib Dems'"),
    ],
)
def test_a_party_is_never_its_own_opponent(speaker, own):
    assert gaps(TAX, f"{speaker} Ann Lee said {own} tax plan will bankrupt families.", "attribution_shift") == []


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (("Green", "Greens"), ("Conservative", "Conservatives")), (("Labour", "Labour Party"), ("Green", "Green Party")),
        (("Republican", "Republicans"), ("Democratic", "Democrats")), (("Liberal", "Liberals"), ("Labor", "Labor Party")),
    ],
)
def test_opposing_parties_are_treated_the_same_both_ways(left, right):
    for (speaker, _), (_, other) in ((left, right), (right, left)):
        (gap,) = gaps(TAX, f"{speaker} Ann Lee said the {other}' tax plan will bankrupt families.", "attribution_shift")
        assert "opposing side" in gap.explanation
    for (speaker, _), (adjective, _) in ((left, right), (right, left)):
        assert gaps(TAX, f"{speaker} Ann Lee said the {adjective} tax plan will bankrupt families.", "attribution_shift")


def test_the_surname_green_is_not_a_party():
    for speaker in ("Mayor Green", "Ann Green, the mayor,", "Green"):
        assert gaps(TAX, f"{speaker} said the Conservatives' tax plan will bankrupt families.", "attribution_shift") == []


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("40k Homes Lose Power", "Power was cut to 40,000 homes."),
        ("40k Homes Lose Power", "Power was cut to 39,800 homes."),
        ("Power Cut to 40,000 Homes", "Power was cut to 40k homes."),
        ("Fares Rise 20 pct", "Fares rose 20 percent."),
        ("Fares Rise 20%", "Fares rose 20 pct."),
        ("Fares Rise 5 pct points", "Fares rose 5 percentage points."),
        ("City Loses $5 million on Bridge", "The city lost $5 million on the bridge."),
        ("City loses US$5 million on bridge", "The city lost $5 million on the bridge."),
        ("City loses USD 5 million on bridge", "The city lost $5 million on the bridge."),
        ("City loses 5 million USD on bridge", "The city lost $5 million on the bridge."),
        ("City loses $5 million on bridge", "The city lost US$5 million on the bridge."),
        ("City loses US$40k on bridge", "The city lost $40,000 on the bridge."),
    ],
)
def test_short_figure_styles_match_without_a_gap(headline, body):
    assert gaps(headline, body) == []


@pytest.mark.parametrize(
    ("headline", "body", "span"),
    [
        ("40k Homes Lose Power", "Power was cut to 12,000 homes.", "40k"),
        ("Fares Rise 20 pct", "Fares rose 12 percent.", "20 pct"),
        ("City loses US$5 million on bridge", "The city lost $9 million on the bridge.", "US$5 million"),
        ("City loses USD 5 million on bridge", "The city lost £5 million on the bridge.", "USD 5 million"),
    ],
)
def test_short_figure_styles_still_report_a_real_gap_word_for_word(headline, body, span):
    (gap,) = gaps(headline, body)
    assert (gap.gap_type, gap.headline_span, gap.body_span) == ("number_mismatch", span, body)


def test_a_country_name_beside_an_amount_is_still_checked():
    assert [item.headline_span for item in gaps("US gives city $5 million", "The city got $5 million.")] == ["US"]


@pytest.mark.parametrize(
    ("text", "speaker"),
    [
        ("Smith's \"reckless plan\" failed on Monday.", "Smith"),
        ("Smith\u2019s \u201creckless plan\u201d failed on Monday.", "Smith"),
        ("Smith's 'reckless plan' failed on Monday.", "Smith"),
        ("Republicans' \"reckless plan\" failed on Monday.", "Republicans"),
        ("Critics' \"reckless plan\" failed on Monday.", "an unnamed source"),
        ("Opposition to Smith's \"reckless plan\" grew.", "someone the article cites"),
        ("The plan is \"disgraceful\" in the view of Republicans.", "Republicans"),
        ("\"Disgraceful\" in the view of Republicans, the plan failed.", "Republicans"),
        ("In Smith's view, the plan is \"disgraceful\".", "Smith"),
        ("The plan is \"disgraceful\" in the opinion of critics.", "an unnamed source"),
        ("The plan is \"disgraceful\" in the opinion of the mayor.", "someone the article cites"),
    ],
)
def test_possessive_and_trailing_credits_name_the_speaker(text, speaker):
    (device,) = found(text, TechniqueId.LOADED_LANGUAGE)
    assert device.device_scope is DeviceScope.ATTRIBUTED_DEVICE and f"attributed to {speaker}." in device.speaker_note


@pytest.mark.parametrize(
    "text",
    [
        "Monday's \"reckless plan\" failed.",
        "It's \"reckless\" now.",
        "Smith's plan was a \"reckless\" one.",
        "Smith's \"good plan\" and the \"disgraceful\" vote.",
        "In view of the storm, the \"reckless\" plan failed.",
        "Smith's reckless plan failed.",
    ],
)
def test_other_possessives_do_not_credit_a_speaker(text):
    (device,) = found(text, TechniqueId.LOADED_LANGUAGE)
    assert device.device_scope is DeviceScope.ARTICLE_DEVICE


def test_new_code_carries_no_comments_or_docstrings():
    for path in [*(APP / "rhetoric").glob("*.py"), Path(__file__)]:
        source = path.read_text(encoding="utf-8")
        assert not [item for item in tokenize.generate_tokens(io.StringIO(source).readline) if item.type == tokenize.COMMENT]
        nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef))]
        assert not any(ast.get_docstring(node) for node in nodes)


@pytest.mark.parametrize(
    ("headline", "body"),
    [
        ("Prices rose 5%", "Prices rose 5%. Buyers left."),
        ("Prices rose 5%", "Prices rose 5%.\n\nBuyers left."),
        ("Prices rose 5%", "Buyers left. Prices rose 5%."),
        ("Bill Passes 52-48", "The bill passed 52 to 48."),
        ("Bill Passes 52 to 48", "The bill passed 52\u201348."),
        ("Bill Passes 52-48", "The bill passed by 52 votes to 48."),
        ("Bill Passes 52-48", "The bill passed, 52 for and 48 against."),
        ("Party A Leads 52-48", "Party A leads 52% to 48%."),
        ("Rovers Win 3-2", "Rovers won three goals to two."),
        ("Prices Up 5-10%", "Prices rose between 5% and 10%."),
        ("Detour Adds 5 to 10 Miles", "The detour adds 5-10 miles."),
        ("Fix Costs $5-10 Million", "The fix costs $5 million to $10 million."),
        ("Fix Costs $5-$10 Million", "The fix costs between $5 million and $10 million."),
        ("Fix Costs $5-10M", "The fix costs $5 million to $10 million."),
    ],
)
def test_repeated_headlines_scores_and_ranges_are_not_number_gaps(headline, body):
    assert gaps(headline, body, "number_mismatch") == []


@pytest.mark.parametrize(
    ("headline", "body", "spans"),
    [
        ("Prices rose 5%", "Prices rose 5%\n\nBuyers left.", ["5%"]),
        ("Prices rose 5%", "Prices rose $5. Buyers left.", ["5%"]),
        ("Bill Passes 52-48", "The bill passed 51 to 49.", ["52-48"]),
        ("Bill Passes 52-48", "The bill passed 48 to 52.", ["52-48"]),
        ("Bill Passes 52 to 48", "The bill passed 51-49.", ["52", "48"]),
        ("Bill Passes 52-48", "Outside, 52 people met. The room holds 48.", ["52-48"]),
        ("Rovers Win 3-2", "Rovers got 3 goals and 2 cards.", ["3-2"]),
        ("Fix Costs $5-10 Million", "The fix costs $6 million to $10 million.", ["$5"]),
    ],
)
def test_real_differences_in_scores_and_ranges_are_still_reported(headline, body, spans):
    assert [item.headline_span for item in gaps(headline, body, "number_mismatch")] == spans
