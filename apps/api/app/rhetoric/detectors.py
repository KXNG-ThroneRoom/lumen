from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256

from ..audit import canonical_json
from ..claims.extract import reads_as_reported_speech
from ..claims.grounding import FUNCTION_WORDS, SourceVocabulary, unsupported_names
from ..claims.matching import locate_quote, paragraph_spans, sentence_spans
from ..claims.signals import has_anonymous_attribution, lacks_denominator, quantified_change_span, unnamed_source_span
from ..claims.types import ClaimKind
from ..evidence.language import read
from .neutral import contains_forbidden_intent_word
from .speech import QuotedSpeech, quoted_speech
from .types import (
    MAX_SPAN_CHARS,
    MAX_SPAN_WORDS,
    DeviceDetection,
    DeviceScope,
    FramingMethod,
    NeutralRestatement,
    TechniqueId,
)

MAX_RULE_SENTENCE_CHARS = 2000
CONTEXT_CHARS = 1000
MIN_RESTATEMENT_RATIO = 0.4
MAX_RESTATEMENT_RATIO = 1.5
REPORTED_NOTE = (
    "This sentence reports what someone said without quotation marks, so the wording may be theirs or the article's."
)

FAMILIES: dict[TechniqueId, str] = {
    technique: family
    for family, techniques in {
        "reputation": (
            TechniqueId.NAME_CALLING_LABELING,
            TechniqueId.GUILT_BY_ASSOCIATION,
            TechniqueId.DOUBT_QUESTIONING_REPUTATION,
            TechniqueId.APPEAL_TO_HYPOCRISY,
        ),
        "justification": (
            TechniqueId.APPEAL_TO_AUTHORITY,
            TechniqueId.APPEAL_TO_POPULARITY,
            TechniqueId.APPEAL_TO_VALUES,
            TechniqueId.APPEAL_TO_FEAR_PREJUDICE,
            TechniqueId.FLAG_WAVING,
            TechniqueId.BANDWAGON,
        ),
        "simplification": (
            TechniqueId.CAUSAL_OVERSIMPLIFICATION,
            TechniqueId.FALSE_DILEMMA,
            TechniqueId.CONSEQUENTIALISM_SLIPPERY_SLOPE,
        ),
        "distraction": (TechniqueId.STRAW_MAN, TechniqueId.RED_HERRING, TechniqueId.WHATABOUTISM),
        "call": (TechniqueId.SLOGAN, TechniqueId.CONVERSATION_KILLER, TechniqueId.APPEAL_TO_TIME),
        "wording": (
            TechniqueId.LOADED_LANGUAGE,
            TechniqueId.OBFUSCATION_VAGUENESS,
            TechniqueId.EXAGGERATION_MINIMISATION,
            TechniqueId.REPETITION,
        ),
        "structure": (
            TechniqueId.ANONYMOUS_ATTRIBUTION,
            TechniqueId.MISSING_DENOMINATOR,
            TechniqueId.HEADLINE_BODY_GAP,
        ),
    }.items()
    for technique in techniques
}
STRUCTURAL = frozenset(technique for technique, family in FAMILIES.items() if family == "structure")
MODEL_TECHNIQUES: tuple[TechniqueId, ...] = tuple(item for item in TechniqueId if item not in STRUCTURAL)

