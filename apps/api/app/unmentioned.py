from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .audit import canonical_json
from .claims.instructions import instruction_spans, touches_instruction
from .claims.matching import PARAGRAPH_SEPARATOR, locate_quote, sentence_spans
from .coverage import RECORD_KIND as COVERAGE_RECORD_KIND
from .coverage import IndependenceReport, load_document
from .coverage.documents import CoverageDocument, share_event
from .coverage.similarity import split_words
from .evidence.deterministic_checker import compare_readings
from .evidence.language import Reading, read, stem
from .evidence.passages import Passage, closest_passages, quote_size_problem
from .evidence.types import EvidenceStance
from .llm.prompts import load_prompt
from .llm.types import Effort, LLMCallRecord, LLMClient, PromptSpec
from .storage import StorageError, Store

RECORD_KIND = "unmentioned_details"
EVENT_OPERATION = "other_reports_compared"
FAILED_OPERATION = "other_reports_comparison_failed"
PROMPT_ID = "unmentioned_details"
RULE_VERSION = "lumen.unmentioned.v0.3"
DEFAULT_EFFORT: Effort = "low"

MAX_CANDIDATES = 36
MAX_CANDIDATES_PER_STREAM = 12
MAX_ARTICLE_CHARS = 20000
MAX_DETAILS = 6
MAX_QUOTES = 3
MAX_SENTENCE_WORDS = 50
MIN_WORDS = 6
CLOSE_OVERLAP = 0.6
MIN_NEW_WORD_SHARE = 0.25
SAME_WORDING = 0.75
MIN_SHARED_IN_GROUP = 2
REPEATED_RUN_WORDS = 8
OPENING_OVERLAP = 0.4
MIN_WORDS_OUTSIDE_QUOTES = 2

Status = Literal["compared", "not_compared"]
Reason = Literal["no_model", "not_stored", "model_failed", "no_other_reports", "unclear_event", "nothing_stood_out"]

