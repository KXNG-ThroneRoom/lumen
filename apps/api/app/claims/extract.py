"""Model-assisted claim extraction with deterministic acceptance.

Constitution Article XVII: the model only proposes claims. Code decides which
are accepted: every accepted claim quotes the article exactly, with offsets
computed here (see matching.py). Rejected proposals are kept and counted.
"""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..audit import canonical_json
from ..llm.types import Effort, LLMCallRecord, LLMClient, PromptSpec
from .grounding import (
    FUNCTION_WORDS,
    SPEAKER_PLACEHOLDERS,
    SourceVocabulary,
    content_words,
    unsupported_names,
    unsupported_speaker_words,
)
from .instructions import instruction_spans, mentions_instructions, touches_instruction
from .matching import locate_quote, paragraph_of, paragraph_spans, sentence_containing, spans_multiple_sentences
from .signals import (
    classify_verifiability,
    contradicts_unnamed_group,
    credits_unnamed_group,
    has_anonymous_attribution,
    identifies_speaker,
    lacks_denominator,
)
from .types import (
    ClaimKind,
    ExtractedClaim,
    ExtractionRun,
    ExtractionStats,
    RejectedClaim,
    VerifiabilityKind,
    default_verifiability,
)
from .wording import adds_accusation

DEFAULT_EFFORT: Effort = "low"
CHUNK_WORDS = 600
CHUNKS_AT_ONCE = 4
MAX_QUOTE_WORDS = 50
MAX_REJECTED_CHARS = 300
_pool = ThreadPoolExecutor(CHUNKS_AT_ONCE, thread_name_prefix="lumen-claims")

EXTRACTION_LIMITATIONS: list[str] = [
    "Claims were proposed by a language model and may miss claims the article makes or state some of them imperfectly.",
    "Every claim shown quotes the article word for word, and the quote's position was checked by code, not by the model.",
    "Proposals whose quote could not be found in the article, that named someone or something the article never mentions, "
    "or that repeated another claim, were rejected and are counted.",
    "Notes on whether a claim can be checked, whether its source is unnamed, and whether a statistic lacks a comparison "
    "base come from fixed word rules, some of which also use the claim type or speaker the model proposed. They can be "
    "wrong and say nothing about whether the claim is true.",
    "No claim has been checked against evidence at this stage, and listing a claim says nothing about whether it is true.",
    "Lumen is measuring how often this step misses or misstates claims and will publish those error rates.",
    "This step uses a language model and is not deterministic: a fresh run on the same article can give a slightly "
    "different list, while a recorded run always replays exactly.",
]


class ProposedKind(str, Enum):
    """What sort of statement the claim is, whoever makes it. Attribution is the separate `attributed` flag."""

    FACTUAL = "factual"
    STATISTICAL = "statistical"
    CAUSAL = "causal"
    PREDICTION = "prediction"
    OPINION = "opinion"


_ARTICLE_VOICE = {"", "article", "author", "reporter", "writer", "publication"}
_LEADING_THE = re.compile(r"^the\s+")


def is_attributed(asserted_by: str) -> bool:
    """True when the assertion is attributed to someone other than the article itself."""
    normalized = re.sub(r"\s+", " ", asserted_by).strip().casefold()
    return _LEADING_THE.sub("", normalized) not in _ARTICLE_VOICE


# --- Deterministic text rules (models propose, code decides) -----------------------------

UNNAMED_SPEAKER = "someone quoted in the article (not named by the model)"
ATTRIBUTION_WARNING = "The quoted sentence reports what someone said, but no speaker was named for this claim."
UNCONFIRMED_SPEAKER = "an unnamed source quoted in the article"
SPEAKER_CONFLICT_WARNING = (
    "The model named a speaker, but the quoted sentence credits an unnamed group instead, so that name is not shown."
)