MECHANISMS: dict[TechniqueId, str] = {
    TechniqueId.LOADED_LANGUAGE: "These words carry a strong judgment as well as a description. A plainer word would report the same event without the judgment.",
    TechniqueId.NAME_CALLING_LABELING: "This wording attaches a label to a person or group. The label stands in for a description of what they did or said.",
    TechniqueId.APPEAL_TO_FEAR_PREJUDICE: "This wording points to a threat or a feared outcome. The passage rests on that outcome, so check whether evidence for it is given.",
    TechniqueId.FLAG_WAVING: "This wording connects a position to belonging to a nation or group. Belonging is a separate question from whether the position holds up.",
    TechniqueId.EXAGGERATION_MINIMISATION: "This wording makes something sound as large or as small as possible. A figure or a comparison would show the actual size.",
    TechniqueId.CAUSAL_OVERSIMPLIFICATION: "This wording gives one cause for an outcome. Other causes, if there are any, are not mentioned in the quoted text.",
    TechniqueId.FALSE_DILEMMA: "This wording presents two options. Other options, if there are any, are not mentioned in the quoted text.",
    TechniqueId.WHATABOUTISM: "This wording answers a point by raising a different matter. The first point is left without a direct reply in the quoted text.",
    TechniqueId.RED_HERRING: "This wording brings in a different subject. The subject under discussion is not addressed in the quoted text.",
    TechniqueId.STRAW_MAN: "This wording restates someone else's position and responds to the restatement. Compare it with what they said in their own words.",
    TechniqueId.DOUBT_QUESTIONING_REPUTATION: "This wording raises doubt about who is speaking. What they said is a separate question.",
    TechniqueId.APPEAL_TO_AUTHORITY: "This wording supports a point by naming who holds it. The evidence behind that view is a separate question.",
    TechniqueId.APPEAL_TO_POPULARITY: "This wording supports a point by saying many people agree. How many people agree is separate from the evidence for it.",
    TechniqueId.SLOGAN: "This is a short, memorable phrase. It gives a position without the reasons or details behind it.",
    TechniqueId.CONVERSATION_KILLER: "This phrase closes the subject. It gives no further reasons in the quoted text.",
    TechniqueId.GUILT_BY_ASSOCIATION: "This wording links a person or idea to another person or group. The link is separate from what the person did or what the idea says.",
    TechniqueId.APPEAL_TO_HYPOCRISY: "This wording points to a mismatch between someone's words and actions. Whether their point holds up is a separate question.",
    TechniqueId.OBFUSCATION_VAGUENESS: "This wording leaves out who, what, when or how much. More than one reading is possible.",
    TechniqueId.APPEAL_TO_TIME: "This wording says the moment to act is now or nearly past. The reasons for acting are a separate question.",
    TechniqueId.REPETITION: "The same words or idea appear more than once. Repeating a point adds emphasis but no new information.",
    TechniqueId.APPEAL_TO_VALUES: "This wording supports a point by connecting it to a shared value. How the point serves that value is a separate question.",
    TechniqueId.CONSEQUENTIALISM_SLIPPERY_SLOPE: "This wording says one step will lead to a chain of later outcomes. Each link in the chain is a separate claim that needs its own evidence.",
    TechniqueId.BANDWAGON: "This wording encourages joining in because others already have. What others have done is separate from the reasons for doing it.",
    TechniqueId.ANONYMOUS_ATTRIBUTION: "This statement is credited to a source that is not named. Readers cannot check who said it from the article alone.",
    TechniqueId.MISSING_DENOMINATOR: "This figure describes a change or a share, and no starting point, total or time period was found near it. Its size is hard to judge without one.",
    TechniqueId.HEADLINE_BODY_GAP: "The headline and the article text differ on this point. Read both passages together.",
}

