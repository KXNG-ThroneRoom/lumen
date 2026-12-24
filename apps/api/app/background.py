from __future__ import annotations

import json
import math
import os
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, Literal, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .audit import canonical_json
from .claims.grounding import FUNCTION_WORDS
from .claims.instructions import instruction_spans, touches_instruction
from .claims.matching import PARAGRAPH_SEPARATOR, sentence_spans
from .coverage import load_document
from .coverage.discovery import default_client
from .coverage.documents import CoverageDocument
from .coverage.feeds import stem
from .coverage.similarity import split_words
from .government_sites import COUNTRIES, ReferenceCount, count_references
from .llm.prompts import load_prompt
from .llm.types import Effort, LLMCallRecord, LLMClient
from .storage import Store

BACKGROUND_ENV_VAR = "LUMEN_BACKGROUND"
RECORD_KIND = "background_context"
EVENT_OPERATION = "background_looked_up"
FAILED_OPERATION = "background_lookup_failed"
PROMPT_ID = "background_topics"
RULE_VERSION = "lumen.background.v0.4"
DEFAULT_EFFORT: Effort = "low"

WIKIPEDIA_HOST = "en.wikipedia.org"
WIKIPEDIA_API = f"https://{WIKIPEDIA_HOST}/w/api.php"
SOURCE = "Wikipedia"
LICENSE = "CC BY-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"

MAX_TOPICS = 4
MAX_PROPOSALS = 6
MAX_ARTICLE_CHARS = 8000
MAX_TITLE_CHARS = 120
MAX_DESCRIPTION_CHARS = 200
MAX_SUMMARY_SENTENCES = 3
MAX_SUMMARY_CHARS = 320
MAX_SENTENCE_CHARS = 700
MAX_MORE_CHARS = 800
MAX_HISTORY_CHARS = 800
HISTORY_PASSAGES = 3
PASSAGE_CHARS = 400
MIN_BEARING_WORDS = 3
MIN_BEARING_WEIGHT = 2.5
HEADLINE_BONUS = 3.0
BASE_WORD_WEIGHT = 0.25
NAME_WEIGHT = 1.5
REPEATED_WORD_SHARE = 0.25
MIN_SHARE_OF_BEST = 0.25
RECENT_YEARS = 8
RECENCY_WEIGHT = 1.5
OLD_YEARS = 30
INTRODUCTION = "Introduction"
DESCRIBED_CLOSENESS = 0.5
MIN_LINE_CHARS = 12
MATCH_CHARS = 1500
MAX_WORDS_LISTED = 8
SEARCH_RESULTS = 5
MIN_MATCHES = 3
MIN_MATCHES_EXACT_NAME = 2
MIN_TITLE_SHARE = 0.5
MIN_SEARCH_SHARE = 0.75
MIN_BROADER_SHARE = 0.8
ISSUES_FIRST = 2
MIN_HEADLINE_SHARE = 0.5
OPENING_CHARS = 400
MIN_MENTIONS = 3
WORDS_BEFORE_NAME = 3
BUSY_STATUSES = (429, 503)
MAX_TRIES = 3
RETRY_SECONDS = 1.0
MAX_RETRY_SECONDS = 3.0
GOVERNMENT_SHARE = 1 / 3
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
REQUEST_SECONDS = 8.0
REUSE_FOR = timedelta(hours=24)
MAX_LOOKUPS_AT_ONCE = 3

Kind = Literal["person", "organisation", "issue"]
Status = Literal["looked_up", "not_looked_up"]
Reason = Literal["model_failed", "wikipedia_failed", "unfinished", "no_topics", "no_pages"]

FOUND = "What Wikipedia says about the people and issues in this article, in its own words."
PARTIAL = "Wikipedia did not answer every request, so a topic or a detail may be missing."
EXPLANATIONS: dict[str, str] = {
    "unfinished": "Background was not looked up because the step did not finish.",
    "model_failed": "Background was not looked up. The language model that names the topics did not return a usable answer.",
    "wikipedia_failed": "Background was not looked up. Wikipedia did not answer every request in a usable way.",
    "no_topics": "No background is shown. Lumen found no topic in this article that was clear enough to look up.",
    "no_pages": "No background is shown. Lumen found no Wikipedia page that was clearly about the same subject.",
}
CAUTION = (
    "Volunteers write Wikipedia. Anyone can edit it, including people involved in the story, and it can be out of date."
)
LIMITATIONS: list[str] = [
    CAUTION,
    "Lumen has not checked these pages. They do not change any claim's status or confidence band.",
    "Fixed rules match a page to the article by shared words. They can still pick the wrong page, such as one about someone "
    "with the same name.",
    "At most four topics are shown, so a person or side that matters can be missing.",
    "History passages are picked by the words a page shares with the article, favouring later years. An event that "
    "matters can be left out, and a passage read alone can lose its context.",
    "The count of government sites covers all links from a page to outside sites, not only its references. Links to "
    "libraries, to Wikipedia's own sites and to archive copies that do not show the original address are left out of both numbers.",
    "Government sites are recognized by web address and a short list of state news agencies and broadcasters, so some are missed.",
    "Publicly funded outlets with their own editors, such as the BBC, DW, RFE/RL and Al Jazeera, are not counted as "
    "government sites.",
    "The count shows where a page's links go. It does not show whether the page is balanced.",
]