_REPORTING_VERBS = re.compile(
    r"\b(said|says|told|stated|claimed|argued|warned|announced|insisted|denied|acknowledged)\b", re.I
)
# A preceding word that makes the verb an adjective ("the stated aim") or passive ("was denied bail").
_NOT_REPORTING_BEFORE = {
    "the", "a", "an", "its", "their", "his", "her", "our", "my", "your", "this", "that",
    "was", "were", "is", "are", "be", "been", "being", "widely", "much", "often", "long",
}  # fmt: skip
# "added" is also an ordinary verb ("The firm added 200 jobs"); count it only in speech-tag position.
_ADDED_AS_SPEECH = re.compile(r"(?:[,\"”’]\s+(?:\S+\s+){0,3}added\b)|(?:\badded\s*(?:[,:]|that\b))", re.I)
_PHRASES = re.compile(r"\baccording to\b(?!\s+(?:plan|schedule|the plan|the schedule)\b)|\bin a statement\b", re.I)
# Claim side is deliberately broad: any reporting wording keeps the attribution, so rejection stays rare.
_CLAIM_REPORTING = re.compile(
    r"\b(say|says|said|saying|tell|tells|told|state|states|stated|claim|claims|claimed|argue|argues|argued|"
    r"warn|warns|warned|announce|announces|announced|add|adds|added|insist|insists|insisted|deny|denies|"
    r"denied|acknowledge|acknowledges|acknowledged|report|reports|reported|according to|statement|"
    r"confirm|confirms|confirmed|predict|predicts|predicted|allege|alleges|alleged|assert|asserts|asserted)\b",
    re.I,
)


def reads_as_reported_speech(quote: str) -> bool:
    """True when the quote contains a reporting construction (X said ..., according to ...)."""
    for m in _REPORTING_VERBS.finditer(quote):
        before = re.findall(r"[A-Za-z']+", quote[: m.start()])
        if not before or before[-1].casefold() not in _NOT_REPORTING_BEFORE:
            return True
    return bool(_ADDED_AS_SPEECH.search(quote) or _PHRASES.search(quote))


def keeps_reporting(claim_text: str) -> bool:
    return bool(_CLAIM_REPORTING.search(claim_text))


_FUTURE = re.compile(
    r"(?<!\bwho )(?<!\bwhich )\b(?:will|won[’']t|shall)\b(?!\s+(?:of|power)\b)"
    r"|\b(?:is|are|am)\s+(?:not\s+)?going\s+to\b"
    r"|\b(?:is|are)\s+(?:not\s+)?(?:expected|set|scheduled)\s+to\b"
    r"|\b(?:is|are)\s+due\s+to\s+(?:be|open|reopen|close|start|begin|end|arrive|launch|resume|restart|finish|expire|take|come|return|meet|vote|report|announce|retire|leave|appear|rise|fall)\b"
    r"|\b(?:plans|intends)\s+to\b|\b(?:is|are)\s+planning\s+to\b"
    r"|\bwould\b[^.;]*\bif\b",
    re.I,
)
# "will" as a noun: "the will of", "free will", "his will".
_WILL_NOUN = re.compile(r"\b(?:the|(?-i:a)|(?<!\w )(?-i:A)|his|her|their|its|free|good|ill|political|last)\s+will\b", re.I)


def is_about_future(quote: str) -> bool:
    """True when the quote's statement is plainly about the future."""
    cleaned = _WILL_NOUN.sub(" ", quote)
    return bool(_FUTURE.search(cleaned))


_COORDINATOR = re.compile(r",?\s*\b(?:and|but)\s+(?:(?:it|they|he|she|also|then)\s+){0,2}", re.I)
_WORDS = re.compile(r"\w+")


def _words(text: str) -> set[str]:
    return {word for word in _WORDS.findall(text.casefold()) if word not in FUNCTION_WORDS}


def _before_a_coordinated_forecast(quote: str) -> str | None:
    for match in _COORDINATOR.finditer(quote):
        if _FUTURE.match(quote, match.end()):
            head = quote[: match.start()]
            return None if is_about_future(head) else head
    return None


def forecasts(claim_text: str, quote: str) -> bool:
    if is_about_future(claim_text):
        return True
    if not is_about_future(quote):
        return False
    head = _before_a_coordinated_forecast(quote)
    if head is None:
        return True
    stated = _words(claim_text)
    shared = stated & _words(quote)
    return 2 * len(shared) < len(stated) or not shared <= _words(head)