_LOADED_TERM = (
    r"(?:reckless(?!\s+(?:driving|endangerment|homicide|manslaughter|conduct|burning|operation))(?:ly|ness)?|"
    r"catastrophic(?:ally)?(?!\s+(?:failure|injur|coverage|insurance|illness|health|flood|loss|cover))|"
    r"(?<!natural\s)catastrophe(?!\s+(?:bond|insurance|model|risk|fund|loss|cover|reserve))|disgraceful(?:ly)?|shameful(?:ly)?|shameless(?:ly)?|"
    r"outrageous(?:ly)?|appalling(?:ly)?|despicable|deplorable|monstrous|heinous|sickening(?:ly)?|disgusting(?:ly)?|"
    r"ruthless(?:ly)?|betrayal|treacherous|abomination|travesty|ludicrous|absurd(?:ly)?|draconian|tyrannical|"
    r"horrendous(?:ly)?|atrocious|vile|disastrous(?:ly)?|scandalous(?:ly)?|bloodbath|witch[\s-]hunt|slap\s+in\s+the\s+face|"
    r"stab\s+in\s+the\s+back)"
)
_LOSS = r"(?:destroy|ruin|devastate|wreck|wipe\s+out|bankrupt|crush|annihilate|tear\s+apart)"
_PEOPLE = (
    r"(?:famil(?:y|ies)|children|child|kids|lives|livelihoods?|people|communit(?:y|ies)|country|nation|way\s+of\s+life|"
    r"democracy|economy|future|home|homes|households?|society|civilization|civilisation)"
)
CUES: dict[TechniqueId, re.Pattern[str]] = {
    TechniqueId.LOADED_LANGUAGE: re.compile(rf"\b{_LOADED_TERM}\b(?:(?:,?\s+(?:and\s+)?){_LOADED_TERM}\b)*", re.I),
    TechniqueId.APPEAL_TO_FEAR_PREJUDICE: re.compile(
        rf"\b(?:will|would|could|is\s+going\s+to|are\s+going\s+to)\s+{_LOSS}\s+(?:every|our|your|all|everyone['’]s|the\s+whole|"
        rf"the\s+entire)\s+(?:[\w'’-]+\s+){{0,2}}?{_PEOPLE}\b"
        r"|\b(?:no\s?-?one|nobody)\s+(?:is|will\s+be)\s+safe\b|\bnowhere\s+is\s+safe\b|\bcoming\s+for\s+(?:your|our)\s+\w+"
        r"|\bblood\s+on\s+(?:his|her|its|their|your|our)\s+hands\b"
        r"|\bthe\s+end\s+of\s+(?:civili[sz]ation|democracy|the\s+world|our\s+way\s+of\s+life|the\s+country)\b"
        r"|\bthreat\s+to\s+our\s+(?:very\s+existence|way\s+of\s+life|survival)\b",
        re.I,
    ),
    TechniqueId.EXAGGERATION_MINIMISATION: re.compile(
        r"\bnothing\s+(?:less|short)\s+(?:than|of)\b(?:\s+[\w'’-]+){1,3}|\bnothing\s+more\s+than\b(?:\s+[\w'’-]+){1,3}"
        r"|\b(?:the\s+)?(?:worst|greatest|biggest|best|deadliest|most\s+\w+)\s+(?:[\w'’-]+\s+){1,3}(?:of\s+all\s+time|"
        r"the\s+world\s+has\s+ever\s+seen|anyone\s+has\s+ever\s+seen|in\s+human\s+history)\b"
        r"|\blike\s+never\s+before\b|\bbeyond\s+all\s+(?:doubt|comparison|measure)\b|\bcompletely\s+and\s+utterly\b"
        r"|\ba\s+mere\s+(?:[\w$£€.,%'’-]+)(?:\s+[\w%'’-]+)?",
        re.I,
    ),
}
_EITHER_OR = re.compile(
    r"(?<!not )(?<!n't )(?<!n’t )(?<!never )\beither\b"
    r"(?!\s+(?:party|side|way|case|of|one|parent|team|house|chamber|end|direction|candidate|country)\b)(?P<left>[^.!?;:]{2,160}?)\bor\b(?P<right>[^.!?;:,]{2,120})",
    re.I,
)
_TWO_CHOICES = re.compile(
    r"\b(?:only|just)\s+(?:have\s+|has\s+)?two\s+(?:real\s+|possible\s+)?(?:choices|options|alternatives|paths|ways\s+forward)\b"
    r"|\bno\s+(?:other\s+)?(?:choice|alternative|option)\s+but\s+to\s+\w+|\bwith\s+us\s+or\s+against\s+us\b",
    re.I,
)
_STAKES = re.compile(
    r"\b(?:we|us|they|them|you|i|he|she|everyone|nobody|act|accept|lose|loses|surrender|fight|die|collapse|collapses|fail|"
    r"fails|destroy|face|faces|suffer|suffers|perish|ruin)\b",
    re.I,
)
_REQUIRED_CUES: dict[TechniqueId, re.Pattern[str]] = {
    TechniqueId.FALSE_DILEMMA: re.compile(
        r"\b(?:either|or|only|two|choice|choices|alternative|alternatives|option|options|unless|if\s+not)\b", re.I
    ),
    TechniqueId.WHATABOUTISM: re.compile(r"\b(?:what|how)\s+about\b|\bwhere\s+(?:was|were|is|are)\b|\bwhen\b|\bbut\b|\?", re.I),
    TechniqueId.CAUSAL_OVERSIMPLIFICATION: re.compile(
        r"\b(?:because|caus\w+|due\s+to|le(?:d|ads?|ading)\s+to|thanks\s+to|blam\w+|results?|resulted|reasons?|why|"
        r"responsible|driv(?:en|es|ing)|drove|fault|since|made|makes|so)\b",
        re.I,
    ),
    TechniqueId.CONSEQUENTIALISM_SLIPPERY_SLOPE: re.compile(
        r"\b(?:lead|leads|led|leading|will|would|next|then|soon|eventually|if|before\s+long|end\s+up|result|until|once|"
        r"slope|first\s+step)\b|['’]ll\b",
        re.I,
    ),
    TechniqueId.APPEAL_TO_POPULARITY: re.compile(
        r"\b(?:every\w*|all|most|many|majority|millions?|thousands|hundreds|percent|polls?|popular|people|voters|public|"
        r"nobody|no\s?-?one|nation|country|world)\b|%",
        re.I,
    ),
    TechniqueId.BANDWAGON: re.compile(
        r"\b(?:every\w*|all|most|many|majority|millions?|thousands|join\w*|others?|already|momentum|movement|"
        r"behind|left\s+out|along)\b",
        re.I,
    ),
    TechniqueId.APPEAL_TO_TIME: re.compile(
        r"\b(?:now|today|tonight|tomorrow|time|moment|hour|hours|minutes?|late|wait|waiting|immediately|urgent\w*|deadline|"
        r"clock|soon|chance|delay|running\s+out|before)\b",
        re.I,
    ),
}
_EVALUATIVE = re.compile(
    rf"\b(?:{_LOADED_TERM}|terrible|terribly|awful|awfully|horrible|horribly|horrific|catastroph\w*|disasters?|radical|"
    r"extremists?|extreme|corrupt|crooked|evil|wicked|vicious|brutal|cruel|insane|crazy|stupid|idiotic|foolish|pathetic|"
    r"ridiculous|dangerous|alarming|shocking|scary|terrifying|chilling|devastating|toxic|hateful|cowardly|traitor\w*|"
    r"thugs?|fanatic\w*|regime|cronies|puppets?|heroic|glorious|magnificent|wonderful|amazing|incredible|brilliant|"
    r"unprecedented|massive|huge|staggering|reckless\w*|senseless|heartless|greedy|sham|farce|hoax|rigged|"
    r"so-called)\b",
    re.I,
)
_NEGATION = re.compile(r"\b(?:not|no|never|none|nobody|nothing|neither|nor|without|cannot|denie[sd]|deny)\b|n['’]t\b", re.I)
_LARGE_NUMBERS = re.compile(
    r"\b(?:dozens?|hundreds?|thousands?|millions?|billions?|trillions?|half|halves|halved|doubled?|doubles|tripled?|triples|"
    r"twice|thirds?|quarters?|majority|most)\b",
    re.I,
)
_DIGITS = re.compile(r"\d+")
_WORD = re.compile(r"[^\W_]+(?:['’ʼ][^\W_]+)*")


