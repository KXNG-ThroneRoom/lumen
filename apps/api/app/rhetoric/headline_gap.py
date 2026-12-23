from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256

from ..audit import canonical_json
from ..claims.extract import reads_as_reported_speech
from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS, SourceVocabulary, content_words
from ..claims.matching import sentence_spans, tolerant_normalize
from ..claims.signals import has_anonymous_attribution, unnamed_source_span
from ..evidence.language import Quantity, Reading, read
from .speech import REPORTING_VERBS
from .types import MAX_GAP_SPAN_CHARS, GapType, HeadlineBodyGap

MAX_NUMBER_GAPS = 10
MAX_ENTITY_GAPS = 5
MAX_SENTENCE_CHARS = 2000
MIN_SHARED_TERMS = 2
MIN_SHARED_SHARE = 0.5
COVERED_SHARE = 0.75
ANSWERED_SHARE = 0.6
MEASURE_MARGIN = 0.03
AT_LEAST_MARGIN = 0.25

NUMBER_TEXT = "The headline gives this figure, and no matching figure was found in the article text."
UNNAMED_TEXT = (
    "The headline states this directly. A matching sentence in the article text credits it to unnamed sources, or marks it "
    "as reported or alleged."
)
OPPOSING_TEXT = (
    "The headline states this directly. A matching sentence in the article text credits it to a speaker from an opposing side."
)
QUESTION_TEXT = "The headline asks a question. No sentence in the opening paragraph was found that answers it directly."
CONDITION_TEXT = (
    "The headline states an outcome without a condition. A matching sentence in the article text says it depends on "
    "something else or is only possible."
)
ENTITY_TEXT = "The headline uses this name, and it was not found in the article text."