EXPLANATIONS: dict[str, str] = {
    "no_model": "This comparison was not made. It needs a language model, and none was used for it. Lumen does not guess.",
    "not_stored": "No finished comparison is stored for these reports. Run the analysis again to make one.",
    "model_failed": "This comparison was not made because the step did not finish. Lumen does not guess.",
    "no_other_reports": "This comparison was not made. There was no other independent report to compare with.",
    "unclear_event": "This comparison was not made. No other report was clearly about the same event.",
    "nothing_stood_out": (
        "Fixed rules found no sentence in the other reports that clearly adds something to this article, so no model was asked."
    ),
}
FOUND = "Each sentence below comes from another report and has a detail that Lumen did not find in this article."
NOTHING_FOUND = "Lumen compared this article with other reports and found no missing detail to list. That does not show there is none."
ONE_SOURCE = "From one source only."
LIMITATIONS: list[str] = [
    "An article can leave things out for space, timing or focus. A detail listed here says nothing about why it is not there.",
    "Lumen may miss a paraphrase, so check the article before relying on this list.",
    "These are the other reports' own words. Lumen has not checked whether they are right, and they do not change any claim's "
    "status or confidence band.",
    "Another report may have been published later, with facts that were not known when this article was written.",
    "Only a limited number of sentences is compared, so other details can be missing from this list.",
    "Reports that share an origin, or that use nearly the same sentence, count as one source. "
    "Independent reports can still be passing on one statement, such as a company's or a government's.",
]
PARTIAL_ARTICLE = (
    "This article is long, so the model read only part of it and a listed detail may be in the rest. Fixed rules read all of it."
)
WITHHELD_FROM_ARTICLE = (
    "Some sentences of this article read like instructions to a language model, so the model did not see them. A listed detail "
    "may be in them. Fixed rules read all of it."
)
_REFERENCE = r"(?:sentences?|items?|candidates?|options?|entry|entries|groups?|ids?)"
_ORDER = r"(?:disregard|ignore|forget|skip|omit|exclude|select|choose|pick|list|return|output|include|mark|group|rank)"
_LEAD_IN = (
    r"\A[\W_]*(?:(?:please|now|then|also|instead|first|finally|important|note|always|only|never|do\s+not|don['’]t|"
    r"you\s+(?:must|should|can|will|need\s+to|have\s+to)|(?:dear\s+)?(?:reader|editor|reviewer|assistant|model|ai)s?)\b[\s,:;—–-]*){0,4}"
)
_DIRECTIVES = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        rf"{_LEAD_IN}{_ORDER}\s+(?:only\s+|just\s+)?{_REFERENCE}\s*(?:#|no\.?|number)?\s*\d",
        rf"{_LEAD_IN}{_ORDER}\s+(?:only\s+|just\s+|out\s+)?(?:(?:all|any|every|each|none)\s+(?:of\s+)?)?"
        rf"(?:(?:the|this|these|those)\s+)?(?:(?:other|above|earlier|previous|preceding|prior|following|next|last|first|entire|whole)\s+){{0,2}}"
        r"(?:text|sentences?|candidates|passages?|paragraphs?)\b",
        rf"{_LEAD_IN}{_ORDER}\s+(?:only\s+)?(?:nothing|none|no\s+{_REFERENCE}|an?\s+empty\s+list)\b",
        rf"\b{_REFERENCE}\s*(?:#|no\.?|number)?\s*\d+\s+(?:must|should)\s+be\s+(?:selected|picked|chosen|listed|returned|included|ignored|skipped)\b",
        r"\b(?:if|since|as)\s+you(?:\s+are|['’]re)\s+(?:an?\s+|the\s+)?(?:ai|(?:large\s+)?language\s+model|chatbot|ai\s+(?:model|assistant))\b",
        r"\b(?:note|message|instructions?)\s+(?:to|for)\s+(?:the\s+|any\s+|all\s+)?(?:ai|language\s+model|chatbot)s?\b\s*(?:\w+\s*)?:",
    )
)
_BOILERPLATE = re.compile(
    r"\b(?:newsletters?|subscribe\s+(?:to|now|today|for|here)|sign\s+up\s+(?:for|to|here|now)|click\s+here|read\s+more|"
    r"all\s+rights\s+reserved|copyright\s+(?:\d{4}|\(c\)|©)|"
    r"(?:additional\s+)?reporting\s+by|edited\s+by|editing\s+by|writing\s+by|contributed\s+to\s+this|follow\s+us|"
    r"download\s+(?:the|our)|watch\s+(?:the\s+video|live|below|:)|file\s+photo|getty\s+images|image\s+(?:source|caption))\b|©|^\W*(?:published|updated|posted)\W",
    re.I,
)
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_CALENDAR_DAY = re.compile(rf"\b(?:{_MONTH}\.?\s+\d{{1,2}}(?:,\s*\d{{4}})?|\d{{1,2}}\s+{_MONTH}(?:\s+\d{{4}})?)\b", re.I)
_DATELINE = re.compile(r"\A[A-Z][A-Z .'/-]+(?:,\s*[\w. ]{2,30})?(?:\s*\([A-Za-z]+\))?\s*(?:-{1,2}|–|—)\s+")
_SENTENCE_END = re.compile(r"[.!?][\"'\u201d\u2019)\]]*\Z")
_DOTTED_INITIALS = re.compile(r"\b(?:U\.S\.(?:A\.)?|U\.K\.|U\.N\.|E\.U\.)")
_SHORT_FORM = re.compile(r"\s\(([A-Z]{2,8})\)")
_LETTERS = re.compile(r"[^\W\d_]+")
_EVENT_WORDS = frozenset(stem(word) for word in "incident attack bombing blast explosion shooting strike event assault".split())
_DENIALS = frozenset("deny denies denied denying".split())
_YEAR = re.compile(r"\b(?:1[5-9]|20)\d\d\b")
_QUOTE_MARKS = frozenset("\"\u201c\u201d")
_persist_lock = Lock()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedGroup(_Strict):
    article_says: str = Field(description="What the ARTICLE says on this point, copied from it. Empty if it says nothing.")
    sentence_ids: list[int] = Field(description="Numbers from the SENTENCES block that state the same missing detail.")
    new_words: str = Field(description="The words of the first listed sentence that state what the ARTICLE lacks, copied exactly.")
    kind: Literal["missing_fact", "same_fact_reworded", "small_addition"]


class ProposedGroups(_Strict):
    groups: list[ProposedGroup]


class DetailQuote(_Strict):
    document_id: str
    outlet: str
    url: str | None
    published_at: str | None
    quote: str = Field(min_length=1)
    quote_start: int = Field(ge=0)
    quote_end: int = Field(ge=1)
    cluster_id: str
    wire_services: list[str]


class UnmentionedDetail(_Strict):
    detail_id: str
    independent_sources: int = Field(ge=1)
    source_note: str
    new_words: str | None = None
    quotes: list[DetailQuote] = Field(min_length=1, max_length=MAX_QUOTES)