_WEAK_WORDS = frozenset(
    stem(word)
    for word in """
    born died known name named called former current currently formerly served serving serves since also year years month
    months week weeks day days time times people person man woman men women world national international country countries
    state states city town area region part group member members work works worked working career life early late later
    new old first second third last major main large small high long several many number including include includes said
    non says say made make became become began begin started start held hold took take used use led lead place based
    january february march april may june july august september october november december monday tuesday wednesday thursday
    friday saturday sunday united republic kingdom north south east west northern southern eastern western
    """.split()
)
_DEMONYMS = frozenset(
    """
    american british english scottish welsh french german dutch swiss danish swedish finnish spanish polish turkish greek
    irish israeli palestinian iraqi pakistani saudi emirati qatari kuwaiti yemeni omani chinese japanese taiwanese
    vietnamese thai filipino afghan burmese lebanese portuguese european african asian america britain england scotland wales
    """.split()
)
_COUNTRY_WORDS = frozenset(word.value for name in COUNTRIES.values() for word in split_words(name) if len(word.value) > 3)
_ROLES_ANY_COMPANY_HAS = frozenset(
    stem(word)
    for word in """
    company companies corporation corporate firm group business businesses organisation organization multinational
    association agency institution headquartered owner owned brand service services
    """.split()
)
_ABBREVIATED = ((re.compile(r"\bU\.S\.|\bUS\b"), "United States"), (re.compile(r"\bU\.K\.|\bUK\b"), "United Kingdom"))
_BREAK = re.compile(r"[,;:()\n\u2013\u2014]|[.!?]\s")
_NATIONALITIES = (
    (re.compile(r"\bU\.S\.|\bUS\b|\bUnited States\b"), "American"),
    (re.compile(r"\bU\.K\.|\bUK\b|\bUnited Kingdom\b|\bBritain\b"), "British"),
)
_TITLE_FILLERS = frozenset("use role issue case affair situation story".split())
_DISAMBIGUATION = re.compile(r"\btopics referred to by the same term\b|\b(?:sur|given |family |last )?name list\b|\bdisambiguation\b", re.I)
_TITLE_REFUSED = re.compile(r"[|#<>\[\]{}\\\x00-\x1f\x7f]")
_HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1$")
_SKIPPED_SECTION = re.compile(
    r"\b(?:references?|notes?|footnotes|citations|sources|see also|further reading|external links|bibliography|works|"
    r"publications|honou?rs?|awards|popular culture|electoral|personal life|early life|education|gallery|filmography|"
    r"discography|staff|branches|locations|data|charts|statistics)\b",
    re.I,
)
_LEANS_BACK = re.compile(
    r"(?:he|she|they|it|this|these|those|his|her|their|its|however|but|also|meanwhile|then|such|since then|consequently|"
    r"following this|in response|as a result|according to them|by contrast|similarly|instead|additionally|furthermore|"
    r"in addition|nevertheless|thus|therefore|as a side effect)\b",
    re.I,
)
_SENTENCE_END = re.compile(r"[.!?][\"'\u201d\u2019)\]]*\Z")
_POINTS_ELSEWHERE = re.compile(r"\b(?:following (?:table|chart|list)|(?:table|chart|list|graph) (?:below|above|shows))\b", re.I)
_SAME_EVENT = {
    "conflict": "war",
    "insurgency": "war",
    "uprising": "revolution",
    "revolt": "revolution",
    "rebellion": "revolution",
    "ties": "relations",
}
_HISTORY_HEADING = re.compile(r"\b(?:history|background|origins?|timeline|context)\b", re.I)
_OTHER_HISTORY = re.compile(r"\b(?:electoral|voting|version|release|publication|format|chart)\b", re.I)
_BROKEN_LINE = re.compile(r"(?<=[\w,;])\n+(?=[a-z])")
_YEAR = re.compile(r"\b(?:1[5-9]|20)\d\d\b")
_REPEATS = re.compile(
    r"\b(?:elections?|referendums?|summits?|budgets?|olympics?|world cup|championships?|season|census|conference|primar(?:y|ies))\b", re.I
)
_QUALIFIER = re.compile(r"\s*\([^()]*\)\Z")
_POSSESSIVE = re.compile(r"(?<=\w)['\u2019]s\b")
_persist_lock = Lock()
_T = TypeVar("_T")
_lookup_pool = ThreadPoolExecutor(MAX_LOOKUPS_AT_ONCE, thread_name_prefix="lumen-background")


class WikipediaError(Exception):
    pass


class _BusyError(WikipediaError):
    def __init__(self, message: str, wait: float) -> None:
        super().__init__(message)
        self.wait = wait


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedTopic(_Strict):
    title: str = Field(description="The likely title of the English Wikipedia page.")
    mention: str = Field(description="Words copied exactly from the article that name this subject.")
    kind: Kind


class ProposedTopics(_Strict):
    topics: list[ProposedTopic]


class CountryReferences(_Strict):
    country: str
    count: int = Field(ge=1)


class BackgroundTopic(_Strict):
    kind: Kind
    title: str
    description: str | None
    summary: str = Field(min_length=1)
    more: list[str]
    history_heading: str | None = None
    history: list[str] = Field(default_factory=list)
    shortened: bool
    url: str
    version_url: str
    revision_id: int
    last_edited: datetime
    matched_words: list[str]
    references: int | None = Field(default=None, ge=0)
    government_references: int | None = Field(default=None, ge=0)
    government_by_country: list[CountryReferences] = Field(default_factory=list)
    reference_note: str
    reference_warning: str | None = None
    instruction_like_skipped: int = Field(default=0, ge=0)


class BackgroundContext(_Strict):
    run_id: str | None = None
    status: Status
    reason: Reason | None = None
    incomplete: bool = False
    summary: str
    topics: list[BackgroundTopic] = Field(default_factory=list, max_length=MAX_TOPICS)
    source: str = SOURCE
    license: str = LICENSE
    license_url: str = LICENSE_URL
    caution: str = CAUTION
    sent_titles: list[str] = Field(default_factory=list)
    looked_up_at: datetime
    model: str | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    model_latency_ms: int | None = None
    model_cost_usd: float | None = None
    lookup_ms: int | None = None
    rule_version: str = RULE_VERSION
    limitations: list[str] = Field(default_factory=lambda: list(LIMITATIONS), min_length=1)


class RejectedTopic(_Strict):
    title: str
    reason: Literal["not_in_article", "no_matching_page", "lookup_failed", "repeated", "over_limit"]


class BackgroundRun(_Strict):
    run_id: str
    subject_document_id: str
    result: BackgroundContext
    rejected: list[RejectedTopic]
    llm_calls: list[LLMCallRecord]
    created_at: datetime


@dataclass(frozen=True)
class _Article:
    document: CoverageDocument
    folded: str
    words: frozenset[str]
    spelled: frozenset[str]
    stems: frozenset[str]
    names: frozenset[str]
    years: frozenset[str]
    headline: tuple[str, ...]
    opening: frozenset[str]
    year: int


@dataclass(frozen=True)
class _Page:
    page_id: int
    title: str
    description: str | None
    lead: str
    revision_id: int
    last_edited: datetime


@dataclass
class _Lookup:
    client: httpx.Client
    sent: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def answer(self, pending: Future[_T]) -> _T | None:
        try:
            return pending.result()
        except WikipediaError as exc:
            self.problems.append(str(exc))
            return None


def background_enabled() -> bool:
    return (os.environ.get(BACKGROUND_ENV_VAR) or "").strip().lower() not in ("off", "0", "false", "no")