@dataclass(frozen=True)
class ArticleText:
    text: str

    @cached_property
    def sha256(self) -> str:
        return sha256(self.text.encode("utf-8")).hexdigest()

    @cached_property
    def paragraphs(self) -> list[tuple[int, int]]:
        return paragraph_spans(self.text)

    @cached_property
    def sentences(self) -> list[tuple[int, int]]:
        return sentence_spans(self.text)

    @cached_property
    def quotes(self) -> list[QuotedSpeech]:
        return quoted_speech(self.text)

    @cached_property
    def _paragraph_starts(self) -> list[int]:
        return [start for start, _ in self.paragraphs]

    @cached_property
    def _sentence_starts(self) -> list[int]:
        return [start for start, _ in self.sentences]

    @cached_property
    def _quote_starts(self) -> list[int]:
        return [item.start for item in self.quotes]

    @cached_property
    def word_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for match in _WORD.finditer(self.text):
            word = match.group().casefold()
            counts[word] = counts.get(word, 0) + 1
        return counts

    def paragraph_number(self, offset: int) -> int:
        return max(1, bisect_right(self._paragraph_starts, offset))

    def paragraph_text(self, offset: int) -> str:
        start, end = self.paragraphs[self.paragraph_number(offset) - 1]
        return self.text[start:end]

    def nearby(self, start: int, end: int) -> str:
        first, last = self.paragraphs[self.paragraph_number(start) - 1]
        return self.text[max(first, start - CONTEXT_CHARS) : min(last, end + CONTEXT_CHARS)]

    def sentence_at(self, offset: int) -> str:
        if not self.sentences:
            return ""
        start, end = self.sentences[max(0, bisect_right(self._sentence_starts, offset) - 1)]
        return self.text[start:end]

    def quotes_over(self, start: int, end: int) -> list[QuotedSpeech]:
        first = max(0, bisect_right(self._quote_starts, start) - 1)
        last = bisect_right(self._quote_starts, end)
        return [item for item in self.quotes[first:last] if item.start < end and start < item.end and item.attributed]