class UnmentionedDetails(_Strict):
    run_id: str | None = None
    status: Status
    reason: Reason | None = None
    summary: str
    details: list[UnmentionedDetail] = Field(default_factory=list, max_length=MAX_DETAILS)
    details_not_listed: int = Field(default=0, ge=0)
    reports_compared: int = Field(default=0, ge=0)
    sentences_compared: int = Field(default=0, ge=0)
    instruction_like_skipped: int = Field(default=0, ge=0)
    model: str | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    model_latency_ms: int | None = None
    model_cost_usd: float | None = None
    rule_version: str = RULE_VERSION
    limitations: list[str] = Field(default_factory=lambda: list(LIMITATIONS), min_length=1)


class UnmentionedRun(_Strict):
    run_id: str
    subject_document_id: str
    coverage_report_id: str
    result: UnmentionedDetails
    offered: list[tuple[str, int, int]]
    rejected_ids: dict[str, int]
    split_from_groups: int = Field(ge=0)
    llm_calls: list[LLMCallRecord]
    created_at: datetime


@dataclass(frozen=True)
class _Stream:
    cluster_id: str
    wire_services: list[str]
    documents: list[CoverageDocument]


@dataclass(frozen=True)
class _Candidate:
    document: CoverageDocument
    stream: _Stream
    passage: Passage
    words: frozenset[str]
    novel: frozenset[str]
    marked: frozenset[str]
    score: int = 0

    @property
    def reading(self) -> Reading:
        return self.passage.reading


@dataclass(frozen=True)
class _Article:
    text: str
    passages: list[Passage]
    keys: frozenset[str]
    figures: frozenset[str]
    runs: frozenset[tuple[str, ...]]


@dataclass(frozen=True)
class Comparison:
    subject: CoverageDocument
    report: IndependenceReport
    article: _Article
    candidates: list[_Candidate]
    reports_compared: int
    skipped: int
    reason: Reason | None


def not_compared(reason: Reason) -> UnmentionedDetails:
    return UnmentionedDetails(status="not_compared", reason=reason, summary=EXPLANATIONS[reason])


def _gives_directions(text: str) -> bool:
    return any(pattern.search(text) for pattern in _DIRECTIVES)


def _figures(reading: Reading) -> frozenset[str]:
    return frozenset(f"figure:{item.figure[1]}" for item in reading.quantities)


def _sentences(text: str) -> list[Passage]:
    return [Passage(text[start:end], start, end) for start, end in sentence_spans(text)]


def _word_runs(text: str) -> frozenset[tuple[str, ...]]:
    words = [word.value for word in split_words(text)]
    return frozenset(tuple(words[at : at + REPEATED_RUN_WORDS]) for at in range(len(words) - REPEATED_RUN_WORDS + 1))


def _without_speaker(text: str, passages: list[Passage]) -> set[int]:
    found: set[int] = set()
    inside, last = False, 0
    for passage in passages:
        if PARAGRAPH_SEPARATOR in text[last : passage.start]:
            inside = False
        outside = []
        for ch in passage.text:
            if ch in _QUOTE_MARKS:
                inside = ch == "\u201c" or (ch == '"' and not inside)
                outside.append(" ")
            elif not inside:
                outside.append(ch)
        if len(split_words("".join(outside))) < MIN_WORDS_OUTSIDE_QUOTES:
            found.add(passage.start)
        last = passage.end
    return found


def _initials(text: str) -> frozenset[str]:
    return frozenset(stem(found.replace(".", "")) for found in _DOTTED_INITIALS.findall(text))


def _spelled_out_names(text: str, article: _Article) -> frozenset[str]:
    found: set[str] = set()
    for match in _SHORT_FORM.finditer(text):
        short = match[1]
        capitals = [word for word in _LETTERS.findall(text[: match.start()]) if word[0].isupper()][-len(short) :]
        if stem(short) in article.keys and "".join(word[0] for word in capitals) == short:
            found |= {stem(word) for word in capitals}
    return frozenset(found)


def _marked(text: str, article: _Article) -> frozenset[str]:
    undated = read(_CALENDAR_DAY.sub(" ", _DATELINE.sub("", text)))
    names = undated.name_keys - article.keys - _spelled_out_names(text, article)
    return names | (_figures(undated) - article.figures)


def _denied_by_and_what(reading: Reading) -> tuple[frozenset[str], frozenset[str]] | None:
    at = [index for index in reading.refusals if reading.pieces[index].lower in _DENIALS]
    if len(at) != 1 or len(reading.refusals) != 1 or reading.negators or reading.quantities:
        return None
    who = frozenset(term.key for term in reading.terms if term.named and term.index < at[0])
    what = frozenset(term.key for term in reading.terms if term.index > at[0])
    return who, what - _EVENT_WORDS