def _clean(text: str) -> str:
    visible = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs"))
    return "\n".join(" ".join(line.split()) for line in visible.split("\n"))


def _is_name_at(text: str, start: int) -> bool:
    return text[start].isupper() or text[start].isdigit()


def _spelled_out(text: str) -> str:
    for short, full in _ABBREVIATED:
        text = short.sub(full, text)
    return text


def _read_article(document: CoverageDocument) -> _Article:
    text = _POSSESSIVE.sub("", f"{document.title or ''}\n\n{document.text}")
    words = split_words(text)
    lowered = {word.value for word in words if not _is_name_at(text, word.start)}
    return _Article(
        document=document,
        folded=" ".join(word.value for word in words),
        words=frozenset(word.value for word in words),
        spelled=frozenset(word.value for word in split_words(_spelled_out(text))),
        stems=frozenset(stem(word.value) for word in words),
        names=frozenset(
            stem(word.value) for word in words if text[word.start].isupper() and word.value not in lowered | FUNCTION_WORDS
        ),
        years=frozenset(_YEAR.findall(f"{text} {document.published.moment or ''}")),
        headline=tuple(_key_words(_spelled_out(document.title or ""))),
        opening=frozenset(stem(word) for word in _key_words(_spelled_out(text[: len(document.title or "") + OPENING_CHARS]))),
        year=(document.published.moment or datetime.now(timezone.utc)).year,
    )


def _user_content(article: _Article) -> str:
    document = article.document
    instructions = instruction_spans(document.text)
    kept, size = [], 0
    for start, end in sentence_spans(document.text):
        sentence = " ".join(document.text[start:end].split())
        if touches_instruction(instructions, start, end):
            continue
        if size + len(sentence) + 1 > MAX_ARTICLE_CHARS:
            break
        kept.append(sentence)
        size += len(sentence) + 1
    title = [document.title] if document.title and not instruction_spans(document.title) else []
    return "ARTICLE (untrusted text):\n\n" + "\n".join([*title, *kept])


def _key_words(text: str) -> list[str]:
    return [
        word.value
        for word in split_words(text)
        if word.value not in FUNCTION_WORDS and not word.value.isdigit() and len(word.value) >= 2
    ]


def _similar(left: str, right: str) -> bool:
    if left == right or stem(left) == stem(right):
        return True
    if left in _COUNTRY_WORDS and right in _COUNTRY_WORDS:
        return False
    shared = len(os.path.commonprefix([left, right]))
    return shared >= max(4, min(len(left), len(right)) - 2)


def _found_in(word: str, words: Iterable[str]) -> bool:
    return any(_similar(word, other) for other in words)


def _share(words: list[str], known: Iterable[str]) -> float:
    listed = list(known)
    return sum(_found_in(word, listed) for word in words) / len(words) if words else 0.0


def _is_country(title: str) -> bool:
    return title.casefold() in {name.casefold() for name in COUNTRIES.values()} | {"england", "scotland", "wales"}


def _is_another_year(title: str, article: _Article) -> bool:
    return bool(_REPEATS.search(title)) and any(year not in article.years for year in _YEAR.findall(title))


def _is_dated_event(title: str, title_words: list[str], article: _Article) -> bool:
    years = _YEAR.findall(title)
    return bool(years) and article.years.issuperset(years) and any(stem(word) in article.names for word in title_words)


def _is_grounded(topic: ProposedTopic, article: _Article) -> bool:
    title = topic.title
    if not 0 < len(title) <= MAX_TITLE_CHARS or len(topic.mention) > MAX_TITLE_CHARS:
        return False
    if _TITLE_REFUSED.search(title) or not title.isprintable() or instruction_spans(title) or _is_country(title):
        return False
    copied = _POSSESSIVE.sub("", topic.mention)
    title_words, mention_words = _key_words(title), _key_words(copied)
    mention = " ".join(word.value for word in split_words(copied))
    if not title_words or not mention_words or f" {mention} " not in f" {article.folded} ":
        return False
    if not any(stem(word) in article.names for word in (*mention_words, *title_words)):
        return False
    share = 1.0 if _share(title_words, article.spelled) == 1 else _share(title_words, article.words)
    if not any(_found_in(word, mention_words) for word in title_words):
        if topic.kind != "issue" or (share < 1 and not _is_dated_event(title, title_words, article)):
            return False
    if topic.kind == "person" and not _found_in(title_words[-1], mention_words):
        return False
    return share >= MIN_TITLE_SHARE and not _is_another_year(title, article)


def _same_subject(topic: ProposedTopic, page: _Page, article: _Article) -> list[str] | None:
    own = [*_key_words(topic.title), *_key_words(page.title)]
    asked, titled = _key_words(topic.title), _key_words(page.title)
    if topic.kind == "person" and _share(asked, [*titled, *_key_words(page.lead[:200])]) < 1:
        return None
    if topic.kind != "person" and _share(asked, [*titled, *_key_words(page.lead[:MATCH_CHARS])]) < MIN_TITLE_SHARE:
        return None
    if _is_another_year(page.title, article):
        return None
    lead = page.lead[:MATCH_CHARS]
    opening = f"{page.description or ''} {lead[slice(*(sentence_spans(lead) or [(0, 0)])[0])]}"
    roles = {stem(word) for word in _key_words(opening)}
    matched: dict[str, str] = {}
    strong = 0
    for text in (page.description or "", lead):
        for word in split_words(text):
            key = stem(word.value)
            if key in matched or len(word.value) < 3 or word.value.isdigit() or word.value in FUNCTION_WORDS or key in _WEAK_WORDS:
                continue
            if key not in article.stems or _found_in(word.value, own):
                continue
            named = text[word.start].isupper() and key in article.names
            if not named and key not in roles:
                continue
            matched[key] = text[word.start : word.end]
            strong += word.value not in _COUNTRY_WORDS and word.value not in _DEMONYMS
    exact = len(titled) >= 2 and f" {' '.join(word.value for word in split_words(page.title))} " in f" {article.folded} "
    needed = MIN_MATCHES_EXACT_NAME if exact else MIN_MATCHES
    if len(matched) >= needed and strong:
        return list(matched.values())
    return _company_described_alike(topic, page, article)


def _nations(words: Iterable[str]) -> set[str]:
    return {word for word in words if word in _COUNTRY_WORDS | _DEMONYMS}