def scope_of(article: ArticleText, technique: TechniqueId, start: int, end: int) -> tuple[DeviceScope, str | None]:
    speech = article.quotes_over(start, end)
    around = next((item for item in speech if item.start <= start and end <= item.end), None)
    if around is None and speech and technique not in STRUCTURAL:
        cues = [
            (start + match.start(), start + match.end())
            for pattern in (*CUES.values(), _EVALUATIVE)
            for match in pattern.finditer(article.text[start:end])
        ]
        quoted = [any(item.start <= first and last <= item.end for item in speech) for first, last in cues]
        covered = sum(min(end, item.end) - max(start, item.start) for item in speech)
        if all(quoted) if quoted else 2 * covered >= end - start:
            around = speech[0]
    if around is not None:
        return DeviceScope.ATTRIBUTED_DEVICE, around.note
    reported = technique not in STRUCTURAL and reads_as_reported_speech(article.sentence_at(start)[:MAX_RULE_SENTENCE_CHARS])
    return DeviceScope.ARTICLE_DEVICE, REPORTED_NOTE if reported else None


def build_device(
    article: ArticleText,
    technique: TechniqueId,
    start: int,
    end: int,
    method: FramingMethod,
    restatement: NeutralRestatement | None = None,
) -> DeviceDetection:
    quote = article.text[start:end]
    scope, note = scope_of(article, technique, start, end)
    identity = canonical_json([article.sha256, technique.value, start, end])
    return DeviceDetection(
        detection_id="device-" + sha256(identity.encode("utf-8")).hexdigest()[:16],
        technique_id=technique,
        family=FAMILIES[technique],
        span_quote=quote,
        span_start=start,
        span_end=end,
        paragraph_index=article.paragraph_number(start),
        device_scope=scope,
        speaker_note=note,
        mechanism_explanation=MECHANISMS[technique],
        detection_method=method,
        neutral_restatement=restatement,
    )


def _within_limits(text: str, start: int, end: int) -> tuple[int, int]:
    words = list(re.finditer(r"\S+", text[start:end]))
    kept = [item for item in words[:MAX_SPAN_WORDS] if item.end() <= MAX_SPAN_CHARS]
    if not kept:
        return start, min(end, start + MAX_SPAN_CHARS)
    return start + kept[0].start(), start + kept[-1].end()


def _is_name(sentence: str, start: int) -> bool:
    before = sentence[:start].rstrip()
    opens = not before or before[-1] in "\"'“‘«(:—–"
    return sentence[start].isupper() and not opens and not sentence.isupper()


def _dilemmas(sentence: str) -> Iterator[tuple[int, int]]:
    for match in _EITHER_OR.finditer(sentence):
        if _STAKES.search(match["left"]) or _STAKES.search(match["right"]):
            yield match.start(), match.start() + len(match.group().rstrip(" \"'”’"))
    for match in _TWO_CHOICES.finditer(sentence):
        yield match.span()