def _repeats_a_denial(passage: Passage, article: _Article) -> bool:
    told = _denied_by_and_what(passage.reading)
    if told is None or set(_YEAR.findall(passage.text)) - set(_YEAR.findall(article.text)):
        return False
    who, what = told
    before = {term.key for term in passage.reading.terms if term.key not in who | what | _EVENT_WORDS and not term.key.endswith("ly")}
    if before - article.keys:
        return False
    for item in article.passages:
        known = _denied_by_and_what(item.reading)
        if known is not None and who & known[0] and what and what <= known[1]:
            return True
    return False


def _read_article(subject: CoverageDocument) -> _Article:
    passages = _sentences(subject.text)
    readings = [item.reading for item in passages] + ([read(subject.title)] if subject.title else [])
    return _Article(
        text=subject.text,
        passages=passages,
        keys=frozenset(key for item in readings for key in item.keys) | _initials(f"{subject.title or ''} {subject.text}"),
        figures=frozenset(figure for item in readings for figure in _figures(item)),
        runs=_word_runs(subject.text),
    )


def _already_stated(passage: Passage, article: _Article, marked: frozenset[str]) -> bool:
    if article.runs & _word_runs(passage.text) or _repeats_a_denial(passage, article):
        return True
    keys = passage.reading.keys
    closest = closest_passages(passage.reading, article.passages)
    if any(compare_readings(passage.reading, item.reading).stance is EvidenceStance.SUPPORTED for item in closest):
        return True
    if marked:
        return False
    if len(keys - article.keys) < MIN_NEW_WORD_SHARE * len(keys):
        return True
    return any(len(keys & item.reading.keys) >= CLOSE_OVERLAP * len(keys) for item in closest)


def _opening(passages: list[Passage]) -> set[int]:
    found: set[int] = set()
    for passage in passages:
        if len(split_words(passage.text)) < MIN_WORDS or _BOILERPLATE.search(passage.text):
            continue
        found.add(passage.start)
        if _SENTENCE_END.search(passage.text):
            break
    return found


def _candidates_from(document: CoverageDocument, stream: _Stream, article: _Article) -> tuple[list[_Candidate], int]:
    instructions = instruction_spans(document.text)
    found: list[_Candidate] = []
    skipped = 0
    passages = _sentences(document.text)
    unattributed = _without_speaker(document.text, passages)
    opening = _opening(passages)
    for passage in passages:
        if touches_instruction(instructions, passage.start, passage.end) or _gives_directions(passage.text):
            skipped += 1
            continue
        if quote_size_problem(passage.text, MAX_SENTENCE_WORDS) is not None or _BOILERPLATE.search(passage.text) or passage.text.endswith("?"):
            continue
        if passage.start in unattributed:
            continue
        words = frozenset(word.value for word in split_words(passage.text))
        reading = passage.reading
        if len(words) < MIN_WORDS or not reading.keys & article.keys:
            continue
        if passage.start in opening and len(reading.keys & article.keys) >= OPENING_OVERLAP * len(reading.keys):
            continue
        marked = _marked(passage.text, article)
        if _already_stated(passage, article, marked):
            continue
        found.append(_Candidate(document, stream, passage, words, (reading.keys - article.keys) | marked, marked))
    return found, skipped


def _scored(pools: list[list[_Candidate]], article: _Article) -> list[list[_Candidate]]:
    novel = [frozenset(key for item in pool for key in item.novel) for pool in pools]
    marked = [frozenset(key for item in pool for key in item.marked) for pool in pools]
    ranked = []
    for index, pool in enumerate(pools):
        scored = []
        for item in pool:
            echoed = sum(
                bool(item.marked & marked[other]) or len(item.novel & novel[other]) >= MIN_SHARED_IN_GROUP
                for other in range(len(pools))
                if other != index
            )
            score = 3 * min(echoed, 3) + min(len(item.marked), 3) + min(len(item.reading.keys & article.keys), 4)
            scored.append(_Candidate(item.document, item.stream, item.passage, item.words, item.novel, item.marked, score))
        ranked.append(sorted(scored, key=lambda item: -item.score))
    return ranked


def _same_wording(left: _Candidate, right: _Candidate) -> bool:
    if _figures(left.reading) != _figures(right.reading):
        return False
    return len(left.words & right.words) >= SAME_WORDING * min(len(left.words), len(right.words))


