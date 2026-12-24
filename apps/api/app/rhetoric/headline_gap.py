from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cached_property
from hashlib import sha256
from itertools import pairwise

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
    r"\b(?P<name>Party\s+[A-Z]\b|Liberal\s+Democrat(?:s|ic)?\b|Lib\s+Dems?\b|[A-Z][\w-]+\s+Part(?:y|ies)\b|Republicans?\b|GOP\b|"
    r"Democrat(?:s|ic)?\b|Labou?r\b(?!\s+(?:Day|Department|Secretary|Ministry|Market|Force|Statistics|Court|Relations)\b)|"
    r"Conservatives?\b|Tory\b|Tories\b|Liberals?\b|Libertarians?\b|Greens\b|"
    r"(?P<green>Green)\b(?!\s+(?:New\s+Deal|Bay|Street|Card|Berets?|Line|Book|Room|Energy)\b))"
)
_PARTY_ALIASES = {
    "gop": "republican", "democratic": "democrat", "tory": "conservative", "tories": "conservative", "lib dem": "liberal democrat",
    "liberal democratic": "liberal democrat", "labor": "labour",
}
_CAPITALIZED_BEFORE = re.compile(r"(?<![\w.])[A-Z][\w.'’-]*[ \t]+\Z")
_DETERMINER_BEFORE = re.compile(r"\b(?:The|A|An|And|But|Many|Some|Most|Several)\s+\Z")
_REPORTS = re.compile(rf"\b{REPORTING_VERBS}\b", re.I)
_REPORTS_NEXT = re.compile(rf"\s+(?:(?:has|have|had|also|later|then)\s+)?{REPORTING_VERBS}\b", re.I)
_FIGURE_STYLES = re.compile(
    r"(?P<sign>(?<![A-Za-z0-9])(?:USD\s?|US)[$](?=\s?\d))"
    r"|(?P<code>(?<![A-Za-z0-9])(?P<currency>USD|GBP|EUR)\s?(?=\d))"
    r"|(?P<points>(?<=\d)[\s-]?pct[\s.-]*(?:points?|pts?)\b)"
    r"|(?P<percent>(?<=\d)[\s-]?pct\b\.?)"
    r"|(?P<thousands>(?<![\w.,$£€])(?!401\s?k)(?P<value>\d{1,4}(?:\.\d{1,3})?)\s?k\b)",
    re.I,
)
_CURRENCY_SIGNS = {"usd": "$", "gbp": "£", "eur": "€"}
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
    "jan feb mar apr jun jul aug sep sept oct nov dec mr mrs ms dr tv ceo cfo ai pm am usd gbp eur".split()
)


_JOINED_BY = re.compile(
    r"\S+?(?:\s*(?:%|per\s?cent|pct))?(?:\s+(?:votes?|seats?|points?|goals?|runs?|games?|sets?))?"
    r"(?:\s+(?:to|against|versus|vs\.?)\s+|\s*[-‑–—]\s*)",
    re.I,
)
_JOINED_AFTER_BETWEEN = re.compile(r"\S+?(?:\s*(?:%|per\s?cent|pct))?\s+and\s+", re.I)
_BETWEEN = re.compile(r"\bbetween\s+\Z", re.I)
_VOTES_EACH_WAY = re.compile(
    r"\S+\s+(?:votes?\s+)?(?:in\s+favou?r|for|yes|yeas?|ayes?)\s*,?\s+(?:votes?\s+)?(?:and|to|with|against)\s+", re.I
)
_MONEY_RANGE = re.compile(r"[$£€]\s?[\d.,]+\s*(?:[-‑–—]|to)\s*", re.I)
_PAIR_UNITS = frozenset({"count", "percent", "points"})
_END_MARK = re.compile(r"[.!?][\"'”’)\]]*\s*\Z")


_FIGURE_WORDS = frozenset("percent percentage point points thousand million billion trillion dollar dollars".split())


def _plain_figure(match: re.Match[str]) -> str:
    if match["sign"]:
        return "$"
    if match["currency"]:
        return _CURRENCY_SIGNS[match["currency"].casefold()]
    if match["value"]:
        return f"{float(match['value']) * 1000:.0f}"
    return " percentage points" if match["points"] else "%"


def _with_plain_figures(text: str) -> tuple[str, list[tuple[int, int]]]:
    pieces: list[str] = []
    origins: list[tuple[int, int]] = []
    last = 0
    for match in _FIGURE_STYLES.finditer(text):
        written = _plain_figure(match)
        pieces.extend([text[last : match.start()], written])
        origins.extend((at, at + 1) for at in range(last, match.start()))
        origins.extend([match.span()] * len(written))
        last = match.end()
    pieces.append(text[last:])
    origins.extend((at, at + 1) for at in range(last, len(text)))
    return "".join(pieces), origins


def _share_scale(reading: Reading) -> None:
    for position, (left, right) in enumerate(pairwise(reading.quantities)):
        written = _PRECISION.search(right.shown)
        scale = (written.group(2) or "").casefold() if written else ""
        joined = reading.text[reading.pieces[left.index].start : reading.pieces[right.index].start].strip()
        if not scale or right.unit not in (left.unit, "count") or not _MONEY_RANGE.fullmatch(f"{joined} "):
            continue
        factor = _SCALES[scale]
        reading.quantities[position] = replace(left, low=left.low * factor, high=left.high * factor)
        if right.unit == "count":
            unscaled = factor if scale in {"k", "m"} else 1.0
            reading.quantities[position + 1] = replace(
                right, low=right.low * unscaled, high=right.high * unscaled, unit=left.unit, nouns=left.nouns, head=left.head
            )