_BLOCK_LABEL = re.compile(r"^\s*(?:breaking(?:\s+news)?|update[ds]?|exclusive|watch|live|just\s+in|developing)\s*[:|–—-]\s*", re.I)
_REPORTED_HEADLINE = re.compile(
    r"\b(?:say|says|said|tells?|told|claims?|claimed|alleg\w+|accus\w+|warn\w*|according\s+to|report(?:s|ed|edly)?|sources?|"
    r"officials?|insiders?|suspected|suspect|apparent(?:ly)?|likely|might|could|would|possibl[ey]|rumou?r\w*|believed?|"
    r"fears?|feared|suggests?|argues?|denies|denied|vows?|predicts?|purported(?:ly)?|supposed(?:ly)?)\b"
    r"|(?<!\bin\s)(?<!since\s)(?<!until\s)\bmay\b|[?\"“”‘]|(?<!\w)'(?=\w)",
    re.I,
)
_COLON_CREDIT = re.compile(
    r"^\s*(?:[A-Z][\w.’'-]*\s*){1,3}:\s|:\s*(?:[A-Z][\w.’'-]*\s*){1,3}$|\s[–—-]\s(?:police|officials|report|sources|study|poll)\s*$"
)
_CONDITIONAL_HEADLINE = re.compile(
    r"\b(?:if|unless|might|could|would|should|pending|proposed|proposal|proposes?|plans?\s+to|planned|planning|seeks?|aims?|"
    r"wants?|considers?|considering|weighs?|expected|likely|possibl[ey]|potential(?:ly)?|hopes?|set\s+to|calls?\s+for|urges?|"
    r"poised|threatens?|eyes)\b|(?<!\bin\s)(?<!since\s)(?<!until\s)\bmay\b|\?",
    re.I,
)
_CONDITION = re.compile(
    r"(?<!\bas )(?<!\beven )(?<!\bonly )(?<!\bask )(?<!\basks )(?<!\basked )(?<!\bsee )(?<!\bknow )(?<!\bwonder )(?<!\bdetermine )"
    r"\b(?i:if)\b(?!\s+(?:any|not|anything|ever)\b)"
    r"|\b(?i:unless|pending|contingent\s+(?:on|upon)|subject\s+to|provided\s+that|depends?\s+on|conditional\s+(?:on|upon))\b"
    r"|\b(?i:would|will|must|still)\s+(?:first\s+)?(?i:requires?|needs?|have\s+to\s+(?:pass|be))\b"
    r"|\b(?i:could|might)\b(?!\s+not\b)|\bmay\b(?!\s+not\b)"
)
_HEDGED = re.compile(r"\bmay\b|\b(?i:might|could|possibly|suspected|reportedly|allegedly|believed|apparently|supposedly|purportedly)\b")
_YES_NO = re.compile(
    r"^\W*(?:so\s+|but\s+|and\s+)?(?:is|are|was|were|am|do|does|did|can|could|will|would|should|shall|has|have|had|may|might|must|"
    r"isn['’]t|aren['’]t|wasn['’]t|didn['’]t|doesn['’]t|don['’]t|can['’]t|won['’]t|what\s+if|why)\b",
    re.I,
)
_OPEN_QUESTION = re.compile(r"^\W*(?:who|whom|whose|what|when|where|which|how)\b", re.I)
_UNSETTLED = re.compile(
    r"\b(?:unclear|unknown|whether|uncertain|not\s+(?:yet\s+)?(?:known|clear|certain)|yet\s+to|remains?\s+(?:to\s+be|open|unanswered)|"
    r"investigating|questions?|wonder\w*|debat\w+|asking|asks?|asked|no\s+one\s+knows|might|could|possibly|perhaps|maybe)\b|\?",
    re.I,
)
_DIRECT_ANSWER = re.compile(r"^\W*(?:yes|no)\b\s*[,.:;!—–-]", re.I)
_OPPOSITION = re.compile(r"\b(?:rivals?|opponents?|opposition|challengers?|critics?|adversar(?:y|ies))\b", re.I)
_PARTY = re.compile(
    r"\b(?P<name>Party\s+[A-Z]\b|[A-Z][\w-]+\s+Party\b|Republicans?|GOP|Democrats?|Democratic|Labour|Conservatives?|Tory|"
    r"Tories|Liberal\s+Democrats?|Lib\s+Dems?|Liberals?|Libertarians?|Greens)\b"
)
_PARTY_ALIASES = {
    "gop": "republican", "democratic": "democrat", "tory": "conservative", "tories": "conservative", "lib dem": "liberal democrat",
}
_REPORTS = re.compile(rf"\b{REPORTING_VERBS}\b", re.I)
_LIST_HEADLINE = re.compile(
    r"^\W*(?:the\s+)?(?:top\s+)?\S+\s+(?:\w+\s+)?(?:things|ways|reasons|takeaways|facts|questions|tips|charts|lessons|myths)\b", re.I
)
_COLLECTIVE = re.compile(r"\b(?:a|one)\s+(hundred|thousand|million|billion)\b", re.I)
_COLLECTIVE_VALUES = {"hundred": 1e2, "thousand": 1e3, "million": 1e6, "billion": 1e9}
_HALF = re.compile(r"\bhalf\b", re.I)
_PRECISION = re.compile(r"\d[\d,]*(?:\.(\d+))?\s*(thousand|million|billion|trillion|bn|k|m)?", re.I)
_SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9, "trillion": 1e12}
_ALIASES = {"UK": ("british", "britain"), "US": ("american", "america"), "USA": ("american", "america"), "EU": ("european",)}
_NOT_NAMES = frozenset(
    "breaking update updated exclusive watch live video photos opinion analysis explainer factbox monday tuesday wednesday "
    "thursday friday saturday sunday january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec mr mrs ms dr tv ceo cfo ai pm am".split()
)


def _terms(reading: Reading) -> frozenset[str]:
    return reading.keys | {f"axis:{item.axis}:{item.sign}" for item in reading.axes}


@dataclass(frozen=True)
class _Sentence:
    text: str
    position: int

    @cached_property
    def reading(self) -> Reading:
        return read(self.text)

    @cached_property
    def terms(self) -> frozenset[str]:
        return _terms(self.reading)

    @cached_property
    def unnamed(self) -> bool:
        return has_anonymous_attribution(self.text, identified_speaker=None)

    @cached_property
    def reported(self) -> bool:
        return self.unnamed or reads_as_reported_speech(self.text)

    @cached_property
    def condition(self) -> re.Match[str] | None:
        return _CONDITION.search(self.text)

    @cached_property
    def hedged(self) -> bool:
        return bool(_HEDGED.search(self.text))