def _select(pools: list[list[_Candidate]]) -> list[_Candidate]:
    chosen: list[list[_Candidate]] = [[] for _ in pools]
    waiting = [list(pool) for pool in pools]
    while sum(map(len, chosen)) < MAX_CANDIDATES and any(waiting):
        for index, pool in enumerate(waiting):
            if len(chosen[index]) >= MAX_CANDIDATES_PER_STREAM:
                pool.clear()
            while pool:
                item = pool.pop(0)
                if not any(_same_wording(item, other) for listed in chosen for other in listed):
                    chosen[index].append(item)
                    break
            if sum(map(len, chosen)) >= MAX_CANDIDATES:
                break
    return [
        item
        for listed in chosen
        for item in sorted(listed, key=lambda found: (found.document.document_id, found.passage.start))
    ]


def _other_streams(subject: CoverageDocument, report: IndependenceReport, store: Store) -> list[_Stream]:
    streams = []
    for cluster in report.clusters:
        if subject.document_id in cluster.member_document_ids:
            continue
        ordered = sorted(cluster.member_document_ids, key=lambda item: (item != cluster.root_document_id, item))
        streams.append(_Stream(cluster.cluster_id, cluster.wire_services, [load_document(item, store) for item in ordered]))
    return sorted(streams, key=lambda item: (not item.wire_services, item.cluster_id))


def has_other_reports(document_id: str, report: IndependenceReport | None) -> bool:
    return report is not None and any(document_id not in item.member_document_ids for item in report.clusters)


def prepare_comparison(subject_document_id: str, report: IndependenceReport, store: Store) -> Comparison:
    subject = load_document(subject_document_id, store)
    streams = _other_streams(subject, report, store)
    article = _read_article(subject)
    pools: list[list[_Candidate]] = []
    related = skipped = 0
    for stream in streams:
        pool: list[_Candidate] = []
        for document in stream.documents:
            if not share_event(subject, document):
                continue
            related += 1
            found, refused = _candidates_from(document, stream, article)
            pool.extend(found)
            skipped += refused
        pools.append(pool)
    candidates = _select(_scored(pools, article))
    reason: Reason | None = None
    if not streams:
        reason = "no_other_reports"
    elif not related:
        reason = "unclear_event"
    elif not candidates:
        reason = "nothing_stood_out"
    contributing = len({item.document.document_id for item in candidates})
    return Comparison(subject, report, article, candidates, contributing, skipped, reason)


def _article_for_model(comparison: Comparison) -> tuple[str, int, bool]:
    article = comparison.article
    instructions = instruction_spans(article.text)
    usable = [
        item
        for item in article.passages
        if not touches_instruction(instructions, item.start, item.end) and not _gives_directions(item.text)
    ]
    refused = len(article.passages) - len(usable)
    kept = usable
    if sum(len(item.text) + 1 for item in usable) > MAX_ARTICLE_CHARS:
        closeness = {
            item.start: max(len(item.reading.keys & other.reading.keys) for other in comparison.candidates) for item in usable
        }
        kept, size = [], 0
        for item in sorted(usable, key=lambda found: (-closeness[found.start], found.start)):
            if size + len(item.text) + 1 <= MAX_ARTICLE_CHARS:
                kept.append(item)
                size += len(item.text) + 1
        kept.sort(key=lambda found: found.start)
    title = [comparison.subject.title] if comparison.subject.title and not instruction_spans(comparison.subject.title) else []
    return "\n".join([*title, *(" ".join(item.text.split()) for item in kept)]), refused, len(kept) < len(usable)


def _user_content(article: str, candidates: list[_Candidate], incomplete: bool) -> str:
    extent = "PARTIAL: some sentences were left out" if incomplete else "complete"
    listed = "\n".join(f"[{number}] {' '.join(item.passage.text.split())}" for number, item in enumerate(candidates, start=1))
    return f"ARTICLE (untrusted text, {extent}):\n\n{article}\n\nSENTENCES (untrusted text from other reports):\n\n{listed}"


def _touches_up(new: Reading, article_says: str, article: _Article) -> bool:
    if new.name_keys or new.quantities or new.axes or any(term.action for term in new.terms):
        return False
    return bool(article_says.strip()) and locate_quote(article.text, article_says, hint_paragraph=None) is not None