def _candidates(article: ArticleText, start: int, end: int) -> Iterator[tuple[TechniqueId, int, int]]:
    sentence = article.text[start:end]
    for technique, pattern in CUES.items():
        for match in pattern.finditer(sentence):
            if not _is_name(sentence, match.start()):
                yield technique, *match.span()
    if len(sentence) > MAX_RULE_SENTENCE_CHARS:
        return
    for first, last in _dilemmas(sentence):
        yield TechniqueId.FALSE_DILEMMA, first, last
    if has_anonymous_attribution(sentence, identified_speaker=None):
        yield TechniqueId.ANONYMOUS_ATTRIBUTION, *(unnamed_source_span(sentence) or (0, len(sentence)))
    if lacks_denominator(sentence, article.nearby(start, end), ClaimKind.FACTUAL):
        yield TechniqueId.MISSING_DENOMINATOR, *(quantified_change_span(sentence) or (0, len(sentence)))


def overlaps(device: DeviceDetection, technique: TechniqueId, start: int, end: int) -> bool:
    return device.technique_id is technique and device.span_start < end and start < device.span_end


def detect_devices(article: ArticleText | str) -> list[DeviceDetection]:
    source = ArticleText(article) if isinstance(article, str) else article
    found: list[DeviceDetection] = []
    latest: dict[TechniqueId, int] = {}
    spans: list[tuple[int, int, TechniqueId]] = []
    for start, end in source.sentences:
        for technique, first, last in _candidates(source, start, end):
            first, last = _within_limits(source.text, start + first, start + last)
            window = source.text[max(start, first - 1) : min(end, last + 1)]
            if locate_quote(window, source.text[first:last], hint_paragraph=None) is not None:
                spans.append((first, last, technique))
    for first, last, technique in sorted(spans, key=lambda item: (item[0], -item[1], item[2].value)):
        if first < latest.get(technique, 0):
            continue
        latest[technique] = last
        found.append(build_device(source, technique, first, last, "deterministic_rule"))
    return found


def _repeats(article: ArticleText, span: str) -> bool:
    words = [match.group().casefold() for match in _WORD.finditer(span)]
    return any(article.word_counts.get(word, 0) > 1 for word in words if word not in FUNCTION_WORDS)


def has_required_cue(article: ArticleText, technique: TechniqueId, span: str) -> bool:
    if technique is TechniqueId.REPETITION:
        return _repeats(article, span)
    pattern = _REQUIRED_CUES.get(technique)
    return pattern is None or bool(pattern.search(span))


def token_count(span: str) -> int:
    return len(_WORD.findall(span))


def _figures(text: str) -> set[tuple[str, str]]:
    reading = read(text)
    return {
        *(item.figure for item in reading.quantities),
        *((item.unit, item.value) for item in reading.dates),
        *(("word", match.group().casefold()) for match in _LARGE_NUMBERS.finditer(text)),
    }


def _restatement_problem(original: str, paragraph: str, rewrite: str) -> str | None:
    if not rewrite:
        return "empty"
    if not MIN_RESTATEMENT_RATIO * len(original) <= len(rewrite) <= MAX_RESTATEMENT_RATIO * len(original):
        return "length_out_of_range"
    if contains_forbidden_intent_word(rewrite):
        return "forbidden_intent_word"
    if _EVALUATIVE.search(rewrite):
        return "loaded_wording"
    if set(_DIGITS.findall(rewrite)) - set(_DIGITS.findall(original)) or _figures(rewrite) != _figures(original):
        return "number_changed"
    if unsupported_names(rewrite, SourceVocabulary.from_text(f"{original}\n{paragraph}")):
        return "unsupported_name"
    if bool(_NEGATION.search(rewrite)) != bool(_NEGATION.search(original)):
        return "negation_changed"
    if rewrite.casefold() == " ".join(original.split()).casefold():
        return "unchanged"
    return None


def verify_neutral_restatement(original_span: str, paragraph: str, rewrite: str) -> NeutralRestatement:
    cleaned = " ".join("".join(ch for ch in rewrite if unicodedata.category(ch) != "Cf").split())
    problem = _restatement_problem(original_span.strip(), paragraph, cleaned)
    if problem is not None:
        return NeutralRestatement(text="", verified=False, rejection_reason=problem)
    return NeutralRestatement(text=cleaned, verified=True)