@dataclass(frozen=True)
class _Pair:
    headline: str
    body: str
    sentences: list[_Sentence]
    lede: list[_Sentence]

    @cached_property
    def reading(self) -> Reading:
        return read(self.headline)

    @cached_property
    def terms(self) -> frozenset[str]:
        return _terms(self.reading)

    def shared(self, sentence: _Sentence) -> frozenset[str]:
        return self.terms & sentence.terms

    def matches(self, sentence: _Sentence) -> bool:
        shared = len(self.shared(sentence))
        return shared >= min(MIN_SHARED_TERMS, len(self.terms)) and shared >= MIN_SHARED_SHARE * len(self.terms) and shared > 0

    def stated_plainly(self, wanted: frozenset[str], plain: Callable[[_Sentence], bool]) -> bool:
        for sentence in self.sentences:
            shared = self.shared(sentence)
            if plain(sentence) and (shared >= wanted or len(shared) >= COVERED_SHARE * len(self.terms)):
                return True
        return False


def _same_wording(left: str, right: str) -> bool:
    def words(value: str) -> str:
        return " ".join(re.findall(r"\w+", tolerant_normalize(value).casefold()))

    return words(left) == words(right)


def _load(headline: str, body_text: str) -> _Pair | None:
    title = _BLOCK_LABEL.sub("", headline.split(" | ")[0]).strip()
    spans = [(start, end) for start, end in sentence_spans(body_text) if not _same_wording(body_text[start:end], title)]
    if not title or not spans:
        return None
    sentences = [_Sentence(body_text[start : min(end, start + MAX_SENTENCE_CHARS)], start) for start, end in spans]
    cut = body_text.find("\n\n", spans[0][0])
    lede = [item for item in sentences if cut == -1 or item.position < cut]
    return _Pair(title, body_text, sentences, lede)