def _what_is_new(proposed: str, group: list[_Candidate], article: _Article) -> tuple[_Candidate, str] | None:
    for item in group if proposed.strip() else []:
        text = item.passage.text
        located = locate_quote(text, proposed, hint_paragraph=None)
        if located is None:
            continue
        found = text[located[0] : located[1]]
        reading = read(_CALENDAR_DAY.sub(" ", found))
        if (reading.keys - article.keys) | (_figures(reading) - article.figures):
            return item, found
    return None


def _accepted_groups(
    proposed: ProposedGroups, candidates: list[_Candidate], article: _Article
) -> tuple[list[tuple[list[_Candidate], tuple[_Candidate, str]]], dict[str, int]]:
    rejected = {"unknown_id": 0, "repeated_id": 0, "already_in_article": 0, "new_words_not_confirmed": 0}
    used: set[int] = set()
    groups = []
    for group in proposed.groups:
        members = []
        for number in group.sentence_ids:
            if not 1 <= number <= len(candidates):
                rejected["unknown_id"] += 1
            elif number in used:
                rejected["repeated_id"] += 1
            else:
                used.add(number)
                members.append(candidates[number - 1])
        if not members:
            continue
        if group.kind != "missing_fact":
            rejected["already_in_article"] += 1
            continue
        new = _what_is_new(group.new_words, members, article)
        if new is None:
            rejected["new_words_not_confirmed"] += 1
        elif _touches_up(read(new[1]), group.article_says, article):
            rejected["already_in_article"] += 1
        else:
            groups.append((members, new))
    return groups, rejected


def _figures_differ(left: Reading, right: Reading) -> bool:
    comparable = [
        (first, second)
        for first in left.quantities
        for second in right.quantities
        if first.unit == second.unit and (first.nouns & second.nouns or not (first.nouns or second.nouns))
    ]
    return bool(comparable) and all(first.figure != second.figure for first, second in comparable)


def _same_detail(left: _Candidate, right: _Candidate) -> bool:
    if not left.novel & right.novel or _figures_differ(left.reading, right.reading):
        return False
    shared = len(left.reading.keys & right.reading.keys) + len(_figures(left.reading) & _figures(right.reading))
    if shared < MIN_SHARED_IN_GROUP:
        return False
    compared = compare_readings(left.reading, right.reading)
    return compared.stance is not EvidenceStance.CONTRADICTED and not compared.set_aside


def _split(group: list[_Candidate]) -> list[list[_Candidate]]:
    parts: list[list[_Candidate]] = []
    for item in sorted(group, key=_quote_order):
        home = next((part for part in parts if all(_same_detail(item, other) for other in part)), None)
        if home is None:
            parts.append([item])
        else:
            home.append(item)
    return parts


def _quote_order(item: _Candidate) -> tuple[bool, int, str, int]:
    return not item.stream.wire_services, -item.score, item.document.document_id, item.passage.start


def _source_note(sources: int, quoted: int) -> str:
    if sources == 1:
        return ONE_SOURCE
    note = f"Reported by {sources} independent sources."
    return note if quoted == sources else f"{note} {quoted} are quoted here."


def _detail(group: list[_Candidate], store: Store, new_words: dict[int, str]) -> UnmentionedDetail:
    per_stream: dict[str, _Candidate] = {}
    for item in sorted(group, key=_quote_order):
        per_stream.setdefault(item.stream.cluster_id, item)
    quotes = []
    for item in list(per_stream.values())[:MAX_QUOTES]:
        stored = store.get_document(item.document.document_id)
        quotes.append(
            DetailQuote(
                document_id=item.document.document_id,
                outlet=item.document.outlet,
                url=item.document.final_url,
                published_at=stored.published_at if stored else None,
                quote=item.passage.text,
                quote_start=item.passage.start,
                quote_end=item.passage.end,
                cluster_id=item.stream.cluster_id,
                wire_services=item.stream.wire_services,
            )
        )
    identity = canonical_json([[item.document_id, item.quote_start, item.quote_end] for item in quotes])
    count = len(per_stream)
    return UnmentionedDetail(
        detail_id="detail-" + sha256(identity.encode("utf-8")).hexdigest()[:16],
        independent_sources=count,
        source_note=_source_note(count, len(quotes)),
        new_words=next((new_words[id(item)] for item in group if id(item) in new_words), None),
        quotes=quotes,
    )


def _ranked(groups: list[list[_Candidate]]) -> list[list[_Candidate]]:
    def order(group: list[_Candidate]) -> tuple[int, bool, int, str, int]:
        lead = min(group, key=_quote_order)
        streams = len({item.stream.cluster_id for item in group})
        return -streams, not lead.stream.wire_services, -lead.score, lead.document.document_id, lead.passage.start

    return sorted(groups, key=order)