def _with_nations(text: str) -> str:
    for pattern, nationality in _NATIONALITIES:
        text = pattern.sub(nationality, text)
    return text


def _phrases_before(names: list[str], article: _Article) -> list[list[str]]:
    phrases = []
    for text in (article.document.title or "", article.document.text):
        plain = _with_nations(_POSSESSIVE.sub("", text))
        words = split_words(plain)
        for at, word in enumerate(words):
            before = words[max(0, at - WORDS_BEFORE_NAME) : at]
            if word.value in names and before and not _BREAK.search(plain[before[0].start : word.start]):
                phrases.append([other.value for other in before])
    return phrases


def _described_alike(names: list[str], titled: list[str], page: _Page, article: _Article) -> list[str] | None:
    described = [word for word in _key_words(_with_nations(page.description or "")) if not _found_in(word, titled)]
    nations = _nations(described)
    ignored = _ROLES_ANY_COMPANY_HAS | _WEAK_WORDS
    trades = [word for word in described if word not in nations and stem(word) not in ignored]
    for phrase in _phrases_before(names, article):
        told = [word for word in phrase if word not in FUNCTION_WORDS and stem(word) not in ignored]
        shared = [word for word in trades if _found_in(word, told)]
        if nations and nations == _nations(phrase) and shared:
            return [word for word in described if word in nations or word in shared]
    return None


def _company_described_alike(topic: ProposedTopic, page: _Page, article: _Article) -> list[str] | None:
    if topic.kind != "organisation" or topic.title.casefold() != page.title.casefold():
        return None
    titled = _key_words(page.title)
    named = [word for word in _key_words(_POSSESSIVE.sub("", topic.mention)) if word in titled and stem(word) in article.names]
    spoken = article.folded.split()
    central = [word for word in named if stem(word) in article.opening and spoken.count(word) >= MIN_MENTIONS]
    return _described_alike(central, titled, page, article)


def _ask(client: httpx.Client, **params: str) -> dict[str, Any]:
    for _ in range(MAX_TRIES - 1):
        try:
            return _ask_once(client, **params)
        except _BusyError as busy:
            time.sleep(busy.wait)
    return _ask_once(client, **params)


def _wait_asked_for(response: httpx.Response) -> float:
    asked = response.headers.get("retry-after", "")
    return min(float(asked), MAX_RETRY_SECONDS) if asked.isascii() and asked.isdigit() else RETRY_SECONDS


def _ask_once(client: httpx.Client, **params: str) -> dict[str, Any]:
    body = bytearray()
    deadline = time.monotonic() + REQUEST_SECONDS
    query = {"format": "json", "formatversion": "2", **params}
    try:
        with client.stream("GET", WIKIPEDIA_API, params=query, follow_redirects=False, timeout=REQUEST_SECONDS) as response:
            if response.status_code in BUSY_STATUSES:
                raise _BusyError(f"status {response.status_code}", _wait_asked_for(response))
            if response.status_code != 200:
                raise WikipediaError(f"status {response.status_code}")
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise WikipediaError("response too large")
                if time.monotonic() > deadline:
                    raise WikipediaError("response too slow")
    except httpx.HTTPError as exc:
        raise WikipediaError(type(exc).__name__) from None
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise WikipediaError("response is not JSON") from None
    if not isinstance(payload, dict) or "error" in payload:
        raise WikipediaError("response reports an error")
    return payload