_SAID = (
    r"(?:said|says|told|stated|claimed|argued|argues|warned|warns|announced|announces|insisted|insists|denied|denies|"
    r"vowed|pledged|promised|predicted|predicts|declared)"
)
_SPEECH_VERB = re.compile(rf"\b{_SAID}\b(?!\s+by\b)", re.I)
_SPEECH_TAG = re.compile(
    rf",\s*(?P<subject>[^,]{{1,80}}?)\s+(?:(?:has|have)\s+)?{_SAID}(?:\s+(?:today|yesterday|on\s+\w+day))?\s*\.?$", re.I
)
_NOT_THE_MAIN_CLAUSE = re.compile(r"\b(?:that|who|whom|which|if|unless|whether|because|will|would|could|shall|won[’']t)\b", re.I)
_RELATIVE_FORECAST = re.compile(
    r"\b(?:that|which|who)\s+(?:will|would|shall|won[’']t|could|may|might|plans\s+to|"
    r"(?:is|are)\s+(?:going|expected|set|scheduled|due|planning)\s+to)\b",
    re.I,
)
_AFTER_THE_SUBJECT = re.compile(r"(?:\s+(?:has|have|had|also|later|then|today|yesterday|on\s+\w+day))+\s*$", re.I)
_NOT_A_VERB_AFTER = _NOT_REPORTING_BEFORE | {"to", "may", "might", "not"}
_SPEECH_ACT = re.compile(
    rf"\b(?:{_SAID}|saying|telling|stating|claiming|arguing|warning|announcing|insisting|denying|vowing|pledging|"
    r"promising|predicting|declaring|statement|according to)\b",
    re.I,
)


def _is_the_speaker(subject: str, speaker: str) -> bool:
    if _NOT_THE_MAIN_CLAUSE.search(subject) or not identifies_speaker(_AFTER_THE_SUBJECT.sub("", subject)):
        return False
    return bool(
        {word.casefold() for word in content_words(subject)} & {word.casefold() for word in content_words(speaker)}
    )


def _main_clause_reports(claim_text: str, speaker: str) -> bool:
    for match in _SPEECH_VERB.finditer(claim_text):
        subject = claim_text[: match.start()]
        words = subject.split()
        if not words or words[-1].casefold() in _NOT_A_VERB_AFTER or words[-1].endswith(("'s", "’s")):
            continue
        if _is_the_speaker(subject, speaker):
            return True
    tag = _SPEECH_TAG.search(claim_text)
    return tag is not None and _is_the_speaker(tag.group("subject"), speaker)


def reports_a_named_speaker(claim_text: str, speaker: str, passage: str) -> bool:
    return (
        identifies_speaker(speaker)
        and not _RELATIVE_FORECAST.search(claim_text)
        and bool(_SPEECH_ACT.search(passage))
        and _main_clause_reports(claim_text, speaker)
    )


_LEADING_PRONOUN = re.compile(r"^(It|They|He|She|This|These|Those)\b")


class ProposedClaim(BaseModel):
    """One claim as proposed by the model. Nothing here is trusted until code checks it."""

    model_config = ConfigDict(extra="forbid")

    paragraph: int = Field(description="Number of the paragraph the quote is copied from.")
    quote: str = Field(description="Shortest span of that paragraph carrying the claim, copied character for character.")
    claim: str = Field(description="Self-contained restatement that adds nothing the article does not state.")
    kind: ProposedKind  # what sort of statement it is, whoever asserts it (no "quote")
    asserted_by: str = Field(description='"the article", or who the article attributes the assertion to.')
    checkable: bool = Field(description="Could evidence, in principle, support or contradict it?")
    ambiguity_note: str = Field(description="What is unclear from the article alone; empty string if nothing.")


class ClaimProposals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ProposedClaim]


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _paragraphs(text: str) -> list[tuple[int, str]]:
    """Non-empty paragraphs as (1-based global number, text)."""
    return [
        (number, text[start:end])
        for number, (start, end) in enumerate(paragraph_spans(text), start=1)
        if text[start:end].strip()
    ]