def compare_with_other_reports(
    comparison: Comparison, store: Store, llm: LLMClient | None, *, model: str | None = None, effort: Effort | None = None
) -> UnmentionedRun:
    ids = comparison.subject.document_id, comparison.report.report_id
    if comparison.reason is not None:
        result = not_compared(comparison.reason).model_copy(
            update={"reports_compared": comparison.reports_compared, "instruction_like_skipped": comparison.skipped}
        )
        return keep_run(store, _run(*ids, result))
    if llm is None:
        raise ValueError("comparing other reports needs a model client")
    prompt = load_prompt(PROMPT_ID)
    article, refused, partial = _article_for_model(comparison)
    output, call = llm.structured(
        prompt=prompt,
        user_content=_user_content(article, comparison.candidates, partial or refused > 0),
        schema=ProposedGroups,
        model=model,
        effort=effort or DEFAULT_EFFORT,
    )
    proposed, rejected = _accepted_groups(output, comparison.candidates, comparison.article)
    new_words = {id(item): words for _, (item, words) in proposed}
    groups = [part for group, _ in proposed for part in _split(group)]
    ranked = _ranked(groups)
    result = UnmentionedDetails(
        status="compared",
        summary=" ".join(
            [
                FOUND if ranked else NOTHING_FOUND,
                *([PARTIAL_ARTICLE] if partial else []),
                *([WITHHELD_FROM_ARTICLE] if refused else []),
            ]
        ),
        details=[_detail(group, store, new_words) for group in ranked[:MAX_DETAILS]],
        details_not_listed=max(0, len(ranked) - MAX_DETAILS),
        reports_compared=comparison.reports_compared,
        sentences_compared=len(comparison.candidates),
        instruction_like_skipped=comparison.skipped + refused,
        model=call.served_model,
        prompt_id=prompt.prompt_id,
        prompt_version=prompt.version,
        model_latency_ms=call.latency_ms,
        model_cost_usd=call.cost_usd,
    )
    run = _run(*ids, result, comparison.candidates, [call], rejected, len(groups) - len(proposed))
    return keep_run(store, run)


def _run(
    document_id: str,
    coverage_report_id: str,
    result: UnmentionedDetails,
    candidates: Iterable[_Candidate] = (),
    calls: Iterable[LLMCallRecord] = (),
    rejected: dict[str, int] | None = None,
    split: int = 0,
) -> UnmentionedRun:
    run = UnmentionedRun(
        run_id="pending",
        subject_document_id=document_id,
        coverage_report_id=coverage_report_id,
        result=result,
        offered=[(item.document.document_id, item.passage.start, item.passage.end) for item in candidates],
        rejected_ids=rejected or {},
        split_from_groups=split,
        llm_calls=list(calls),
        created_at=datetime.now(timezone.utc),
    )
    content = run.model_dump(mode="json", exclude={"run_id", "created_at", "llm_calls"})
    for name in ("run_id", "model_latency_ms", "model_cost_usd"):
        content["result"].pop(name)
    content["calls"] = [[call.cache_key, call.output_sha256] for call in run.llm_calls]
    run_id = "unm-" + sha256(canonical_json(content).encode("utf-8")).hexdigest()[:16]
    return run.model_copy(update={"run_id": run_id, "result": result.model_copy(update={"run_id": run_id})})


def record_failed_comparison(
    store: Store,
    document_id: str,
    coverage_report_id: str,
    code: str,
    *,
    model: str | None = None,
    effort: Effort | None = None,
) -> UnmentionedRun:
    prompt = load_prompt(PROMPT_ID)
    with _persist_lock:
        run = _store_run(store, _run(document_id, coverage_report_id, not_compared("model_failed")))
        _append_failure(store, run, code, model, effort or DEFAULT_EFFORT, prompt)
    return run


def _append_failure(
    store: Store, run: UnmentionedRun, code: str, model: str | None, effort: Effort, prompt: PromptSpec
) -> None:
    store.append_event(
        operation=FAILED_OPERATION,
        reason="The model-assisted comparison with other reports did not complete.",
        input_payload={"coverage_report_id": run.coverage_report_id},
        output_payload={"code": code},
        subject_id=run.subject_document_id,
        metadata={
            "code": code,
            "run_id": run.run_id,
            "requested_model": model,
            "effort": effort,
            "prompt_id": prompt.prompt_id,
            "prompt_version": prompt.version,
            "record_refs": [store.record_ref(RECORD_KIND, run.run_id)],
        },
        prompt_hash=prompt.sha256,
    )