def _clip(text: str, cue: int = 0) -> str:
    if len(text) <= MAX_GAP_SPAN_CHARS:
        return text
    start = 0
    if cue > MAX_GAP_SPAN_CHARS // 2:
        start = cue - MAX_GAP_SPAN_CHARS // 3
        space = text.find(" ", start, cue)
        start = space + 1 if space != -1 else start
    end = min(len(text), start + MAX_GAP_SPAN_CHARS)
    if end < len(text):
        space = text.rfind(" ", start + MAX_GAP_SPAN_CHARS // 2, end)
        end = space if space != -1 else end
    return text[start:end].strip()


def _gap(kind: GapType, headline_span: str, body_span: str | None, explanation: str) -> HeadlineBodyGap:
    identity = canonical_json([kind, headline_span, body_span])
    return HeadlineBodyGap(
        gap_id="gap-" + sha256(identity.encode("utf-8")).hexdigest()[:16],
        gap_type=kind,
        headline_span=headline_span,
        body_span=body_span,
        explanation=explanation,
    )


def _whole(pair: _Pair) -> str:
    return _clip(pair.headline)


def _closest(pair: _Pair, sentences: list[_Sentence], prefer: Callable[[_Sentence], bool] = lambda item: False) -> _Sentence | None:
    related = [item for item in sentences if pair.shared(item)]
    return max(related, key=lambda item: (prefer(item), len(pair.shared(item)), -item.position), default=None)


def _is_identifier(reading: Reading, index: int) -> bool:
    at = reading.pieces[index].start
    return bool(re.search(r"[A-Za-z][-‑–]\s?\Z", reading.text[:at]))


def _point(item: Quantity) -> float:
    low, high = item.base
    if low == float("-inf"):
        return high
    return low if high == float("inf") else (low + high) / 2


def _step(item: Quantity) -> float:
    found = _PRECISION.search(item.shown)
    if found is None:
        return 0.0
    scale = _SCALES.get((found.group(2) or "").casefold(), 1.0)
    return 10.0 ** -len(found.group(1) or "") * scale * (item.measure.factor if item.measure else 1.0)


def _same_unit(wanted: Quantity, other: Quantity) -> bool:
    if wanted.unit == other.unit:
        return True
    bare = {item.unit for item in (wanted, other) if item.unit == "count" and item.head is None}
    return bool(bare)


def _same_figure(wanted: Quantity, other: Quantity) -> bool:
    if wanted.unit.startswith("pair:") or other.unit.startswith("pair:"):
        return wanted.unit == other.unit
    if not _same_unit(wanted, other):
        return False
    low, high = wanted.base
    value = _point(other)
    if high == float("inf"):
        return low * (1 - 1e-9) <= value <= low * (1 + AT_LEAST_MARGIN)
    if low == float("-inf"):
        return high * (1 - AT_LEAST_MARGIN) <= value <= high * (1 + 1e-9)
    margin = 0.5 * _step(wanted) if wanted.unit != "count" or _step(wanted) != 1 else 0.0
    if wanted.measure is not None:
        margin = max(margin, MEASURE_MARGIN * abs(high))
    return low - margin - 1e-9 <= value <= high + margin + 1e-9


def _in_words(wanted: Quantity, body: str) -> bool:
    if wanted.unit == "percent" and _point(wanted) == 50 and _HALF.search(body):
        return True
    values = {_COLLECTIVE_VALUES[match.group(1).casefold()] for match in _COLLECTIVE.finditer(body)}
    return _point(wanted) in values


def _number_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    figures = [item for sentence in pair.sentences for item in sentence.reading.quantities]
    dates = {item.value for sentence in pair.sentences for item in sentence.reading.dates}
    missing: list[tuple[str, str]] = []
    listed = bool(_LIST_HEADLINE.search(pair.headline))
    for position, item in enumerate(pair.reading.quantities):
        value = _point(item)
        if listed and position == 0 and item.unit == "count":
            continue
        if _is_identifier(pair.reading, item.index) or (item.unit == "count" and (value == 1 or f"{value:g}" in dates)):
            continue
        if not any(_same_figure(item, other) for other in figures) and not _in_words(item, pair.body):
            missing.append((item.shown.strip(), item.unit))
    for date in pair.reading.dates:
        if date.unit == "year" and not re.search(rf"(?<!\d){date.value}(?!\d)", pair.body):
            missing.append((date.value, "year"))
    gaps = []
    for shown, unit in list(dict.fromkeys(missing))[:MAX_NUMBER_GAPS]:

        def has_unit(sentence: _Sentence, unit: str = unit) -> bool:
            found = {item.unit for item in (*sentence.reading.quantities, *sentence.reading.dates)}
            return unit in found

        closest = _closest(pair, pair.sentences, has_unit)
        gaps.append(_gap("number_mismatch", _clip(shown), _clip(closest.text) if closest else None, NUMBER_TEXT))
    return gaps


def _party(name: str) -> str:
    folded = " ".join(name.casefold().split())
    folded = _PARTY_ALIASES.get(folded, folded)
    return _PARTY_ALIASES.get(folded.removesuffix("s"), folded if folded.startswith("party ") else folded.removesuffix("s"))


def _parties(text: str) -> set[str]:
    return {_party(match["name"]) for match in _PARTY.finditer(text)}


def _speaks_against(pair: _Pair, sentence: _Sentence) -> bool:
    verb = _REPORTS.search(sentence.text)
    if verb is None or not reads_as_reported_speech(sentence.text):
        return False
    inverted = bool(re.search(r"[,?!\"”’']\s*\Z", sentence.text[: verb.start()]))
    if inverted:
        speaker, content = sentence.text[verb.end() :], sentence.text[: verb.start()]
    else:
        speaker, content = sentence.text[: verb.start()], sentence.text[verb.end() :]
    if _OPPOSITION.search(speaker):
        return True
    own = _parties(speaker)
    return bool(own) and bool((_parties(content) | _parties(pair.headline)) - own)


def _best(pair: _Pair, sentences: list[_Sentence]) -> _Sentence | None:
    return max(sentences, key=lambda item: (len(pair.shared(item)), -item.position), default=None)


def _attribution_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    if _REPORTED_HEADLINE.search(pair.headline) or _COLON_CREDIT.search(pair.headline):
        return []

    def plain(sentence: _Sentence) -> bool:
        return not sentence.reported and not sentence.hedged

    plain_terms = frozenset().union(*(pair.shared(item) for item in pair.sentences if plain(item)))
    found = []
    for sentence in pair.sentences:
        against = not sentence.unnamed and _speaks_against(pair, sentence)
        if not sentence.unnamed and not against:
            continue
        shared = pair.shared(sentence)
        only_here = sentence.hedged and sentence.unnamed and bool(shared - plain_terms)
        if (pair.matches(sentence) or only_here) and not pair.stated_plainly(shared, plain):
            found.append(sentence)
    best = _best(pair, found)
    if best is None:
        return []
    cue = (unnamed_source_span(best.text) or (0, 0))[0] if best.unnamed else 0
    text = UNNAMED_TEXT if best.unnamed else OPPOSING_TEXT
    return [_gap("attribution_shift", _whole(pair), _clip(best.text, cue), text)]


def _question_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    title = pair.headline.rstrip(" \"'”’")
    if not title.endswith("?"):
        return []
    question = re.split(r"(?<=[.!:;–—])\s+", title)[-1]
    if _OPEN_QUESTION.match(question) and not _YES_NO.match(question):
        return []
    for sentence in pair.lede:
        if _DIRECT_ANSWER.search(sentence.text):
            return []
        settled = not (_UNSETTLED.search(sentence.text) or sentence.unnamed or sentence.hedged)
        if settled and pair.terms and len(pair.shared(sentence)) >= ANSWERED_SHARE * len(pair.terms):
            return []
    closest = _closest(pair, pair.lede) or pair.lede[0]
    return [_gap("question_headline", _whole(pair), _clip(closest.text), QUESTION_TEXT)]


def _condition_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    if _CONDITIONAL_HEADLINE.search(pair.headline):
        return []

    def plain(sentence: _Sentence) -> bool:
        return sentence.condition is None

    found = [
        item
        for item in pair.sentences
        if item.condition is not None and pair.matches(item) and not pair.stated_plainly(pair.shared(item), plain)
    ]
    best = _best(pair, found)
    if best is None or best.condition is None:
        return []
    return [_gap("conditional_omission", _whole(pair), _clip(best.text, best.condition.start()), CONDITION_TEXT)]


def _entity_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    title = re.split(r"\s[|–—-]\s", pair.headline)[0]
    if title.upper() == title:
        return []
    words = content_words(title)
    sentence_case = any(word.islower() and len(word) >= 4 for word in words)
    vocabulary = SourceVocabulary.from_text(pair.body)
    missing: list[str] = []
    for position, word in enumerate(words):
        folded = word.casefold()
        acronym = len(word) >= 2 and word.isalpha() and word.isupper()
        named = acronym or (sentence_case and position > 0 and word[0].isupper())
        if not named or folded in _NOT_NAMES or folded in GENERIC_OPENERS or folded in FUNCTION_WORDS - {"us"}:
            continue
        if vocabulary.mentions(word) or any(alias in vocabulary.folded for alias in _ALIASES.get(word, ())):
            continue
        shown = re.search(rf"(?<!\w){re.escape(word)}(?!\w)", title)
        if shown is not None and word not in missing:
            missing.append(word)
    return [_gap("entity_absent_from_body", word, None, ENTITY_TEXT) for word in missing[:MAX_ENTITY_GAPS]]


def detect_headline_body_gaps(headline: str | None, body_text: str) -> list[HeadlineBodyGap]:
    pair = _load(headline or "", body_text)
    if pair is None:
        return []
    return [
        *_number_gaps(pair),
        *_attribution_gaps(pair),
        *_question_gaps(pair),
        *_condition_gaps(pair),
        *_entity_gaps(pair),
    ]