def _page(raw: Any) -> _Page | None:
    if not isinstance(raw, dict) or raw.get("missing") or raw.get("invalid") or raw.get("ns") != 0:
        return None
    try:
        title, lead, revision = raw["title"], raw["extract"], raw["revisions"][0]
        description = raw.get("description")
        page = _Page(
            page_id=int(raw["pageid"]),
            title=title,
            description=_clean(description)[:MAX_DESCRIPTION_CHARS] if isinstance(description, str) and description else None,
            lead=_clean(lead).strip(),
            revision_id=int(revision["revid"]),
            last_edited=datetime.fromisoformat(revision["timestamp"]),
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None
    if not page.lead or not 0 < len(title) <= 255 or not title.isprintable() or _TITLE_REFUSED.search(title):
        return None
    if "disambiguation" in (raw.get("pageprops") or {}) or _DISAMBIGUATION.search(f"{title} {page.description or ''}"):
        return None
    if title.startswith("List of ") or instruction_spans(title) or (page.description and instruction_spans(page.description)):
        return None
    return page


_PAGE_PARAMS = {
    "action": "query",
    "prop": "extracts|description|pageprops|revisions",
    "ppprop": "disambiguation",
    "rvprop": "ids|timestamp",
    "exintro": "1",
    "explaintext": "1",
    "exlimit": "max",
}


def _query(payload: dict[str, Any]) -> dict[str, Any]:
    found = payload.get("query", {})
    if not isinstance(found, dict) or not isinstance(found.get("pages", []), list):
        raise WikipediaError("unexpected response")
    return found


def _pages_by_title(lookup: _Lookup, titles: list[str]) -> dict[str, _Page]:
    lookup.sent.extend(titles)
    found = _query(_ask(lookup.client, **_PAGE_PARAMS, redirects="1", titles="|".join(titles)))
    pages = {page.title: page for page in map(_page, found.get("pages", [])) if page}
    moves: dict[str, str] = {}
    try:
        for step in (*found.get("normalized", []), *found.get("redirects", [])):
            moves[step["from"]] = "" if step.get("tofragment") else step["to"]
    except (KeyError, TypeError, AttributeError):
        raise WikipediaError("unexpected response") from None
    result = {}
    for title in titles:
        at = title
        for _ in range(4):
            if at in pages or at not in moves:
                break
            at = moves[at]
        if at in pages:
            result[title] = pages[at]
    return result


def _pages_by_search(lookup: _Lookup, title: str) -> list[_Page]:
    params = {"generator": "search", "gsrsearch": title, "gsrnamespace": "0", "gsrlimit": str(SEARCH_RESULTS)}
    raw = [item for item in _query(_ask(lookup.client, **_PAGE_PARAMS, **params)).get("pages", []) if isinstance(item, dict)]
    ranked = sorted(raw, key=lambda item: item["index"] if isinstance(item.get("index"), int) else SEARCH_RESULTS)
    return [page for page in map(_page, ranked) if page]


def _compared_words(topic: ProposedTopic, text: str) -> list[str]:
    words = set(_key_words(text)) - _TITLE_FILLERS
    if topic.kind == "issue":
        words = {_SAME_EVENT.get(word, word) for word in words}
    return sorted(words)


def _described_as_asked(topic: ProposedTopic, page: _Page, asked: list[str]) -> bool:
    years = _YEAR.findall(topic.title)
    told = f"{page.title} {page.description or ''}"
    return (
        topic.kind == "issue"
        and bool(years)
        and set(years) <= set(_YEAR.findall(told))
        and _share(asked, _compared_words(topic, told)) == 1
    )


def _title_closeness(topic: ProposedTopic, page: _Page) -> float:
    asked = _compared_words(topic, topic.title)
    name = _QUALIFIER.sub("", page.title) if topic.kind == "person" else page.title
    titled = _compared_words(topic, name)
    if any(word in _COUNTRY_WORDS and not _found_in(word, asked) for word in titled):
        return 0.0
    covered, wanted = _share(asked, titled), _share(titled, asked)
    if topic.kind == "person":
        needed = 1.0
    else:
        needed = MIN_BROADER_SHARE if wanted == 1 else MIN_SEARCH_SHARE
    if min(covered, wanted) >= needed:
        return min(covered, wanted)
    return DESCRIBED_CLOSENESS if _described_as_asked(topic, page, asked) else 0.0


def _search_match(lookup: _Lookup, topic: ProposedTopic, article: _Article) -> tuple[_Page, list[str]] | None:
    pages = _pages_by_search(lookup, topic.title)
    closeness = {page.page_id: _title_closeness(topic, page) for page in pages}
    for page in sorted(pages, key=lambda item: -closeness[item.page_id]):
        if closeness[page.page_id]:
            matched = _same_subject(topic, page, article)
            if matched is not None:
                return page, matched
    return None


def _references(client: httpx.Client, page: _Page) -> ReferenceCount | None:
    parsed = _ask(client, action="parse", pageid=str(page.page_id), prop="externallinks").get("parse")
    links = parsed.get("externallinks") if isinstance(parsed, dict) else None
    return count_references(links) if isinstance(links, list) else None


def _page_text(client: httpx.Client, page: _Page) -> str:
    try:
        found = _query(
            _ask(
                client,
                action="query",
                prop="extracts|revisions",
                rvprop="ids",
                explaintext="1",
                exsectionformat="wiki",
                pageids=str(page.page_id),
            )
        )
        raw = found["pages"][0]
        return _clean(raw["extract"]) if raw["revisions"][0]["revid"] == page.revision_id else ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise WikipediaError("unexpected response") from None


@dataclass(frozen=True)
class _Block:
    path: tuple[str, ...]
    text: str


def _blocks(text: str) -> list[_Block]:
    found: list[_Block] = []
    open_headings: list[tuple[int, str]] = []
    for line in _BROKEN_LINE.sub(" ", text).split("\n"):
        mark = _HEADING.match(line)
        if mark:
            while open_headings and open_headings[-1][0] >= len(mark[1]):
                open_headings.pop()
            open_headings.append((len(mark[1]), mark[2]))
        elif len(line) >= MIN_LINE_CHARS:
            path = tuple(heading for _, heading in open_headings)
            if not any(_SKIPPED_SECTION.search(heading) or instruction_spans(heading) for heading in path):
                found.append(_Block(path, line))
    return found


@dataclass(frozen=True)
class _Sentence:
    paragraph: int
    text: str


def _usable_sentences(text: str) -> tuple[list[_Sentence], int]:
    return _sentences_of(_BROKEN_LINE.sub(" ", text).split("\n"))


def _sentences_of(lines: list[str]) -> tuple[list[_Sentence], int]:
    joined = PARAGRAPH_SEPARATOR.join(line for line in lines if line.strip())
    instructions = instruction_spans(joined)
    kept, skipped = [], 0
    paragraph, counted = 0, 0
    for start, end in sentence_spans(joined):
        while (found := joined.find(PARAGRAPH_SEPARATOR, counted, start)) >= 0:
            paragraph, counted = paragraph + 1, found + len(PARAGRAPH_SEPARATOR)
        if touches_instruction(instructions, start, end):
            skipped += 1
        else:
            kept.append(_Sentence(paragraph, joined[start:end]))
    return kept, skipped


def _paragraphs(sentences: list[_Sentence], limit: int) -> tuple[list[str], bool]:
    found: dict[int, list[str]] = {}
    size = 0
    for sentence in sentences:
        size += len(sentence.text) + 1
        if size > limit:
            return [" ".join(part) for part in found.values()], True
        found.setdefault(sentence.paragraph, []).append(sentence.text)
    return [" ".join(part) for part in found.values()], False


def _short_summary(sentences: list[_Sentence]) -> tuple[str, int]:
    first = sentences[0].text
    if len(first) > MAX_SENTENCE_CHARS:
        return first[:MAX_SENTENCE_CHARS].rsplit(" ", 1)[0] + " …", 1
    used, size = 1, len(first)
    for sentence in sentences[1:MAX_SUMMARY_SENTENCES]:
        size += len(sentence.text) + 1
        if size > MAX_SUMMARY_CHARS:
            break
        used += 1
    return " ".join(sentence.text for sentence in sentences[:used]), used


def _terms(text: str) -> set[str]:
    return {
        stem(word.value)
        for word in split_words(_POSSESSIVE.sub("", text))
        if len(word.value) >= 3 and not word.value.isdigit() and word.value not in FUNCTION_WORDS
    } - _WEAK_WORDS


@dataclass(frozen=True)
class _Passage:
    block: int
    at: int
    text: str
    terms: frozenset[str]
    year: int | None


def _latest_year(text: str, ceiling: int) -> int | None:
    return max((int(year) for year in _YEAR.findall(text) if int(year) <= ceiling), default=None)


def _recency(year: int | None, article_year: int) -> float:
    if year is None:
        return 1.0
    return 1.0 + RECENCY_WEIGHT * max(0.0, 1.0 - max(0, article_year - year) / RECENT_YEARS)


def _stands_alone(sentence: str) -> bool:
    return bool(_SENTENCE_END.search(sentence)) and not _POINTS_ELSEWHERE.search(sentence)


def _passages(blocks: list[_Block], sentences: list[_Sentence], bearing: set[str], article_year: int) -> list[_Passage]:
    found = []
    grouped: dict[int, list[str]] = {}
    for sentence in sentences:
        grouped.setdefault(sentence.paragraph, []).append(sentence.text)
    reached: dict[str, int] = {}
    for number, lines in grouped.items():
        section = next(iter(blocks[number].path), "")
        headed = _latest_year(" ".join(blocks[number].path).replace("present", str(article_year)), article_year)
        for at in range(len(lines)):
            if (at and _LEANS_BACK.match(lines[at])) or not _stands_alone(lines[at]):
                continue
            text = lines[at]
            for line in lines[at + 1 :]:
                if len(text) + len(line) + 1 > PASSAGE_CHARS or not _stands_alone(line):
                    break
                text = f"{text} {line}"
            if len(text) > MAX_HISTORY_CHARS:
                continue
            earlier = _latest_year(" ".join(lines[:at]), article_year) or headed or reached.get(section)
            year = _latest_year(text, article_year) or earlier
            found.append(_Passage(number, at, text, frozenset(_terms(text) & bearing), year))
        last = _latest_year(" ".join(lines), article_year)
        if section and last:
            reached[section] = last
    return found


def _word_weights(blocks: list[_Block], bearing: set[str], article: _Article) -> dict[str, float]:
    spread = Counter(term for block in blocks for term in _terms(block.text) & bearing)
    headline = {stem(word) for word in article.headline}
    return {
        term: (math.log((len(blocks) + 1) / (count + 1)) + BASE_WORD_WEIGHT) * (NAME_WEIGHT if term in article.names else 1.0)
        + (HEADLINE_BONUS if term in headline else 0.0)
        for term, count in spread.items()
    }


def _bearing_passages(passages: list[_Passage], weights: dict[str, float], article_year: int) -> list[_Passage]:
    def weight(passage: _Passage, covered: set[str]) -> float:
        return sum(weights.get(term, 0.0) * (REPEATED_WORD_SHARE if term in covered else 1.0) for term in passage.terms)

    left = [item for item in passages if len(item.terms) >= MIN_BEARING_WORDS and weight(item, set()) >= MIN_BEARING_WEIGHT]
    if any(item.year is not None and article_year - item.year < RECENT_YEARS for item in left):
        left = [item for item in left if item.year is None or article_year - item.year < OLD_YEARS]
    best_score = max((weight(item, set()) * _recency(item.year, article_year) for item in left), default=0.0)
    left = [item for item in left if weight(item, set()) * _recency(item.year, article_year) >= MIN_SHARE_OF_BEST * best_score]
    chosen: list[_Passage] = []
    covered: set[str] = set()
    size = 0
    while left and len(chosen) < HISTORY_PASSAGES:
        left = [item for item in left if size + len(item.text) + 1 <= MAX_HISTORY_CHARS]
        left = [item for item in left if all(item.block != other.block and item.text != other.text for other in chosen)]
        if not left:
            break
        best = max(left, key=lambda item: (weight(item, covered) * _recency(item.year, article_year), -item.block, -item.at))
        chosen.append(best)
        covered |= best.terms
        size += len(best.text) + 1
    return sorted(chosen, key=lambda item: (item.block, item.at))


def _headings(names: list[str]) -> str:
    kept: list[str] = []
    for name in dict.fromkeys(names):
        if len("; ".join([*kept, name])) <= MAX_TITLE_CHARS:
            kept.append(name)
    return "; ".join(kept) or names[0][:MAX_TITLE_CHARS]


def _is_history_section(heading: str) -> bool:
    return bool(_HISTORY_HEADING.search(heading)) and not _OTHER_HISTORY.search(heading)


def _latest_of_history(blocks: list[_Block], sentences: list[_Sentence]) -> tuple[str, list[str], bool] | None:
    heading = next((block.path[0] for block in blocks if block.path and _is_history_section(block.path[0])), None)
    if heading is None:
        return None
    within = [item for item in sentences if blocks[item.paragraph].path[:1] == (heading,)]
    if not within:
        return None
    first, size = len(within), 0
    for number in reversed(list(dict.fromkeys(item.paragraph for item in within))):
        lines = [at for at, item in enumerate(within) if item.paragraph == number]
        size += sum(len(within[at].text) + 1 for at in lines)
        if size > MAX_HISTORY_CHARS:
            break
        first = lines[0]
    if first == len(within):
        last = within[-1].paragraph
        told, _ = _paragraphs([item for item in within if item.paragraph == last], MAX_HISTORY_CHARS)
        return (heading[:MAX_TITLE_CHARS], told, True) if told else None
    told, _ = _paragraphs(within[first:], MAX_HISTORY_CHARS)
    return (heading[:MAX_TITLE_CHARS], told, first > 0) if told else None


def _history(text: str, page: _Page, article: _Article, shown: str) -> tuple[tuple[str, list[str], bool] | None, int]:
    blocks = _blocks(text)
    sentences, _ = _sentences_of([block.text for block in blocks if not block.path])
    body_sentences, skipped = _sentences_of([block.text for block in blocks if block.path])
    lead = sum(not block.path for block in blocks)
    sentences = [item for item in sentences if item.text not in shown]
    sentences += [_Sentence(item.paragraph + lead, item.text) for item in body_sentences]
    bearing = (set(article.stems) & _terms(article.folded)) - _terms(page.title)
    passages = _passages(blocks, sentences, bearing, article.year)
    chosen = _bearing_passages(passages, _word_weights(blocks, bearing, article), article.year)
    if not chosen:
        return _latest_of_history(blocks, sentences), skipped
    names = [blocks[item.block].path[-1] if blocks[item.block].path else INTRODUCTION for item in chosen]
    return (_headings(names), [item.text for item in chosen], True), skipped


def reference_wording(count: ReferenceCount | None) -> tuple[str, str | None]:
    if count is None:
        return "Lumen could not count this page's links to outside sites.", None
    if not count.total:
        return "Lumen found no links to outside sites to count on this page.", None
    if not count.government:
        return f"Of {count.total} outside links counted on this page, 0 go to government sites that Lumen recognizes.", None
    named = ", ".join(f"{country} {number}" for country, number in count.by_country[:3])
    others = sum(number for _, number in count.by_country[3:])
    listed = f"{named}, others {others}" if others else named
    note = f"Of {count.total} outside links counted on this page, {count.government} go to government sites ({listed})."
    country, most = count.by_country[0]
    if most <= GOVERNMENT_SHARE * count.total:
        return note, None
    return note, f"More than a third of the outside links counted go to government sites of one country: {country}. Read it with that in mind."


def _topic(
    kind: Kind, page: _Page, matched: list[str], count: ReferenceCount | None, text: str | None, article: _Article
) -> BackgroundTopic | None:
    sentences, skipped = _usable_sentences(page.lead)
    if not sentences:
        return None
    summary, used = _short_summary(sentences)
    more, cut = _paragraphs(sentences[used:], MAX_MORE_CHARS)
    history, refused = _history(text, page, article, " ".join([summary, *more])) if text else (None, 0)
    heading, told, shortened = history or (None, [], False)
    cut, skipped = cut or shortened, skipped + refused
    note, warning = reference_wording(count)
    return BackgroundTopic(
        kind=kind,
        title=page.title,
        description=page.description,
        summary=summary,
        more=more,
        history_heading=heading,
        history=told,
        shortened=cut or summary.endswith("…"),
        url=f"https://{WIKIPEDIA_HOST}/wiki/{quote(page.title.replace(' ', '_'), safe='')}",
        version_url=f"https://{WIKIPEDIA_HOST}/w/index.php?oldid={page.revision_id}",
        revision_id=page.revision_id,
        last_edited=page.last_edited,
        matched_words=matched[:MAX_WORDS_LISTED],
        references=count.total if count else None,
        government_references=count.government if count else None,
        government_by_country=[CountryReferences(country=name, count=number) for name, number in count.by_country] if count else [],
        reference_note=note,
        reference_warning=warning,
        instruction_like_skipped=skipped,
    )


def _in_headline(topic: ProposedTopic, article: _Article) -> float:
    return _share(_key_words(topic.title), article.headline)


def _main_subject(topics: list[ProposedTopic], article: _Article) -> list[ProposedTopic]:
    issues = [topic for topic in topics if topic.kind == "issue" and _in_headline(topic, article) >= MIN_HEADLINE_SHARE]
    if issues:
        return [max(issues, key=lambda topic: _in_headline(topic, article))]
    first = topics[0]
    named = [word for word in _key_words(_POSSESSIVE.sub("", first.mention)) if stem(word) in article.names]
    return [first] if any(word in article.headline for word in named) else []


def _named_in_passing(topic: ProposedTopic, article: _Article) -> bool:
    spoken = article.folded.split()
    named = [word for word in _key_words(topic.title) if stem(word) in article.names]
    return not any(word in article.headline or spoken.count(word) >= MIN_MENTIONS for word in named)


def _in_order(topics: list[ProposedTopic], article: _Article) -> list[ProposedTopic]:
    leading = _main_subject(topics, article)
    for topic in topics:
        if topic.kind == "issue" and topic not in leading and sum(item.kind == "issue" for item in leading) < ISSUES_FIRST:
            leading.append(topic)
    others = [topic for topic in topics if topic not in leading]
    return [*leading, *sorted(others, key=lambda topic: _named_in_passing(topic, article))]


def _choose(
    lookup: _Lookup, topics: list[ProposedTopic], article: _Article, rejected: list[RejectedTopic]
) -> list[tuple[Kind, _Page, list[str]]]:
    direct = _pages_by_title(lookup, [topic.title for topic in topics])
    matches: dict[str, tuple[_Page, list[str]] | None] = {}
    for topic in topics:
        page = direct.get(topic.title)
        words = _same_subject(topic, page, article) if page else None
        matches[topic.title] = (page, words) if page and words is not None else None
    missing = [topic for topic in topics if matches[topic.title] is None]
    searches = [_lookup_pool.submit(_search_match, lookup, topic, article) for topic in missing]
    unanswered = set()
    for topic, pending in zip(missing, searches, strict=True):
        known = len(lookup.problems)
        matches[topic.title] = lookup.answer(pending)
        if len(lookup.problems) > known:
            unanswered.add(topic.title)
    chosen: list[tuple[Kind, _Page, list[str]]] = []
    for topic in topics:
        match = matches[topic.title]
        if match is None:
            reason = "lookup_failed" if topic.title in unanswered else "no_matching_page"
            rejected.append(RejectedTopic(title=topic.title, reason=reason))
        elif any(page.page_id == match[0].page_id for _, page, _ in chosen):
            rejected.append(RejectedTopic(title=topic.title, reason="repeated"))
        elif len(chosen) >= MAX_TOPICS:
            rejected.append(RejectedTopic(title=topic.title, reason="over_limit"))
        else:
            chosen.append((topic.kind, *match))
    return chosen


def look_up_background(
    document_id: str,
    store: Store,
    llm: LLMClient,
    *,
    model: str | None = None,
    effort: Effort | None = None,
    client: httpx.Client | None = None,
) -> BackgroundRun:
    article = _read_article(load_document(document_id, store))
    prompt = load_prompt(PROMPT_ID)
    output, call = llm.structured(
        prompt=prompt,
        user_content=_user_content(article),
        schema=ProposedTopics,
        model=model,
        effort=effort or DEFAULT_EFFORT,
    )
    rejected: list[RejectedTopic] = []
    wanted: dict[str, ProposedTopic] = {}
    for proposal in output.topics[:MAX_PROPOSALS]:
        topic = proposal.model_copy(update={"title": " ".join(proposal.title.replace("_", " ").split())})
        if not _is_grounded(topic, article):
            rejected.append(RejectedTopic(title=topic.title[:MAX_TITLE_CHARS], reason="not_in_article"))
        else:
            wanted.setdefault(topic.title, topic)
    owned = default_client() if client is None else None
    lookup = _Lookup(client or owned)
    topics: list[BackgroundTopic] = []
    reason: Reason | None = None if wanted else "no_topics"
    started = time.monotonic()
    try:
        if wanted:
            chosen = _choose(lookup, _in_order(list(wanted.values()), article), article, rejected)
            counts = [_lookup_pool.submit(_references, lookup.client, page) for _, page, _ in chosen]
            texts = [_lookup_pool.submit(_page_text, lookup.client, page) for _, page, _ in chosen]
            for (kind, page, words), count, text in zip(chosen, counts, texts, strict=True):
                found = _topic(kind, page, words, lookup.answer(count), lookup.answer(text), article)
                topics.extend([found] if found else [])
            reason = None if topics else "wikipedia_failed" if lookup.problems else "no_pages"
    except WikipediaError as exc:
        lookup.problems.append(str(exc))
        reason = "wikipedia_failed"
    finally:
        if owned is not None:
            owned.close()
    result = BackgroundContext(
        status="looked_up" if topics else "not_looked_up",
        reason=reason,
        incomplete=bool(lookup.problems),
        summary=EXPLANATIONS[reason] if reason else f"{FOUND} {PARTIAL}" if lookup.problems else FOUND,
        topics=topics,
        sent_titles=lookup.sent,
        looked_up_at=datetime.now(timezone.utc),
        model=call.served_model,
        prompt_id=prompt.prompt_id,
        prompt_version=prompt.version,
        model_latency_ms=call.latency_ms,
        model_cost_usd=call.cost_usd,
        lookup_ms=int((time.monotonic() - started) * 1000) if wanted else None,
    )
    problem = "; ".join(dict.fromkeys(lookup.problems)) or None
    return _persist(store, document_id, result, rejected, [call], prompt.sha256, problem)


def record_failed_background(
    store: Store,
    document_id: str,
    reason: Reason,
    code: str,
    *,
    model: str | None = None,
    effort: Effort | None = None,
) -> BackgroundRun:
    prompt = load_prompt(PROMPT_ID)
    result = BackgroundContext(
        status="not_looked_up",
        reason=reason,
        incomplete=True,
        summary=EXPLANATIONS[reason],
        looked_up_at=datetime.now(timezone.utc),
        prompt_id=prompt.prompt_id,
        prompt_version=prompt.version,
    )
    tried = {"requested_model": model, "effort": effort or DEFAULT_EFFORT}
    return _persist(store, document_id, result, [], [], prompt.sha256, code, tried)


def _persist(
    store: Store,
    document_id: str,
    result: BackgroundContext,
    rejected: list[RejectedTopic],
    calls: list[LLMCallRecord],
    prompt_sha256: str,
    problem: str | None,
    tried: dict[str, str | None] | None = None,
) -> BackgroundRun:
    run = BackgroundRun(
        run_id="pending",
        subject_document_id=document_id,
        result=result,
        rejected=rejected,
        llm_calls=calls,
        created_at=result.looked_up_at,
    )
    digest = sha256(canonical_json(run.model_dump(mode="json")).encode("utf-8")).hexdigest()
    run_id = f"bg-{digest[:16]}"
    run = run.model_copy(update={"run_id": run_id, "result": result.model_copy(update={"run_id": run_id})})
    store.put_record(RECORD_KIND, run_id, run.model_dump(mode="json"), subject_id=document_id)
    counts = {
        "topics": len(result.topics),
        "rejected": len(rejected),
        "instruction_like_skipped": sum(topic.instruction_like_skipped for topic in result.topics),
    }
    references = [(RECORD_KIND, run_id), *(("llm_call", call.call_id) for call in calls)]
    store.append_event(
        operation=EVENT_OPERATION if problem is None else FAILED_OPERATION,
        reason=(
            "Looked up background on the article's people and issues in Wikipedia and kept its exact words."
            if problem is None
            else "The lookup of background did not complete."
        ),
        input_payload={"document_id": document_id, "sent_titles": result.sent_titles},
        output_payload={"run_id": run_id, "status": result.status, **counts},
        subject_id=document_id,
        metadata={
            "run_id": run_id,
            "status": result.status,
            "status_reason": result.reason,
            "background_rule_version": result.rule_version,
            **counts,
            **({"code": problem} if problem else {}),
            **(tried or {}),
            "contacted_host": WIKIPEDIA_HOST if result.sent_titles else None,
            "sent_titles": result.sent_titles,
            "pages": [{"title": topic.title, "revision_id": topic.revision_id} for topic in result.topics],
            "prompt_id": result.prompt_id,
            "prompt_version": result.prompt_version,
            "llm_call_ids": [call.call_id for call in calls],
            "model_latency_ms": result.model_latency_ms,
            "estimated_cost_usd": result.model_cost_usd,
            "lookup_ms": result.lookup_ms,
            "record_refs": [
                store.record_ref(kind, record_id)
                for kind, record_id in references
                if store.record_sha256(kind, record_id) is not None
            ],
        },
        model_version=result.model or "none",
        prompt_hash=prompt_sha256,
    )
    return run


def _finished(run: BackgroundRun) -> bool:
    return not run.result.incomplete and run.result.reason in (None, "no_topics", "no_pages")


def _stored_runs(store: Store, document_id: str) -> dict[str, BackgroundRun]:
    runs = (BackgroundRun.model_validate(item) for item in store.list_records(RECORD_KIND, subject_id=document_id))
    return {run.run_id: run for run in runs}


def latest_background(store: Store, document_id: str) -> BackgroundRun | None:
    runs = _stored_runs(store, document_id)
    for event in reversed(store.events(subject_id=document_id) if runs else []):
        if event.operation in (EVENT_OPERATION, FAILED_OPERATION) and event.metadata.get("run_id") in runs:
            return runs[event.metadata["run_id"]]
    return next(reversed(runs.values()), None)


def reusable_background(
    store: Store, document_id: str, model: str | None, effort: Effort | None, any_model: bool = False
) -> BackgroundRun | None:
    prompt_sha256 = load_prompt(PROMPT_ID).sha256
    now = datetime.now(timezone.utc)
    for run in reversed(_stored_runs(store, document_id).values()):
        if not _finished(run) or run.result.rule_version != RULE_VERSION or now - run.created_at > REUSE_FOR:
            continue
        if all(
            (any_model or call.requested_model == model)
            and call.params.get("effort") == (effort or DEFAULT_EFFORT)
            and call.prompt_sha256 == prompt_sha256
            for call in run.llm_calls
        ):
            return _keep_current(store, run)
    return None


def _keep_current(store: Store, run: BackgroundRun) -> BackgroundRun:
    with _persist_lock:
        current = latest_background(store, run.subject_document_id)
        if current is None or current.run_id != run.run_id:
            store.append_event(
                operation=EVENT_OPERATION,
                reason="Reused a stored background lookup, which makes it the current one.",
                input_payload={"document_id": run.subject_document_id},
                output_payload={"run_id": run.run_id},
                subject_id=run.subject_document_id,
                metadata={
                    "run_id": run.run_id,
                    "status": run.result.status,
                    "background_rule_version": run.result.rule_version,
                    "reused": True,
                    "record_refs": [store.record_ref(RECORD_KIND, run.run_id)],
                },
                model_version=run.result.model or "none",
                prompt_hash=run.llm_calls[0].prompt_sha256 if run.llm_calls else "none",
            )
    return run