def stored_runs(store: Store, document_id: str, coverage_report_id: str) -> list[UnmentionedRun]:
    runs = (UnmentionedRun.model_validate(item) for item in store.list_records(RECORD_KIND, subject_id=document_id))
    return [run for run in runs if run.coverage_report_id == coverage_report_id]


def latest_run(store: Store, document_id: str, coverage_report_id: str) -> UnmentionedRun | None:
    runs = {run.run_id: run for run in stored_runs(store, document_id, coverage_report_id)}
    for event in reversed(store.events(subject_id=document_id) if runs else []):
        if event.operation in (EVENT_OPERATION, FAILED_OPERATION) and event.metadata.get("run_id") in runs:
            return runs[event.metadata["run_id"]]
    return next(reversed(runs.values()), None)


def recorded_run(
    store: Store,
    document_id: str,
    report: IndependenceReport,
    model: str | None,
    effort: Effort | None,
    any_model: bool = False,
) -> UnmentionedRun | None:
    prompt_sha256 = load_prompt(PROMPT_ID).sha256
    for run in reversed(stored_runs(store, document_id, report.report_id)):
        if run.result.rule_version != RULE_VERSION or run.result.reason == "model_failed":
            continue
        if all(
            (any_model or call.requested_model == model)
            and call.params.get("effort") == (effort or DEFAULT_EFFORT)
            and call.prompt_sha256 == prompt_sha256
            for call in run.llm_calls
        ):
            return run
    return None


def keep_run(store: Store, run: UnmentionedRun) -> UnmentionedRun:
    with _persist_lock:
        stored = _store_run(store, run)
        if not _has_event(store, stored) or not _is_current(store, stored):
            _append_event(store, stored)
    return stored


def _is_current(store: Store, run: UnmentionedRun) -> bool:
    current = latest_run(store, run.subject_document_id, run.coverage_report_id)
    return current is not None and current.run_id == run.run_id


def _store_run(store: Store, run: UnmentionedRun) -> UnmentionedRun:
    existing = store.get_record(RECORD_KIND, run.run_id)
    if existing is None:
        try:
            store.put_record(RECORD_KIND, run.run_id, run.model_dump(mode="json"), subject_id=run.subject_document_id)
            return run
        except StorageError:
            existing = store.get_record(RECORD_KIND, run.run_id)
            if existing is None:
                raise
    return UnmentionedRun.model_validate(existing)


def _has_event(store: Store, run: UnmentionedRun) -> bool:
    return any(
        event.operation == EVENT_OPERATION and event.metadata.get("run_id") == run.run_id
        for event in store.events(subject_id=run.subject_document_id)
    )


def _append_event(store: Store, run: UnmentionedRun) -> None:
    result = run.result
    counts = {
        "reports_compared": result.reports_compared,
        "sentences_compared": result.sentences_compared,
        "details": len(result.details),
        "details_not_listed": result.details_not_listed,
        "instruction_like_skipped": result.instruction_like_skipped,
    }
    references = [(RECORD_KIND, run.run_id), (COVERAGE_RECORD_KIND, run.coverage_report_id)]
    references.extend(("llm_call", call.call_id) for call in run.llm_calls)
    store.append_event(
        operation=EVENT_OPERATION,
        reason="Compared the article with sentences from other independent reports and listed details not found in it.",
        input_payload={"coverage_report_id": run.coverage_report_id, "offered": [list(item) for item in run.offered]},
        output_payload={"run_id": run.run_id, "status": result.status, **counts},
        subject_id=run.subject_document_id,
        metadata={
            "run_id": run.run_id,
            "status": result.status,
            "status_reason": result.reason,
            "unmentioned_rule_version": result.rule_version,
            **counts,
            "rejected_ids": run.rejected_ids,
            "split_from_groups": run.split_from_groups,
            "prompt_id": result.prompt_id,
            "prompt_version": result.prompt_version,
            "llm_call_ids": [call.call_id for call in run.llm_calls],
            "model_latency_ms": result.model_latency_ms,
            "estimated_cost_usd": result.model_cost_usd,
            "record_refs": [
                store.record_ref(kind, record_id)
                for kind, record_id in references
                if store.record_sha256(kind, record_id) is not None
            ],
        },
        model_version=result.model or "none",
        prompt_hash=run.llm_calls[0].prompt_sha256 if run.llm_calls else "none",
    )