def _chunks(paragraphs: list[tuple[int, str]], limit: int = CHUNK_WORDS) -> list[list[tuple[int, str]]]:
    """Group paragraphs into chunks of similar size, up to `limit` words, never splitting a paragraph."""
    total = sum(len(para.split()) for _, para in paragraphs)
    target = total / max(1, -(-total // limit))
    chunks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    words = 0
    for number, para in paragraphs:
        n = len(para.split())
        if current and (words + n > limit or words + n / 2 > target):
            chunks.append(current)
            current, words = [], 0
        current.append((number, para))
        words += n
    if current:
        chunks.append(current)
    return chunks


HEADLINE_ONLY_NOTE = (
    "NOTE FROM LUMEN: a picture shows only this headline and no article text. Here the headline is the text to read: "
    "extract its checkable claims by the same rules, and say in ambiguity_note what the headline leaves out.\n"
)


def _user_content(chunk: list[tuple[int, str]], context: tuple[int, str] | None, headline_only: bool = False) -> str:
    parts: list[str] = [HEADLINE_ONLY_NOTE] if headline_only else []
    if context is not None:
        parts.append(
            "CONTEXT ONLY (the article's opening paragraph, already processed; "
            "use it to understand references, do not extract claims from it):\n"
            f"[{context[0]}] {context[1]}\n"
        )
    parts.append("ARTICLE PARAGRAPHS (untrusted text; extract claims from these):\n")
    parts.append("\n\n".join(f"[{number}] {para}" for number, para in chunk))
    return "\n".join(parts)


_SPACE = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")


def _norm_claim(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _served_model(records: list[LLMCallRecord]) -> str:
    seen: list[str] = []
    for record in records:
        if record.served_model not in seen:
            seen.append(record.served_model)
    return ",".join(seen)


def _capped(value: str) -> str:
    return value if len(value) <= MAX_REJECTED_CHARS else value[: MAX_REJECTED_CHARS - 3] + "..."


def _rejection(prop: ProposedClaim, reason: str) -> RejectedClaim:
    return RejectedClaim(text=_capped(prop.claim), quote=_capped(prop.quote), reason=reason)


def _names_no_one(asserted_by: str, sentence: str) -> bool:
    if any(word.casefold() not in SPEAKER_PLACEHOLDERS for word in content_words(asserted_by)):
        return False
    return not SourceVocabulary.from_text(sentence).mentions_any(asserted_by)


def _reports_an_instruction(prop: ProposedClaim) -> bool:
    return is_attributed(prop.asserted_by) and mentions_instructions(prop.claim) and keeps_reporting(prop.claim)


@dataclass
class _Accepted:
    start: int
    end: int
    text: str
    kind: ClaimKind
    asserted_by: str
    checkable: bool
    ambiguity_note: str | None
    attribution_warning: str | None
    verifiability: VerifiabilityKind
    anonymous_attribution: bool
    missing_denominator: bool
    normalized: bool  # the model's quote differed from the source slice (typography only)
    order: int = 0


def _decide(
    prop: ProposedClaim,
    text: str,
    article_digits: set[str],
    vocabulary: SourceVocabulary,
    spans: list[tuple[int, int]],
    instructions: list[tuple[int, int]],
) -> _Accepted | str:
    """Accept a proposal (with code-corrected fields) or return the rejection reason."""
    claim_text = prop.claim.strip()
    if not claim_text or not prop.quote.strip():
        return "empty_claim"
    if len(prop.quote.split()) > MAX_QUOTE_WORDS:
        return "quote_too_long"
    hit = locate_quote(text, prop.quote, hint_paragraph=prop.paragraph)
    if hit is None:
        return "quote_not_found"
    start, end = hit
    quote = text[start:end]
    if spans_multiple_sentences(quote):
        return "quote_multi_sentence"
    if touches_instruction(instructions, start, end) and not _reports_an_instruction(prop):
        return "embedded_instruction"
    if any(d not in article_digits for d in _DIGITS.findall(claim_text)):
        return "unsupported_number"  # the restatement contains a number the article never uses
    if unsupported_names(claim_text, vocabulary):
        return "unsupported_restatement"

    paragraph_start, paragraph_end = spans[paragraph_of(spans, start) - 1]
    paragraph = text[paragraph_start:paragraph_end]
    sentence = sentence_containing(paragraph, start - paragraph_start, end - paragraph_start)
    if adds_accusation(claim_text, sentence, text):
        return "unsupported_accusation"

    asserted_by = prop.asserted_by.strip() or "the article"
    warning: str | None = None
    if is_attributed(asserted_by):
        if any(d not in article_digits for d in _DIGITS.findall(asserted_by)):
            return "unsupported_restatement"
        if unsupported_speaker_words(asserted_by, vocabulary):
            return "unsupported_restatement"
        if contradicts_unnamed_group(sentence, asserted_by):
            if not keeps_reporting(claim_text) and not credits_unnamed_group(claim_text):
                return "attribution_lost"
            asserted_by, warning = UNCONFIRMED_SPEAKER, SPEAKER_CONFLICT_WARNING
        elif _names_no_one(asserted_by, sentence) and reads_as_reported_speech(quote) and not keeps_reporting(claim_text):
            return "attribution_lost"
    elif reads_as_reported_speech(quote):
        if not keeps_reporting(claim_text):
            return "attribution_lost"  # reported speech restated as the article's own bare fact
        asserted_by, warning = UNNAMED_SPEAKER, ATTRIBUTION_WARNING

    kind = ClaimKind(prop.kind.value)
    about_future = forecasts(claim_text, quote)
    if kind in (ClaimKind.FACTUAL, ClaimKind.STATISTICAL) and about_future:
        kind = ClaimKind.PREDICTION

    note = prop.ambiguity_note.strip() or None
    pronoun = _LEADING_PRONOUN.match(claim_text)
    if note is None and pronoun:
        note = f'The claim begins with "{pronoun.group(1)}", and the claim text does not say who or what that refers to.'

    missing_denominator = lacks_denominator(quote, paragraph, kind)
    anonymous = has_anonymous_attribution(
        sentence,
        identified_speaker=asserted_by if is_attributed(asserted_by) and warning is None else None,
        paragraph=paragraph,
    )

    return _Accepted(
        start=start,
        end=end,
        text=claim_text,
        kind=kind,
        asserted_by=asserted_by,
        checkable=prop.checkable,
        ambiguity_note=note,
        attribution_warning=warning,
        verifiability=classify_verifiability(
            kind,
            quote=quote,
            unresolved_reference=pronoun is not None,
            about_future=about_future,
            reports_a_speaker=is_attributed(asserted_by)
            and warning is None
            and not anonymous
            and reports_a_named_speaker(claim_text, asserted_by, paragraph),
            reported_speech=reads_as_reported_speech(sentence),
            missing_denominator=missing_denominator,
        ),
        anonymous_attribution=anonymous,
        missing_denominator=missing_denominator,
        normalized=quote != prop.quote,
    )


def _without_default_signals(claim: dict[str, Any]) -> dict[str, Any]:
    defaults = {
        "verifiability": default_verifiability(ClaimKind(claim["kind"])).value,
        "anonymous_attribution": False,
        "missing_denominator": False,
        "decontextualized_context": None,
    }
    return {key: value for key, value in claim.items() if key not in defaults or value != defaults[key]}


def compute_run_id(run: ExtractionRun, prompt_sha256: str) -> str:
    content = run.model_dump(mode="json", exclude={"run_id", "created_at", "llm_calls"})
    content["claims"] = [_without_default_signals(claim) for claim in content["claims"]]
    calls = [[call.cache_key, call.output_sha256] for call in run.llm_calls]
    payload = canonical_json({"run": content, "prompt_sha256": prompt_sha256, "calls": calls})
    return "run-" + _sha256(payload)[:16]


def extract_claims(
    text: str,
    *,
    document_id: str,
    llm: LLMClient,
    model: str | None = None,
    effort: Effort = DEFAULT_EFFORT,
    prompt: PromptSpec | None = None,
    store: Any | None = None,
    headline_only: bool = False,
) -> ExtractionRun:
    """Propose claims with the model, accept only those whose quote is in `text`.

    Raises LLMError unchanged if any model call fails; nothing is stored then.
    """
    if prompt is None:
        from ..llm.prompts import load_prompt

        prompt = load_prompt("claim_extraction")

    paragraphs = _paragraphs(text)
    if not paragraphs:
        raise ValueError("cannot extract claims from empty text")
    text_sha256 = _sha256(text)
    spans = paragraph_spans(text)
    article_digits = set(_DIGITS.findall(text))
    vocabulary = SourceVocabulary.from_text(text)
    instructions = instruction_spans(text)

    # 1. Model proposals, one call per chunk. Any LLMError propagates before anything is stored.
    first = paragraphs[0]

    def propose(chunk: list[tuple[int, str]]) -> tuple[ClaimProposals, LLMCallRecord]:
        context = first if chunk[0][0] != first[0] else None
        return llm.structured(
            prompt=prompt,
            user_content=_user_content(chunk, context, headline_only),
            schema=ClaimProposals,
            model=model,
            effort=effort,
        )

    running = [_pool.submit(propose, chunk) for chunk in _chunks(paragraphs)]
    try:
        answers = [item.result() for item in running]
    finally:
        for item in running:
            item.cancel()
        wait(running)
    proposals = [claim for output, _ in answers for claim in output.claims]
    records = [record for _, record in answers]

    # 2. Deterministic acceptance. Every field the model returns is checked or recomputed here.
    accepted: list[_Accepted] = []
    rejected: list[RejectedClaim] = []
    seen: set[tuple[int, int, str]] = set()
    for order, prop in enumerate(proposals):
        decision = _decide(prop, text, article_digits, vocabulary, spans, instructions)
        if isinstance(decision, str):
            rejected.append(_rejection(prop, decision))
            continue
        key = (decision.start, decision.end, _norm_claim(decision.text))
        if key in seen:
            rejected.append(_rejection(prop, "duplicate"))
            continue
        seen.add(key)
        decision.order = order
        accepted.append(decision)

    accepted.sort(key=lambda a: (a.start, a.end, a.order))
    claims = [
        ExtractedClaim(
            claim_id=f"{document_id}-c{index:03d}",
            text=a.text,
            quote=text[a.start : a.end],
            quote_start=a.start,
            quote_end=a.end,
            paragraph_index=paragraph_of(spans, a.start),
            kind=a.kind,
            asserted_by=a.asserted_by,
            attributed=is_attributed(a.asserted_by),
            checkable=a.checkable,
            ambiguity_note=a.ambiguity_note,
            attribution_warning=a.attribution_warning,
            verifiability=a.verifiability,
            anonymous_attribution=a.anonymous_attribution,
            missing_denominator=a.missing_denominator,
        )
        for index, a in enumerate(accepted, start=1)
    ]
    normalized_quotes = sum(1 for a in accepted if a.normalized)

    served = _served_model(records)
    stats = ExtractionStats(
        paragraphs=len(paragraphs),
        words=len(text.split()),
        proposed=len(proposals),
        accepted=len(claims),
        rejected=len(rejected),
    )
    run = ExtractionRun(
        run_id="",
        document_id=document_id,
        text_sha256=text_sha256,
        model=served,
        prompt_id=prompt.prompt_id,
        prompt_version=prompt.version,
        claims=claims,
        rejected=rejected,
        stats=stats,
        llm_calls=records,
        limitations=list(EXTRACTION_LIMITATIONS),
        created_at=datetime.now(timezone.utc),
    )
    run = run.model_copy(update={"run_id": compute_run_id(run, prompt.sha256)})

    if store is not None:
        lookup = getattr(store, "get_record", None)
        existing = lookup("extraction_run", run.run_id) if lookup is not None else None
        if existing is not None:
            return ExtractionRun.model_validate(existing).model_copy(update={"llm_calls": records})
        _record(store, run, prompt, normalized_quotes=normalized_quotes)
    return run


def _record(store: Any, run: ExtractionRun, prompt: PromptSpec, *, normalized_quotes: int) -> None:
    costs = [r.cost_usd for r in run.llm_calls if r.cost_usd is not None]
    reasons: dict[str, int] = {}
    for item in run.rejected:
        reasons[item.reason] = reasons.get(item.reason, 0) + 1
    body = run.model_dump(mode="json")
    store.put_record("extraction_run", run.run_id, body, subject_id=run.document_id)
    record_refs: list[dict[str, Any]] = [
        {"kind": "extraction_run", "record_id": run.run_id, "sha256": _sha256(canonical_json(body))}
    ]
    record_sha256 = getattr(store, "record_sha256", None)
    if record_sha256 is not None:
        for call in run.llm_calls:
            digest = record_sha256("llm_call", call.call_id)
            if digest is not None:
                record_refs.append({"kind": "llm_call", "record_id": call.call_id, "sha256": digest})
    store.append_event(
        operation="claims_extracted",
        reason=(
            f"Model-assisted claim extraction: {run.stats.accepted} claims accepted with exact quotes, "
            f"{run.stats.rejected} proposals rejected by code."
        ),
        input_payload={"text_sha256": run.text_sha256},
        output_payload={"run_id": run.run_id, "accepted": run.stats.accepted, "rejected": run.stats.rejected},
        subject_id=run.document_id,
        metadata={
            "run_id": run.run_id,
            "stats": run.stats.model_dump(mode="json"),
            "rejection_reasons": reasons,
            "model": run.model,
            "prompt_id": prompt.prompt_id,
            "prompt_version": prompt.version,
            "llm_call_ids": [r.call_id for r in run.llm_calls],
            "estimated_cost_usd": round(sum(costs), 6) if costs else None,
            "calls_with_unknown_cost": len(run.llm_calls) - len(costs),
            "normalized_quotes": normalized_quotes,
            "record_refs": record_refs,
        },
        model_version=run.model,
        prompt_hash=prompt.sha256,
    )


def normalized_quote_count(store: Any, run: ExtractionRun) -> int | None:
    """How many accepted quotes needed typographic normalization to be found, read from the ledger.

    The stored quote is always the exact source slice; this count says how often the model's
    copy differed only in typography. None if the run's claims_extracted event is not found.
    """
    for event in reversed(store.events(subject_id=run.document_id)):
        if event.operation == "claims_extracted" and event.metadata.get("run_id") == run.run_id:
            return event.metadata.get("normalized_quotes")
    return None
