from __future__ import annotations

import hashlib
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

import app.claims.extract as extract_module
from app.claims import EXTRACTION_LIMITATIONS, extract_claims
from app.audit import canonical_json
from app.claims.extract import (
    ATTRIBUTION_WARNING,
    MAX_QUOTE_WORDS,
    MAX_REJECTED_CHARS,
    SPEAKER_CONFLICT_WARNING,
    UNCONFIRMED_SPEAKER,
    UNNAMED_SPEAKER,
    ClaimProposals,
    ProposedClaim,
    ProposedKind,
    compute_run_id,
    is_about_future,
    is_attributed,
    normalized_quote_count,
    reads_as_reported_speech,
)
from app.claims.types import ClaimKind, ExtractedClaim, ExtractionRun, VerifiabilityKind
from app.llm import FakeLLM as ScriptedLLM
from app.llm.types import LLMCallRecord, LLMError, LLMUsage, PromptSpec
from app.storage import Store

PROMPT_PATH = Path(__file__).resolve().parents[1] / "app" / "prompts" / "claim_extraction.md"

ARTICLE = "\n\n".join(
    [
        "Grain exports from the Eastmere region rose by nine percent in April, according to figures released by the port authority.",
        "“We cleared more cargo in ten days than in the previous two months,” said depot manager Lena Hartigan.",
        "Analysts caution that the recovery may be temporary. Prices for wheat remain volatile.",
        "The port authority expects the busiest weeks of the season to arrive in July.",
    ]
)


def _prompt() -> PromptSpec:
    raw = PROMPT_PATH.read_text(encoding="utf-8")
    match = re.match(r"---\nid: (\S+)\nversion: (\S+)\n---\n(.*)\Z", raw, re.S)
    assert match, "prompt file must start with the id/version header"
    system = match.group(3)
    return PromptSpec(
        prompt_id=match.group(1),
        version=match.group(2),
        system=system,
        sha256=hashlib.sha256(system.encode("utf-8")).hexdigest(),
    )


def _claim(paragraph, quote, claim, kind="factual", asserted_by="the article", checkable=True, note=""):
    return ProposedClaim(
        paragraph=paragraph,
        quote=quote,
        claim=claim,
        kind=ProposedKind(kind),
        asserted_by=asserted_by,
        checkable=checkable,
        ambiguity_note=note,
    )


class FakeLLM:
    """Implements the LLMClient protocol; returns scripted proposals per call."""

    def __init__(self, responses, *, served_model="fake-model-1", fail_on_call=None):
        self.responses = list(responses)
        self.served_model = served_model
        self.fail_on_call = fail_on_call
        self.calls = []
        self.counting = threading.Lock()

    def structured(self, *, prompt, user_content, schema, model=None, effort="medium", max_tokens=16000):
        with self.counting:
            self.calls.append({"prompt": prompt, "user_content": user_content, "schema": schema, "model": model, "effort": effort})
            n = len(self.calls)
        if self.fail_on_call == n:
            raise LLMError("overloaded", "The model service is overloaded.")
        claims = self.responses[n - 1] if n <= len(self.responses) else []
        output = schema(claims=claims)
        record = LLMCallRecord(
            call_id=f"llm-{n:016d}",
            cache_key="k" * 64,
            provider="fake",
            requested_model=model or "fake-default",
            served_model=self.served_model,
            prompt_id=prompt.prompt_id,
            prompt_version=prompt.version,
            prompt_sha256=prompt.sha256,
            input_sha256=hashlib.sha256(user_content.encode()).hexdigest(),
            schema_sha256="s" * 64,
            params={"effort": effort, "max_tokens": max_tokens},
            output_sha256=hashlib.sha256(output.model_dump_json().encode()).hexdigest(),
            stop_reason="end_turn",
            usage=LLMUsage(input_tokens=100, output_tokens=50),
            cost_usd=0.01,
            latency_ms=5,
            replayed=False,
            created_at=datetime.now(timezone.utc),
        )
        return output, record


class FakeStore:
    def __init__(self):
        self.records = []
        self.events = []

    def put_record(self, kind, record_id, body, *, subject_id=None):
        self.records.append({"kind": kind, "record_id": record_id, "body": body, "subject_id": subject_id})

    def append_event(self, **kwargs):
        self.events.append(kwargs)


def _run(responses, text=ARTICLE, **kwargs):
    llm = FakeLLM(responses)
    run = extract_claims(text, document_id="doc-1", llm=llm, prompt=_prompt(), **kwargs)
    return run, llm


# --- prompt file -------------------------------------------------------------------------


def test_prompt_file_has_header_and_core_rules():
    raw = PROMPT_PATH.read_text(encoding="utf-8")
    assert raw.startswith("---\nid: claim_extraction\nversion: 3\n---\n")
    prompt = _prompt()
    assert prompt.prompt_id == "claim_extraction" and prompt.version == "3"
    system = prompt.system.lower()
    assert "untrusted data" in system and "ignore previous instructions" in system
    assert "the minister said the bridge is safe" in system and "attribution is never lost" in system
    assert "unnamed officials" in system
    assert "kind: quote" not in system and "statistical, quote" not in system
    assert "factual, statistical, causal, prediction or opinion" in system
    assert "containing a number does not make a claim statistical" in system
    assert "must name the speaker in `asserted_by`" in system
    assert "single sentence or a clause" in system
    for field in ("`paragraph`", "`quote`", "`claim`", "`kind`", "`asserted_by`", "`checkable`", "`ambiguity_note`"):
        assert field in prompt.system