def _read(text: str) -> Reading:
    plain, origins = _with_plain_figures(text)
    reading = read(plain)
    _share_scale(reading)
    if plain != text:
        for position, item in enumerate(reading.quantities):
            start = plain.find(item.shown.strip(), reading.pieces[item.index].start)
            end = start + len(item.shown.strip())
            shown = text[origins[start][0] : origins[end - 1][1]].strip()
            reading.quantities[position] = replace(item, shown=shown)
    return reading


def _terms(reading: Reading) -> frozenset[str]:
    return reading.keys | {f"axis:{item.axis}:{item.sign}" for item in reading.axes}


@dataclass(frozen=True)
class _Sentence:
    text: str
    position: int

    @cached_property
    def reading(self) -> Reading:
        return _read(self.text)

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
    repeats: list[_Sentence]

    @cached_property
    def reading(self) -> Reading:
        return _read(self.headline)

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


def _is_heading(body_text: str, start: int, end: int, title: str) -> bool:
    alone = not body_text[:start].rpartition("\n\n")[2].strip() and not body_text[end:].partition("\n\n")[0].strip()
    return alone and (not _END_MARK.search(body_text[start:end]) or bool(_END_MARK.search(title)))


def _load(headline: str, body_text: str) -> _Pair | None:
    title = _BLOCK_LABEL.sub("", headline.split(" | ")[0]).strip()
    found = sentence_spans(body_text)
    same = [(start, end) for start, end in found if _same_wording(body_text[start:end], title)]
    spans = [item for item in found if item not in same]
    if not title or not spans:
        return None
    repeats = [_Sentence(body_text[start:end], start) for start, end in same if not _is_heading(body_text, start, end, title)]
    sentences = [_Sentence(body_text[start : min(end, start + MAX_SENTENCE_CHARS)], start) for start, end in spans]
    cut = body_text.find("\n\n", spans[0][0])
    lede = [item for item in sentences if cut == -1 or item.position < cut]
    return _Pair(title, body_text, sentences, lede, repeats)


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


def _pairs(reading: Reading) -> dict[tuple[float, float, str], list[Quantity]]:
    found: dict[tuple[float, float, str], list[Quantity]] = {}
    for item in reading.quantities:
        if item.unit.startswith("pair:"):
            low, high = (float(part) for part in item.unit.removeprefix("pair:").split("-"))
            found.setdefault((low, high, "count"), []).append(item)
        elif item.measure is not None and re.match(r"\d+[-–]\d", item.shown):
            found.setdefault((item.low, item.high, item.unit), []).append(item)
    for left, right in pairwise(reading.quantities):
        start, end = reading.pieces[left.index].start, reading.pieces[right.index].start
        joined = reading.text[start:end].lstrip()
        between = _BETWEEN.search(reading.text[:start]) and _JOINED_AFTER_BETWEEN.fullmatch(joined)
        if not (between or _JOINED_BY.fullmatch(joined) or _VOTES_EACH_WAY.fullmatch(joined)):
            continue
        plain = left.measure is None and left.unit in _PAIR_UNITS and left.low == left.high and right.low == right.high
        if plain and (right.unit in _PAIR_UNITS or right.measure is not None):
            found.setdefault((left.low, right.low, right.unit), []).extend((left, right))
    return found


def _paired_figures(pair: _Pair, sentences: list[_Sentence]) -> set[int]:
    stated: dict[tuple[float, float], set[str]] = {}
    for sentence in sentences:
        for low, high, unit in _pairs(sentence.reading):
            stated.setdefault((low, high), set()).add(unit)
    found: set[int] = set()
    for (low, high, unit), items in _pairs(pair.reading).items():
        units = stated.get((low, high), set())
        if unit in units or "count" in units or (unit == "count" and units):
            found.update(item.index for item in items)
    return found


def _in_words(wanted: Quantity, body: str) -> bool:
    if wanted.unit == "percent" and _point(wanted) == 50 and _HALF.search(body):
        return True
    values = {_COLLECTIVE_VALUES[match.group(1).casefold()] for match in _COLLECTIVE.finditer(body)}
    return _point(wanted) in values


def _number_gaps(pair: _Pair) -> list[HeadlineBodyGap]:
    read_from = [*pair.sentences, *pair.repeats]
    figures = [item for sentence in read_from for item in sentence.reading.quantities]
    dates = {item.value for sentence in read_from for item in sentence.reading.dates}
    paired = _paired_figures(pair, read_from)
    missing: list[tuple[str, str]] = []
    listed = bool(_LIST_HEADLINE.search(pair.headline))
    for position, item in enumerate(pair.reading.quantities):
        value = _point(item)
        if item.index in paired or (listed and position == 0 and item.unit == "count"):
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
    if not re.fullmatch(r"party \w", folded):
        folded = re.sub(r"\s+part(?:y|ies)\Z", "", folded)
        folded = _PARTY_ALIASES.get(folded, folded.removesuffix("s"))
    return _PARTY_ALIASES.get(folded, folded)


def _is_surname(text: str, match: re.Match[str]) -> bool:
    if match["green"] is None:
        return False
    if not text[match.end() :].strip() or _REPORTS_NEXT.match(text, match.end()):
        return True
    before = text[: match.start()]
    named = _CAPITALIZED_BEFORE.search(before) and not _DETERMINER_BEFORE.search(before)
    return bool(named) and not re.match(r"\s+[A-Z]", text[match.end() :])


def _parties(text: str) -> set[str]:
    return {_party(match["name"]) for match in _PARTY.finditer(text) if not _is_surname(text, match)}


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
    words = content_words(_with_plain_figures(title)[0])
    sentence_case = any(word.islower() and len(word) >= 4 and word not in _FIGURE_WORDS for word in words)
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