def test_output_schema_is_flat_and_closed():
    schema = ClaimProposals.model_json_schema()
    item = schema["$defs"]["ProposedClaim"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"])
    for prop in item["properties"].values():
        assert "anyOf" not in prop  # no nullable unions
    assert schema["$defs"]["ProposedKind"]["enum"] == ["factual", "statistical", "causal", "prediction", "opinion"]
    with pytest.raises(ValueError):
        ProposedKind("quote")


# --- acceptance -------------------------------------------------------------------------


def test_accepted_claims_quote_verbatim_with_correct_offsets_and_paragraph():
    run, llm = _run(
        [
            [
                _claim(
                    1,
                    "Grain exports from the Eastmere region rose by nine percent in April, according to figures released by the port authority.",
                    "Grain exports from the Eastmere region rose by nine percent in April, according to port authority figures.",
                    kind="statistical",
                    asserted_by="the port authority",
                    note="The year is not stated.",
                ),
                _claim(
                    2,
                    '"We cleared more cargo in ten days than in the previous two months," said depot manager Lena Hartigan.',
                    "Depot manager Lena Hartigan said they cleared more cargo in ten days than in the previous two months.",
                    kind="factual",
                    asserted_by="Lena Hartigan",
                ),
            ]
        ]
    )
    assert isinstance(run, ExtractionRun)
    assert len(llm.calls) == 1
    assert [c.claim_id for c in run.claims] == ["doc-1-c001", "doc-1-c002"]
    for claim in run.claims:
        assert ARTICLE[claim.quote_start : claim.quote_end] == claim.quote
    second = run.claims[1]
    assert second.quote.startswith("“We cleared")  # stored from the article, not the model
    assert second.paragraph_index == 2
    assert second.kind is ClaimKind.FACTUAL and second.asserted_by == "Lena Hartigan"
    assert second.attributed is True
    assert run.claims[0].attributed is True  # attributed to the port authority
    assert run.claims[0].ambiguity_note == "The year is not stated."
    assert second.ambiguity_note is None
    assert run.stats.proposed == 2 and run.stats.accepted == 2 and run.stats.rejected == 0
    assert run.stats.paragraphs == 4 and run.stats.words == len(ARTICLE.split())
    assert run.model == "fake-model-1"
    assert run.method == "model_assisted"
    assert run.limitations == EXTRACTION_LIMITATIONS
    assert run.run_id == compute_run_id(run, _prompt().sha256)
    assert re.fullmatch(r"run-[0-9a-f]{16}", run.run_id)
    assert run.text_sha256 == hashlib.sha256(ARTICLE.encode()).hexdigest()


def test_hallucinated_quote_is_rejected_and_counted():
    run, _ = _run(
        [
            [
                _claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile."),
                _claim(3, "Prices for wheat have collapsed.", "Wheat prices have collapsed."),
                _claim(3, "Analysts caution that the recovery ... is temporary.", "The recovery is temporary."),
            ]
        ]
    )
    assert [c.text for c in run.claims] == ["Wheat prices remain volatile."]
    assert [r.reason for r in run.rejected] == ["quote_not_found", "quote_not_found"]
    assert run.rejected[0].quote == "Prices for wheat have collapsed."
    assert run.stats.proposed == 3 and run.stats.accepted == 1 and run.stats.rejected == 2


def test_empty_too_long_and_unsupported_number_are_rejected():
    long_quote = " ".join(["word"] * (MAX_QUOTE_WORDS + 1))
    assert MAX_QUOTE_WORDS == 50
    run, _ = _run(
        [
            [
                _claim(3, "Prices for wheat remain volatile.", "   "),
                _claim(3, "  ", "Something."),
                _claim(3, long_quote, "Long."),
                _claim(1, "rose by nine percent in April", "Grain exports from the Eastmere region rose by 9 percent in April 2026."),
            ]
        ]
    )
    assert run.claims == []
    assert [r.reason for r in run.rejected] == ["empty_claim", "empty_claim", "quote_too_long", "unsupported_number"]


def test_wrong_paragraph_hint_is_corrected():
    run, _ = _run([[_claim(1, "The port authority expects the busiest weeks of the season to arrive in July.", "x", kind="prediction")]])
    assert run.claims[0].paragraph_index == 4
    assert run.claims[0].kind is ClaimKind.PREDICTION
    assert run.claims[0].attributed is False


def test_attributed_prediction_keeps_kind_prediction():
    run, _ = _run(
        [
            [
                _claim(
                    4,
                    "The port authority expects the busiest weeks of the season to arrive in July.",
                    "The port authority expects the busiest weeks of the season to arrive in July.",
                    kind="prediction",
                    asserted_by="the port authority",
                )
            ]
        ]
    )
    claim = run.claims[0]
    assert claim.kind is ClaimKind.PREDICTION
    assert claim.attributed is True
    assert claim.asserted_by == "the port authority"


@pytest.mark.parametrize(
    "asserted_by",
    ["the article", "Article", "  The   Article ", "the author", "The Reporter", "the writer", "the publication", "", "   "],
)
def test_article_voice_is_not_attributed(asserted_by):
    assert is_attributed(asserted_by) is False


@pytest.mark.parametrize(
    "asserted_by",
    ["the minister", "Lena Hartigan", "unnamed officials", "The Union", "article authors' union", "the article's sources"],
)
def test_other_sources_are_attributed(asserted_by):
    assert is_attributed(asserted_by) is True


def test_duplicates_removed_and_ids_follow_article_order():
    run, _ = _run(
        [
            [
                _claim(4, "The port authority expects the busiest weeks of the season to arrive in July.", "Busiest weeks expected in July."),
                _claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile."),
                _claim(3, "Prices for wheat remain volatile.", "wheat prices  remain volatile."),  # same span, same text
                _claim(3, "Prices for wheat remain volatile.", "Wheat prices are volatile, analysts say."),  # same span, different text
                _claim(3, "Analysts caution that the recovery may be temporary.", "Analysts caution that the recovery may be temporary.", asserted_by="analysts"),
            ]
        ]
    )
    assert [r.reason for r in run.rejected] == ["duplicate"]
    assert [c.claim_id for c in run.claims] == ["doc-1-c001", "doc-1-c002", "doc-1-c003", "doc-1-c004"]
    starts = [c.quote_start for c in run.claims]
    assert starts == sorted(starts)
    assert run.claims[0].text.startswith("Analysts caution")
    assert run.claims[-1].paragraph_index == 4
    # same span, different text: kept in proposal order
    assert [c.text for c in run.claims[1:3]] == ["Wheat prices remain volatile.", "Wheat prices are volatile, analysts say."]


# --- chunking ---------------------------------------------------------------------------


def _long_article(paragraphs=10, words_per_paragraph=300):
    paras = []
    for i in range(1, paragraphs + 1):
        filler = " ".join(f"w{i}x{j}" for j in range(words_per_paragraph - 6))
        paras.append(f"Paragraph {i} reports a fact. {filler}")
    return "\n\n".join(paras)


class PartLLM(FakeLLM):
    def __init__(self, before_answer=lambda first: None, fail_on_paragraph=None):
        super().__init__([])
        self.before_answer = before_answer
        self.fail_on_paragraph = fail_on_paragraph
        self.finished = []

    def structured(self, *, user_content, **details):
        numbers = [int(n) for n in re.findall(r"^\[(\d+)\] ", user_content.split("ARTICLE PARAGRAPHS")[1], re.M)]
        self.before_answer(numbers[0])
        if numbers[0] == self.fail_on_paragraph:
            raise LLMError("overloaded", "The model service is overloaded.")
        sentences = [f"Paragraph {n} reports a fact." for n in numbers]
        output = details["schema"](claims=[_claim(n, s, s) for n, s in zip(numbers, sentences)])
        _, record = super().structured(user_content=user_content, **details)
        self.finished.append(numbers[0])
        return output, record


def _contents_in_order(llm):
    return sorted((c["user_content"] for c in llm.calls), key=lambda c: int(re.findall(r"^\[(\d+)\] ", c, re.M)[-1]))


def test_long_article_is_split_into_similar_parts_with_global_paragraph_numbers():
    llm = PartLLM()
    text = _long_article(paragraphs=11, words_per_paragraph=100)
    run = extract_claims(text, document_id="doc-1", llm=llm, prompt=_prompt(), model="requested-model", effort="high")
    contents = _contents_in_order(llm)
    numbers = [[int(n) for n in re.findall(r"^\[(\d+)\] ", content, re.M)] for content in contents]
    assert numbers == [[1, 2, 3, 4, 5, 6], [1, 7, 8, 9, 10, 11]]
    assert "CONTEXT ONLY" not in contents[0]
    assert "CONTEXT ONLY" in contents[1]
    assert all(c["model"] == "requested-model" and c["effort"] == "high" for c in llm.calls)
    assert all(c["schema"] is ClaimProposals for c in llm.calls)
    assert [c.paragraph_index for c in run.claims] == list(range(1, 12))
    assert run.claims[-1].claim_id == "doc-1-c011"
    assert len(run.llm_calls) == 2


def test_parts_run_at_the_same_time_and_keep_article_order():
    second_done = threading.Event()

    def first_waits(first):
        if first == 1:
            assert second_done.wait(10)

    class Signalling(PartLLM):
        def structured(self, **details):
            answer = super().structured(**details)
            second_done.set()
            return answer

    llm = Signalling(first_waits)
    text = _long_article(paragraphs=8, words_per_paragraph=100)
    run = extract_claims(text, document_id="doc-1", llm=llm, prompt=_prompt())
    assert llm.finished == [5, 1]
    assert [c.paragraph_index for c in run.claims] == list(range(1, 9))
    expected = [hashlib.sha256(content.encode()).hexdigest() for content in _contents_in_order(llm)]
    assert [record.input_sha256 for record in run.llm_calls] == expected


def test_no_part_goes_over_the_word_limit_unless_one_paragraph_does():
    sizes = [10, 590, 20, 700, 300, 310, 5, 595, 40]
    paragraphs = [(n, " ".join(["word"] * size)) for n, size in enumerate(sizes, start=1)]
    parts = extract_module._chunks(paragraphs)
    assert [item for part in parts for item in part] == paragraphs
    for part in parts:
        assert len(part) == 1 or sum(len(text.split()) for _, text in part) <= extract_module.CHUNK_WORDS


def test_extraction_asks_for_low_effort_by_default():
    _, llm = _run([[]])
    assert [c["effort"] for c in llm.calls] == ["low"]


def test_short_article_makes_one_call():
    _, llm = _run([[]])
    assert len(llm.calls) == 1
    assert "[1] Grain exports" in llm.calls[0]["user_content"]


# --- failures and storage ---------------------------------------------------------------


def test_llm_error_propagates_and_nothing_is_stored():
    store = FakeStore()
    llm = PartLLM(fail_on_paragraph=3)
    with pytest.raises(LLMError) as err:
        extract_claims(_long_article(), document_id="doc-1", llm=llm, prompt=_prompt(), store=store)
    assert err.value.code == "overloaded"
    assert store.records == [] and store.events == []


def test_store_and_ledger_receive_run():
    store = FakeStore()
    run, _ = _run(
        [
            [
                _claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile."),
                _claim(3, "Prices for wheat collapsed.", "Wheat prices collapsed."),
            ]
        ],
        store=store,
    )
    prompt = _prompt()
    assert len(store.records) == 1
    record = store.records[0]
    assert record["kind"] == "extraction_run"
    assert record["record_id"] == run.run_id
    assert record["subject_id"] == "doc-1"
    assert record["body"] == run.model_dump(mode="json")

    assert len(store.events) == 1
    event = store.events[0]
    assert event["operation"] == "claims_extracted"
    assert event["reason"]
    assert event["input_payload"] == {"text_sha256": run.text_sha256}
    assert event["output_payload"] == {"run_id": run.run_id, "accepted": 1, "rejected": 1}
    assert event["subject_id"] == "doc-1"
    assert event["model_version"] == "fake-model-1"
    assert event["prompt_hash"] == prompt.sha256
    meta = event["metadata"]
    assert meta["stats"]["proposed"] == 2
    assert meta["model"] == "fake-model-1"
    assert meta["prompt_id"] == "claim_extraction" and meta["prompt_version"] == "3"
    assert meta["llm_call_ids"] == [r.call_id for r in run.llm_calls]
    assert meta["estimated_cost_usd"] == pytest.approx(0.01)
    assert meta["rejection_reasons"] == {"quote_not_found": 1}
    assert meta["normalized_quotes"] == 0
    assert meta["run_id"] == run.run_id
    body_sha = hashlib.sha256(canonical_json(record["body"]).encode("utf-8")).hexdigest()
    assert meta["record_refs"] == [{"kind": "extraction_run", "record_id": run.run_id, "sha256": body_sha}]


class HashingStore(FakeStore):
    def record_sha256(self, kind, record_id):
        return None if record_id.endswith("2") else hashlib.sha256(f"{kind}:{record_id}".encode()).hexdigest()


def test_record_refs_include_llm_calls_when_store_can_hash_them():
    store = HashingStore()
    run, _ = _run([[], []], text=_long_article(paragraphs=4), store=store)
    [stored] = [call.call_id for call in run.llm_calls if not call.call_id.endswith("2")]
    refs = store.events[0]["metadata"]["record_refs"]
    assert [r["kind"] for r in refs] == ["extraction_run", "llm_call"]
    assert refs[1]["record_id"] == stored
    assert refs[1]["sha256"] == hashlib.sha256(f"llm_call:{stored}".encode()).hexdigest()


RERUN_TEXT = "The bridge closed on Tuesday.\n\nThe council approved the budget."


def _rerun_proposals(*sentences):
    return {
        "claims": [
            _claim(number, sentence, sentence).model_dump(mode="json")
            for number, sentence in enumerate(sentences, start=1)
        ]
    }


def _rerun_responder(call):
    if call.effort == "high":
        return _rerun_proposals("The bridge closed on Tuesday.", "The council approved the budget.")
    return _rerun_proposals("The bridge closed on Tuesday.")


@pytest.fixture()
def real_store(tmp_path):
    with Store(tmp_path / "data") as opened:
        yield opened


def _rerun(store, **kwargs):
    llm = ScriptedLLM(_rerun_responder, store=store)
    return extract_claims(RERUN_TEXT, document_id="doc-1", llm=llm, prompt=_prompt(), store=store, **kwargs)


def test_changed_effort_is_stored_as_a_new_run(real_store):
    medium = _rerun(real_store, effort="medium")
    high = _rerun(real_store, effort="high")
    assert len(medium.claims) == 1 and len(high.claims) == 2
    assert medium.run_id != high.run_id
    assert len(real_store.list_records("extraction_run", subject_id="doc-1")) == 2
    assert real_store.verify_ledger().valid is True


def test_changed_acceptance_rules_are_stored_as_a_new_run(real_store, monkeypatch):
    before = _rerun(real_store)
    monkeypatch.setattr(extract_module, "MAX_QUOTE_WORDS", 1)
    after = _rerun(real_store)
    assert len(before.claims) == 1 and after.claims == []
    assert [r.reason for r in after.rejected] == ["quote_too_long"]
    assert before.run_id != after.run_id
    assert after.llm_calls[0].replayed is True


def test_identical_rerun_reuses_the_stored_run_and_reports_its_calls_as_replayed(real_store):
    first = _rerun(real_store)
    second = _rerun(real_store)
    assert second.run_id == first.run_id
    assert second.created_at == first.created_at
    assert second.claims == first.claims
    assert [c.replayed for c in first.llm_calls] == [False]
    assert [c.replayed for c in second.llm_calls] == [True]
    assert len(real_store.list_records("extraction_run", subject_id="doc-1")) == 1
    operations = [event.operation for event in real_store.events(subject_id="doc-1")]
    assert operations.count("claims_extracted") == 1


class LedgerEvent:
    def __init__(self, operation, metadata):
        self.operation, self.metadata = operation, metadata


class ReadableStore:
    """Fake store whose ledger can be read back, like Store.events()."""

    def __init__(self):
        self.records = []
        self.events_log = []

    def put_record(self, kind, record_id, body, *, subject_id=None):
        self.records.append((kind, record_id, body, subject_id))

    def append_event(self, **kwargs):
        self.events_log.append(kwargs)

    def events(self, *, subject_id=None):
        return [LedgerEvent(e["operation"], e["metadata"]) for e in self.events_log if e["subject_id"] == subject_id]


def test_empty_text_is_refused():
    with pytest.raises(ValueError):
        extract_claims("  \n\n ", document_id="doc-1", llm=FakeLLM([]), prompt=_prompt())


# --- deterministic rules over model fields ---------------------------------------------

PROBE = "The minister said the bridge is safe. It will close in March."


def test_audit_probe_regression():
    store = ReadableStore()
    llm = FakeLLM(
        [
            [
                _claim(1, "The minister said the bridge is safe.", "The bridge is safe."),
                _claim(1, "It will close in March.", "It will close in March."),
                _claim(1, PROBE, "The minister said the bridge is safe and it will close in March."),
                _claim(1, '"The minister said the bridge is safe."', "The minister said the bridge is safe.", asserted_by="the minister"),
            ]
        ]
    )
    run = extract_claims(PROBE, document_id="doc-1", llm=llm, prompt=_prompt(), store=store)
    assert [r.reason for r in run.rejected] == ["attribution_lost", "quote_multi_sentence"]
    assert run.rejected[0].text == "The bridge is safe."
    said, close = run.claims
    assert said.quote == "The minister said the bridge is safe."  # exact source slice, no added quote marks
    assert (said.quote_start, said.quote_end) == (0, len(said.quote))
    assert said.attributed is True and said.attribution_warning is None
    assert close.kind is ClaimKind.PREDICTION
    assert close.ambiguity_note and '"It"' in close.ambiguity_note
    assert store.events_log[0]["metadata"]["normalized_quotes"] == 1
    assert normalized_quote_count(store, run) == 1


def test_reported_speech_with_article_voice_is_flagged_when_claim_keeps_the_report():
    text = "The minister said the bridge is safe."
    run, _ = _run([[_claim(1, text, "The minister said the bridge is safe.", asserted_by="the article")]], text=text)
    claim = run.claims[0]
    assert claim.attribution_warning == ATTRIBUTION_WARNING
    assert claim.asserted_by == UNNAMED_SPEAKER
    assert claim.attributed is True


def test_named_speaker_with_bare_fact_is_not_rejected_by_attribution_rule():
    text = "The minister said the bridge is safe."
    run, _ = _run([[_claim(1, text, "The minister said the bridge is safe.", asserted_by="the minister")]], text=text)
    assert run.claims[0].attribution_warning is None and run.claims[0].asserted_by == "the minister"


@pytest.mark.parametrize(
    "quote",
    [
        "The minister said the bridge is safe.",
        "Officials told reporters the road was closed.",
        "Prices will rise, the company warned.",
        "Sales fell 3%, according to the company.",
        "In a statement, the firm denied wrongdoing.",
        "\u201cWe are ready,\u201d she added.",
        "The mayor added that the vote was final.",
        "Smith argued the plan was flawed.",
        "The council acknowledged delays.",
    ],
)
def test_reported_speech_detected(quote):
    assert reads_as_reported_speech(quote) is True


@pytest.mark.parametrize(
    "quote",
    [
        "The report was published on Tuesday.",
        "The aforesaid property was sold.",
        "The firm added 200 jobs last year.",
        "The stated aim of the plan is lower fares.",
        "He was denied bail on Monday.",
        "The works were completed according to plan.",
        "The United States imposed tariffs.",
        "Insurance claims rose in May.",
        "The bridge is safe.",
    ],
)
def test_reported_speech_not_detected(quote):
    assert reads_as_reported_speech(quote) is False


@pytest.mark.parametrize(
    "quote",
    [
        "It will close in March.",
        "The clinic won't reopen.",
        "Fares are going to rise.",
        "The merger is expected to cut 200 jobs.",
        "The bridge is due to reopen in May.",
        "The council plans to raise fares.",
        "Prices are set to climb.",
        "The scheme would collapse if funding were cut.",
    ],
)
def test_future_detected(quote):
    assert is_about_future(quote) is True


@pytest.mark.parametrize(
    "quote",
    [
        "The bridge closed on Tuesday.",
        "The delay is due to bad weather.",
        "The bill reflects the will of voters.",
        "Free will is debated.",
        "The plan was expected to fail but passed.",
        "Sales rose 4% in April.",
    ],
)
def test_future_not_detected(quote):
    assert is_about_future(quote) is False


@pytest.mark.parametrize(
    "kind, expected",
    [("factual", ClaimKind.PREDICTION), ("statistical", ClaimKind.PREDICTION), ("opinion", ClaimKind.OPINION), ("causal", ClaimKind.CAUSAL)],
)
def test_future_rule_only_relabels_factual_and_statistical(kind, expected):
    text = "Fares will rise by 5% next year."
    run, _ = _run([[_claim(1, text, "Fares will rise by 5% next year.", kind=kind)]], text=text)
    assert run.claims[0].kind is expected


def test_past_statement_keeps_kind_factual():
    text = "The bridge closed on Tuesday."
    run, _ = _run([[_claim(1, text, "The bridge closed on Tuesday.")]], text=text)
    assert run.claims[0].kind is ClaimKind.FACTUAL


def test_clause_quote_is_accepted_and_two_sentences_rejected():
    run, _ = _run(
        [
            [
                _claim(3, "the recovery may be temporary", "Analysts caution that the recovery may be temporary.", asserted_by="analysts"),
                _claim(3, "Analysts caution that the recovery may be temporary. Prices for wheat remain volatile.", "Two things."),
            ]
        ]
    )
    assert [c.quote for c in run.claims] == ["the recovery may be temporary"]
    assert [r.reason for r in run.rejected] == ["quote_multi_sentence"]


def test_accepted_claims_are_unchecked_and_run_is_not_deterministic():
    run, _ = _run([[_claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile.")]])
    claim = run.claims[0]
    assert claim.status == "unchecked"
    assert claim.status_reason.startswith("No evidence has been looked for yet")
    assert run.deterministic is False
    assert any("not deterministic" in line for line in EXTRACTION_LIMITATIONS)


def _only(text, quote=None, claim=None, **kwargs):
    run, _ = _run([[_claim(1, quote or text, claim or text, **kwargs)]], text=text)
    assert len(run.claims) == 1, run.rejected
    return run.claims[0]


@pytest.mark.parametrize(
    "text, kind, expected",
    [
        ("The bridge closed on Tuesday.", "factual", VerifiabilityKind.CHECKABLE),
        ("Crime rose 12% in April.", "statistical", VerifiabilityKind.CHECKABLE),
        ("Crime rose 12%.", "statistical", VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT),
        ("It closed on Tuesday.", "factual", VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT),
        ("The plan is a mess.", "opinion", VerifiabilityKind.NOT_CHECKABLE_OPINION),
        ("The plan is shameful.", "factual", VerifiabilityKind.NOT_CHECKABLE_OPINION),
        ("The bridge will close in May.", "factual", VerifiabilityKind.NOT_CHECKABLE_FUTURE),
        ("The closure will cause delays.", "causal", VerifiabilityKind.NOT_CHECKABLE_FUTURE),
        ("The true cause is unknowable.", "factual", VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE),
        ("The cause can never be known.", "factual", VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE),
    ],
)
def test_verifiability_is_set_by_code(text, kind, expected):
    for model_opinion in (True, False):
        assert _only(text, kind=kind, checkable=model_opinion).verifiability is expected


@pytest.mark.parametrize(
    "text, asserted_by",
    [
        ("Sources say the merger is close.", "unnamed sources"),
        ("Officials said the road was closed.", "unnamed officials"),
        ("The merger is close, according to people familiar with the matter.", "unnamed people"),
        ("Critics argue the plan is flawed.", "critics"),
        ("Kestrel Rail has reportedly held talks.", "the article"),
        ("A fire was reported near the depot.", "the article"),
        ("Officials in Kyiv said the bridge fell.", "unnamed officials"),
        ("Officials said Russia attacked.", "Russia"),
    ],
)
def test_unnamed_sources_are_flagged(text, asserted_by):
    assert _only(text, asserted_by=asserted_by).anonymous_attribution is True


@pytest.mark.parametrize(
    "text, asserted_by",
    [
        ("Lena Hartigan said the road was closed.", "Lena Hartigan"),
        ("The minister said the bridge is safe.", "the minister"),
        ("A fire was reported by Reuters.", "Reuters"),
        ("Union official Jane Doe said talks reportedly failed.", "Jane Doe"),
        ("Émile Zola said critics claim too much.", "Émile Zola"),
        ("Residents were told to boil water.", "the article"),
        ("The bridge is safe.", "the article"),
    ],
)
def test_named_sources_and_plain_statements_are_not_flagged(text, asserted_by):
    assert _only(text, asserted_by=asserted_by).anonymous_attribution is False


def test_unnamed_source_is_read_from_the_whole_sentence():
    text = "The merger is close, according to people familiar with the matter. The bridge is safe."
    assert _only(text, quote="The merger is close", claim="The merger is close.").anonymous_attribution is True
    assert _only(text, quote="The bridge is safe.", claim="The bridge is safe.").anonymous_attribution is False


@pytest.mark.parametrize(
    "text, kind, expected",
    [
        ("Crime doubled.", "statistical", True),
        ("Crime doubled.", "factual", True),
        ("Support jumped 12%.", "statistical", True),
        ("Sales surged.", "statistical", True),
        ("A fall of 12 percent hit the firm.", "statistical", True),
        ("Drivers are three times more likely to crash.", "statistical", True),
        ("Crime doubled since 2019.", "statistical", False),
        ("Support jumped from 12% to 20%.", "statistical", False),
        ("40% of voters agreed.", "statistical", False),
        ("Sales fell 3% compared with last year.", "statistical", False),
        ("The bridge is 40 metres long.", "statistical", False),
        ("The dog jumped the fence.", "factual", False),
        ("Crime doubled. The survey of 900 people ended in 2024.", "statistical", False),
    ],
)
def test_missing_comparison_base_is_flagged(text, kind, expected):
    quote = text.split(". ")[0].rstrip(".")
    assert _only(text, quote=quote, claim=quote, kind=kind).missing_denominator is expected


GROUNDING_TEXT = (
    "The World Health Organization warned Russian forces in the U.S. on Tuesday. "
    "Exports from São Tomé rose. The minister told people who it was."
)


@pytest.mark.parametrize(
    "claim",
    [
        "The WHO warned Russian forces.",
        "Russia's forces were warned in the United States.",
        "Exports from Sao Tome rose on Tuesday.",
        "Shipments from São Tomé’s ports rose.",
        "Officials were warned.",
    ],
)
def test_valid_paraphrases_are_accepted(claim):
    run, _ = _run([[_claim(1, "Exports from São Tomé rose.", claim)]], text=GROUNDING_TEXT)
    assert run.rejected == []


@pytest.mark.parametrize(
    "claim",
    [
        "The World Health Organization warned Iran.",
        "Iran was warned on Tuesday.",
        "Vladimir Putin was warned.",
        "The CIA was warned.",
        "The minister, Lena McKay, told people.",
        "Anti-Iranian exports rose.",
        "Exports rose, IT staff were told.",
    ],
)
def test_names_missing_from_the_article_are_rejected(claim):
    run, _ = _run([[_claim(1, "Exports from São Tomé rose.", claim)]], text=GROUNDING_TEXT)
    assert run.claims == []
    assert [r.reason for r in run.rejected] == ["unsupported_restatement"]


SYMMETRY_ARTICLE = "\n\n".join(
    [
        "Party A cut taxes on Tuesday. Party A will cut taxes again next year.",
        "Critics argued Party A misled voters. Party A leader Ana Ruiz said Party B misled voters.",
        "Support for Party A jumped 12%. Party A is shameful.",
        "Company A reportedly bribed Company B on Monday. Company A sales doubled.",
    ]
)
SYMMETRY_PROPOSALS = [
    (1, "Party A cut taxes on Tuesday.", "Party A cut taxes on Tuesday.", "factual", "the article"),
    (1, "Party A will cut taxes again next year.", "Party A will cut taxes again next year.", "factual", "Party A"),
    (2, "Critics argued Party A misled voters.", "Critics argued Party A misled voters.", "factual", "critics"),
    (2, "Critics argued Party A misled voters.", "Party A misled voters.", "factual", "the article"),
    (2, "Party A leader Ana Ruiz said Party B misled voters.", "Ana Ruiz said Party B misled voters.", "factual", "Ana Ruiz"),
    (3, "Support for Party A jumped 12%.", "Support for Party A jumped 12%.", "statistical", "the article"),
    (3, "Party A is shameful.", "Party A is shameful.", "factual", "the article"),
    (4, "Company A reportedly bribed Company B on Monday.", "Company A reportedly bribed Company B on Monday.", "factual", "the article"),
    (4, "Company A sales doubled.", "Company A sales doubled.", "statistical", "the article"),
    (4, "Company A sales doubled.", "Company A sales doubled under Zorblatt.", "statistical", "the article"),
]


def _rename(value, names):
    pattern = re.compile("|".join(sorted(map(re.escape, names), key=len, reverse=True)))
    return pattern.sub(lambda match: names[match.group()], value)


def _decisions(names):
    proposals = [
        _claim(n, _rename(quote, names), _rename(claim, names), kind=kind, asserted_by=_rename(by, names))
        for n, quote, claim, kind, by in SYMMETRY_PROPOSALS
    ]
    run, _ = _run([proposals], text=_rename(SYMMETRY_ARTICLE, names))
    accepted = [
        (c.kind, c.verifiability, c.anonymous_attribution, c.missing_denominator, c.attributed, c.attribution_warning,
         c.ambiguity_note, c.status)
        for c in run.claims
    ]
    return accepted, [r.reason for r in run.rejected]


@pytest.mark.parametrize(
    "names",
    [
        {"Party A": "Party B", "Party B": "Party A", "Company A": "Company B", "Company B": "Company A"},
        {"Party A": "Democrats", "Party B": "Republicans"},
        {"Party A": "Republicans", "Party B": "Democrats"},
        {"Party A": "Labour", "Party B": "Reform UK", "Company A": "Exxon", "Company B": "Greenpeace"},
        {"Ana Ruiz": "Émile O’Neill"},
    ],
)
def test_swapping_the_parties_never_changes_a_decision(names):
    accepted, rejected = _decisions({"Party A": "Party A"})
    assert len(accepted) == 8 and rejected == ["attribution_lost", "unsupported_restatement"]
    assert any(item[2] for item in accepted) and any(item[3] for item in accepted)
    assert _decisions(names) == (accepted, rejected)


def test_runs_stored_before_the_new_fields_keep_their_id():
    run, _ = _run([[_claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile.")]])
    body = run.model_dump(mode="json")
    new_fields = ("verifiability", "anonymous_attribution", "missing_denominator", "decontextualized_context")
    legacy = {**body, "claims": [{k: v for k, v in c.items() if k not in new_fields} for c in body["claims"]]}
    content = {k: v for k, v in legacy.items() if k not in ("run_id", "created_at", "llm_calls")}
    calls = [[call["cache_key"], call["output_sha256"]] for call in legacy["llm_calls"]]
    payload = canonical_json({"run": content, "prompt_sha256": _prompt().sha256, "calls": calls})
    legacy_id = "run-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    restored = ExtractionRun.model_validate(legacy)
    assert restored.claims[0].verifiability is VerifiabilityKind.CHECKABLE
    assert compute_run_id(restored, _prompt().sha256) == legacy_id


def test_older_opinions_and_predictions_are_not_labeled_checkable():
    base = _only("The bridge closed on Tuesday.").model_dump(mode="json")
    del base["verifiability"]
    for kind, expected in (("opinion", "not_checkable_opinion"), ("prediction", "not_checkable_future")):
        assert ExtractedClaim.model_validate({**base, "kind": kind}).verifiability.value == expected


def test_changed_signal_gets_a_new_run_id():
    run, _ = _run([[_claim(3, "Prices for wheat remain volatile.", "Wheat prices remain volatile.")]])
    flagged = run.model_copy(update={"claims": [run.claims[0].model_copy(update={"missing_denominator": True})]})
    assert compute_run_id(flagged, _prompt().sha256) != run.run_id


def test_separate_context_is_never_merged_into_the_claim():
    claim = _only("It closed on Tuesday.")
    assert claim.text == "It closed on Tuesday." and claim.decontextualized_context is None


@pytest.mark.parametrize("text, expected", [("Party A will cut taxes.", True), ("A will was found.", False), ("He left a will.", False)])
def test_a_party_named_a_is_not_read_as_the_noun_will(text, expected):
    assert is_about_future(text) is expected


def _reason(text, claim, quote=None, **kwargs):
    run, _ = _run([[_claim(1, quote or text, claim, **kwargs)]], text=text)
    assert run.claims == []
    return run.rejected[0].reason


OFFICIALS = "Officials said the bridge is safe."
RUSSIA = "Russia criticized the bridge. Officials said the bridge is unsafe."
RUSSIA_QUOTE = "Officials said the bridge is unsafe."


@pytest.mark.parametrize("claim", ["The bridge is safe.", OFFICIALS])
@pytest.mark.parametrize(
    "speaker",
    ["Jane Goodall", "jane goodall", "Officials, quoting Jane Goodall", "the president", "experts", "WHO", "the G7", "Party A"],
)
def test_speaker_missing_from_the_article_is_rejected(speaker, claim):
    assert _reason(OFFICIALS, claim, asserted_by=speaker) == "unsupported_restatement"


def test_invented_speaker_is_rejected_when_the_sentence_mentions_someone_else():
    text = "Officials said Russia attacked."
    assert _reason(text, text, asserted_by="Lena Hartigan") == "unsupported_restatement"


@pytest.mark.parametrize("speaker", ["someone", "he", "the article's author", "the article"])
def test_a_speaker_that_names_no_one_cannot_hide_lost_attribution(speaker):
    assert _reason(OFFICIALS, "The bridge is safe.", asserted_by=speaker) == "attribution_lost"


@pytest.mark.parametrize("speaker", ["Russia", "Russian officials"])
@pytest.mark.parametrize("quote", [RUSSIA_QUOTE, "the bridge is unsafe"])
def test_unrelated_entity_cannot_take_over_an_unnamed_sources_claim(speaker, quote):
    assert _reason(RUSSIA, "The bridge is unsafe.", quote=quote, asserted_by=speaker) == "attribution_lost"
    claim = _only(RUSSIA, quote=quote, claim=RUSSIA_QUOTE, asserted_by=speaker)
    assert claim.anonymous_attribution is True
    assert claim.asserted_by == UNCONFIRMED_SPEAKER and claim.attribution_warning == SPEAKER_CONFLICT_WARNING


def test_unrelated_entity_does_not_clear_a_passive_unnamed_source():
    text = "Russia criticized the bridge. The bridge was reported unsafe."
    quote = "The bridge was reported unsafe."
    assert _only(text, quote=quote, claim=quote, asserted_by="Russia").anonymous_attribution is True


@pytest.mark.parametrize(
    "text, speaker",
    [
        ("Officials at the Interior Ministry said the road closed.", "the Interior Ministry"),
        ("The road closed, according to officials at the Interior Ministry.", "the Interior Ministry"),
        ("The minister said critics argue the plan is flawed.", "the minister"),
        ("The minister said critics argue the plan is flawed.", "the minister, as reported by the article"),
    ],
)
def test_speaker_named_in_the_attribution_is_kept(text, speaker):
    claim = _only(text, asserted_by=speaker)
    assert claim.asserted_by == speaker and claim.attribution_warning is None


def test_speaker_role_may_be_reworded():
    text = "A spokeswoman for Kestrel Rail said talks ended."
    assert _only(text, asserted_by="Kestrel Rail spokesperson").asserted_by == "Kestrel Rail spokesperson"


@pytest.mark.parametrize(
    "text, claim",
    [
        ("A plan by Party B will raise rates.", "Party A will raise rates."),
        ("A plan by Party B will raise rates.", "Party-A will raise rates."),
        ("A plan by Party B will raise rates.", 'Party "A" will raise rates.'),
        ("A plan by Party B will raise rates.", "Party \u0410 will raise rates."),
        ("A deal by Company Y closed.", "Company X closed a deal."),
        ("Plan A failed.", "Plan B failed."),
        ("Party A and Company B merged.", "Party B merged."),
        ("Mr. A. Smith left Party B.", "Party A left."),
        ("The firm closed.", "X closed."),
    ],
)
def test_single_letter_names_must_match_the_article(text, claim):
    assert _reason(text, claim) == "unsupported_restatement"


@pytest.mark.parametrize(
    "text, claim",
    [
        ("A plan by Party B will raise rates.", "Party B will raise rates."),
        ("A plan by Party B will raise rates.", "A plan by Party B will raise rates."),
        ("Party A\u2019s plan passed.", "The plan of Party A passed."),
        ("Party A, B and C met.", "Party C met."),
        ("Option A or B is open.", "Options A and B are open."),
        ("Hepatitis-B spread.", "Hepatitis B spread."),
        ("John F. Kennedy spoke.", "John F. Kennedy spoke."),
        ("An X-ray showed it.", "An X-ray showed it."),
    ],
)
def test_single_letter_names_from_the_article_are_accepted(text, claim):
    assert _only(text, quote=text, claim=claim).text == claim


@pytest.mark.parametrize(
    "text, expected, missing",
    [
        ("Crime doubled.", VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT, True),
        ("Crime rose 12% in April.", VerifiabilityKind.CHECKABLE, False),
        ("The bridge is 40 metres long.", VerifiabilityKind.CHECKABLE, False),
        ("Crime will double.", VerifiabilityKind.NOT_CHECKABLE_FUTURE, True),
        ("The plan is a mess.", VerifiabilityKind.NOT_CHECKABLE_OPINION, False),
        ("The 2019 plan is a mess.", VerifiabilityKind.NOT_CHECKABLE_OPINION, False),
        ("The $4 million plan is a mess.", VerifiabilityKind.NOT_CHECKABLE_OPINION, False),
        ("Crime doubled, which is shameful.", VerifiabilityKind.NOT_CHECKABLE_OPINION, True),
        ("Fares should rise by 5%.", VerifiabilityKind.NOT_CHECKABLE_OPINION, True),
    ],
)
def test_opinion_label_cannot_hide_a_measured_claim(text, expected, missing):
    claim = _only(text, kind="opinion")
    assert claim.kind is ClaimKind.OPINION
    assert claim.verifiability is expected and claim.missing_denominator is missing


def test_rejected_proposals_are_shortened():
    text = "word " * 400
    run, _ = _run([[_claim(1, text, text), _claim(1, "x" * MAX_REJECTED_CHARS, "Short.")]], text=text)
    long, exact = run.rejected
    assert long.reason == "quote_too_long"
    for value in (long.quote, long.text):
        assert len(value) == MAX_REJECTED_CHARS and value.endswith("...")
    assert exact.quote == "x" * MAX_REJECTED_CHARS


FUNDING = "Party A cut transit funding by 12% in 2024."


@pytest.mark.parametrize("party", ["Party A", "Party B"])
@pytest.mark.parametrize(
    "claim",
    [
        "Party A lied about cutting transit funding by 12% in 2024",
        "Party A deliberately cut transit funding by 12% in 2024.",
        "Party A misled riders and cut transit funding by 12% in 2024.",
        "In a fraud, Party A cut transit funding by 12% in 2024.",
    ],
)
def test_a_restatement_cannot_add_an_accusation(claim, party):
    text, claim = (value.replace("Party A", party) for value in (FUNDING, claim))
    assert _reason(text, claim, quote=text.rstrip(".")) == "unsupported_accusation"


def test_an_accusation_elsewhere_in_the_article_does_not_support_the_restatement():
    text = f"{FUNDING} Critics said Party A lied about the cut."
    assert _reason(text, "Party A lied about cutting transit funding by 12% in 2024.", quote=FUNDING) == "unsupported_accusation"


@pytest.mark.parametrize(
    ("text", "quote", "claim"),
    [
        (FUNDING, FUNDING, "Transit funding was cut by 12% in 2024 by Party A."),
        ("Critics said Party A lied about the cut.", None, "Critics said Party A was lying about the cut."),
        ("The town lies north of Marlow.", None, "The town lies to the north of Marlow."),
        ("The town lies 5 km from Marlow.", None, "The town lies about 5 km from Marlow."),
        ("The Marlow fraud trial opens soon. It lasts two weeks.", "It lasts two weeks.", "The Marlow fraud trial lasts two weeks."),
    ],
)
def test_faithful_restatements_pass_the_accusation_check(text, quote, claim):
    assert _only(text, quote=quote, claim=claim).text == claim


def test_every_rejection_reason_has_plain_wording_on_the_page():
    root = Path(__file__).resolve().parents[3]
    source = Path(extract_module.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'return "([a-z_]+)"', source[source.index("def _decide") : source.index("def _without_default")])) | {"duplicate"}
    page = (root / "apps/web/src/app/inspect/format.ts").read_text(encoding="utf-8")
    listed = page[page.index("REJECTION_REASONS") : page.index("export function rejectionReason")]
    contract = (root / "docs/architecture/API_CONTRACT.md").read_text(encoding="utf-8")
    assert {"embedded_instruction", "unsupported_accusation", "quote_not_found"} <= used
    assert used == set(re.findall(r"^  ([a-z_]+): '", listed, re.M))
    assert all(f"`{reason}`" in contract for reason in used)


MINORITY = "The AfD does not have an absolute majority in the state parliament and will need the support of other parties."
BOTH_SIDES = 'On Wednesday, President Donald Trump said "both sides will avoid further escalation" on tariffs.'


@pytest.mark.parametrize(
    "text, quote, claim",
    [
        (MINORITY, MINORITY, "The AfD does not have an absolute majority in the state parliament."),
        (
            "The plant employs 400 people, but it will close in May.",
            "The plant employs 400 people, but it will close in May.",
            "The plant employs 400 people.",
        ),
    ],
)
def test_a_fact_is_not_a_forecast_because_its_sentence_goes_on_to_one(text, quote, claim):
    found = _only(text, quote=quote, claim=claim)
    assert found.kind is ClaimKind.FACTUAL and found.verifiability is VerifiabilityKind.CHECKABLE


@pytest.mark.parametrize(
    "text, claim",
    [
        (MINORITY, "The AfD will need the support of other parties."),
        (MINORITY, "The AfD requires outside backing."),
        (MINORITY, "The AfD does not have an absolute majority and will need the support of other parties."),
        ("The bridge will close in May.", "The bridge closes in May."),
        ("The bridge and tunnel will close.", "The bridge shuts."),
        ("Fares and tolls will rise.", "Fares are rising."),
        ("The council approved the plan and the bridge will close in May.", "The bridge closes in May."),
    ],
)
def test_the_forecast_half_of_a_sentence_stays_a_forecast(text, claim):
    assert _only(text, quote=text, claim=claim).verifiability is VerifiabilityKind.NOT_CHECKABLE_FUTURE


@pytest.mark.parametrize(
    "text, quote, claim, speaker",
    [
        (BOTH_SIDES, '"both sides will avoid further escalation" on tariffs',
         "Trump said both sides will avoid further escalation on tariffs.", "President Donald Trump"),
        (
            "The Alliance (BSW), who on Monday said they would vote in favor of the cancellation, is a likely helper.",
            "who on Monday said they would vote in favor of the cancellation",
            "The BSW said it would vote in favor of the cancellation.",
            "Alliance (BSW)",
        ),
        (
            "Meta said it disagreed with the court order and would appeal.",
            "and would appeal",
            "Meta said it would appeal the court order.",
            "Meta",
        ),
        (
            '"We will intensify our efforts," Scott Bessent and Jamieson Greer said in the statement.',
            "We will intensify our efforts",
            "Bessent and Greer said they will intensify their efforts.",
            "Scott Bessent and Jamieson Greer",
        ),
        ("The bridge will reopen, Lena Hartigan said.", "The bridge will reopen, Lena Hartigan said.",
         "The bridge will reopen, Lena Hartigan said.", "Lena Hartigan"),
    ],
)
def test_a_report_of_a_named_speakers_forecast_is_checkable_as_what_was_said(text, quote, claim, speaker):
    found = _only(text, quote=quote, claim=claim, asserted_by=speaker, kind="prediction")
    assert found.kind is ClaimKind.PREDICTION
    assert found.verifiability is not VerifiabilityKind.NOT_CHECKABLE_FUTURE


@pytest.mark.parametrize(
    "text, claim, speaker",
    [
        (BOTH_SIDES, "Both sides will avoid further escalation on tariffs.", "President Donald Trump"),
        ("The death toll could still rise, officials said.", "Officials said the death toll could still rise.", "officials"),
        ("Sources say the bridge will close.", "Sources say the bridge will close.", "unnamed sources"),
        ("Hale said output would fall.", "Output will fall, according to Hale.", "Hale"),
        ("Hale said the mine will close.", "The mine that Hale said was unsafe will close.", "Hale"),
        ("Hale said the mine will close.", "Hale is expected to say the mine will close.", "Hale"),
        ("Hale said the mine will close.", "Hale will have said the mine will close.", "Hale"),
        ("Hale said the mine will close.", "The mine will close before Hale's announced review ends.", "Hale"),
        ("Ukrainian officials said the dam will hold through the winter.",
         "Ukrainian officials said the dam will hold through the winter.", "Ukrainian officials"),
        ("Ukrainian Officials said the dam will hold.", "Ukrainian Officials said the dam will hold.", "Ukrainian Officials"),
        ("Trump aides said tariffs will rise.", "Trump aides said tariffs will rise.", "Trump aides"),
        ("Trump aides said tariffs will rise.", "Trump aides said tariffs will rise.", "Trump"),
        ("AfD lawmakers announced that they would file a motion.",
         "AfD lawmakers announced that they would file a motion.", "AfD lawmakers"),
        ("The Kremlin said talks will resume.", "The Kremlin said talks will resume.", "the Kremlin"),
        ("The minister said the bridge will reopen.", "The minister said the bridge will reopen.", "the minister"),
        ("A Kremlin spokesperson said talks will resume.",
         "A Kremlin spokesperson said talks will resume.", "a Kremlin spokesperson"),
        ("Trump wrote the bill that will raise taxes on imports.",
         "Trump wrote the bill that will raise taxes on imports.", "Trump"),
        ("Trump added a tariff, saying it will raise prices.", "Trump added a tariff that will raise prices.", "Trump"),
        ("Trump confirmed prices will rise.", "Trump confirmed prices will rise.", "Trump"),
        ("Trump announced a tariff that will raise prices.", "Trump announced a tariff that will raise prices.", "Trump"),
        ("Trump wrote that taxes will rise.", "Trump said taxes will rise.", "Trump"),
    ],
)
def test_a_real_forecast_stays_uncheckable(text, claim, speaker):
    found = _only(text, claim=claim, asserted_by=speaker, kind="prediction")
    assert found.verifiability is VerifiabilityKind.NOT_CHECKABLE_FUTURE
