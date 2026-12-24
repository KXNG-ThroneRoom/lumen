from __future__ import annotations

import re

from .grounding import (
    FUNCTION_WORDS,
    GENERIC_OPENERS,
    SPEAKER_PLACEHOLDERS,
    SourceVocabulary,
    content_words,
    strip_marks,
)
from .types import ClaimKind, VerifiabilityKind

_VERBS = (
    r"(?:say|says|said|tell|tells|told|argue|argues|argued|claimed|(?<!\bthe )(?<!\ba )(?<!\bthis )claim|warn|warns|"
    r"warned|caution|cautions|cautioned|believe|believes|believed|suggest|suggests|suggested|allege|alleges|alleged|"
    r"insist|insists|insisted|reported|predict|predicts|predicted|stated|contend|contends|contended|think|confirm|"
    r"confirms|confirmed|describe|describes|described|acknowledge|acknowledged|indicated)"
)
_GROUPS = (
    r"(?:sources?|officials?|insiders?|experts?|analysts?|critics?|observers?|opponents?|supporters?|detractors?|"
    r"skeptics?|sceptics?|commentators?|witnesses|witness|bystanders?|residents|locals|aides?|diplomats?|advisers?|"
    r"advisors?|economists?|scientists?|researchers?|investigators?|executives?|employees|staffers?|lawmakers?|"
    r"politicians?|people|rumou?rs|reports(?!\s+(?:by|in|from)\b))"
)
_LOOSE_GROUPS = r"(?:some|many|others)"
_PARENTHESES = re.compile(r"\([^)]*\)")
_SPEAKER_WORD = re.compile(r"\w+(?:[’'.\-]\w+)*")
_STAND_INS = frozenset("beijing brussels house kremlin moscow pentagon street tehran washington whitehall".split())
_CALENDAR = (
    r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day|January|February|March|April|May|June|July|August|September|"
    r"October|November|December"
)
_NAME = rf"(?!(?:{_CALENDAR})\b)[A-Z](?:[\w'’.\-]*\w)?"
_GROUP_NOUN = re.compile(rf"\b(?i:{_GROUPS}|{_LOOSE_GROUPS})\b(?!\s+{_NAME})")

_ACTIVE_VERB = rf"(?<!\bwas )(?<!\bwere )(?<!\bbeen )(?<!\bbe )(?<!\bare )(?<!\bis ){_VERBS}\b"
_GROUP_SAYS = re.compile(
    rf"\b(?:{_GROUPS}\b(?:\s+[^\s,;.]+){{0,8}}?|{_LOOSE_GROUPS}\b(?:\s+(?:have|had|also|now))?)\s+{_ACTIVE_VERB}", re.I
)
_SAYS_GROUP = re.compile(rf"[,\"”’]\s*{_VERBS}\s+(?:[a-z]+\s+){{0,3}}{_GROUPS}\b(?!\s+[A-Z])")
_ACCORDING_TO = re.compile(r"\baccording to\s+([^,;.]+)", re.I)
_ANONYMITY = re.compile(
    r"\b(?:people|person|someone|sources?|officials?)\s+(?:familiar|close|briefed|with\s+(?:direct\s+)?knowledge)\b"
    r"|\b(?:condition\s+of\s+anonymity|spoke\s+anonymously|anonymous|unnamed|unidentified)\b"
    r"|\b(?:declined|asked|refused)\s+(?:not\s+)?to\s+be\s+(?:named|identified)\b"
    r"|\b(?:reportedly|allegedly|purportedly|supposedly)\b",
    re.I,
)
_BARE_PASSIVE = re.compile(
    r"\b(?:is|are|was|were|been|being)\s+(?:also\s+|widely\s+|first\s+)?"
    r"(?:reported|alleged|rumou?red|believed|said|claimed|understood)\b(?!\s+(?:[\w-]+\s+){0,3}by\b)",
    re.I,
)
_NAME_SAYS = re.compile(
    rf"(?:\b([\w-]+)\s+)?\b((?:{_NAME}\s+){{0,5}}{_NAME})(?:\s+(?:has|have|had|also|later|then))?\s+(?i:{_VERBS})\b"
)
_SAYS_NAME = re.compile(rf"[,\"”’]\s*(?i:{_VERBS})\s+(?:[a-z][\w-]*\s+){{0,4}}{_NAME}")
_BY_NAME = re.compile(rf"\b(?i:{_VERBS})\s+(?:[\w-]+\s+){{0,3}}?by\s+(?:the\s+)?{_NAME}")
_NOT_A_SUBJECT_AFTER = frozenset("in at from of on near to with by for about against inside outside around".split())
_PROPER_NAME = re.compile(rf"\b{_NAME}")
_CLAUSE_END = re.compile(r"[,;.]")
_LEADING_THE = re.compile(r"^the\s+", re.I)
_VIA_ARTICLE = re.compile(r",?\s*\(?(?:as\s+)?(?:reported|cited|quoted)\s+(?:by|in)\s+(?:the|this)\s+article\)?\s*$", re.I)


def _is_unnamed_group(phrase: str) -> bool:
    return bool(_GROUP_NOUN.search(phrase) or _ANONYMITY.search(phrase))


def _is_name(phrase: str) -> bool:
    if _is_unnamed_group(phrase):
        return False
    names = [match.casefold() for match in _PROPER_NAME.findall(phrase)]
    return any(name not in FUNCTION_WORDS and name not in GENERIC_OPENERS for name in names)


def _sentence_names_a_speaker(sentence: str) -> bool:
    for match in _NAME_SAYS.finditer(sentence):
        if (match.group(1) or "").casefold() not in _NOT_A_SUBJECT_AFTER and _is_name(match.group(2)):
            return True
    if _SAYS_NAME.search(sentence) or _BY_NAME.search(sentence):
        return True
    return any(_is_name(match.group(1)) for match in _ACCORDING_TO.finditer(sentence))


def _unnamed_group_clauses(sentence: str) -> list[str]:
    clauses = [match.group() for match in _GROUP_SAYS.finditer(sentence)]
    for match in _SAYS_GROUP.finditer(sentence):
        rest = _CLAUSE_END.search(sentence, match.end())
        clauses.append(sentence[match.start() : rest.start() if rest else len(sentence)])
    clauses.extend(match.group() for match in _ACCORDING_TO.finditer(sentence) if _GROUP_NOUN.search(match.group(1)))
    return clauses


def credits_unnamed_group(text: str) -> bool:
    return bool(_unnamed_group_clauses(strip_marks(text)))


def unnamed_source_span(sentence: str) -> tuple[int, int] | None:
    found = [match.span() for pattern in (_GROUP_SAYS, _SAYS_GROUP, _ANONYMITY, _BARE_PASSIVE) for match in pattern.finditer(sentence)]
    found.extend(match.span() for match in _ACCORDING_TO.finditer(sentence) if _GROUP_NOUN.search(match.group(1)))
    if not found:
        return None
    start, end = min(found, key=lambda span: (span[0], -span[1]))
    while start < end and not sentence[start].isalnum():
        start += 1
    return start, end


def _is_reported_as_speaking(speaker: str, text: str) -> bool:
    words = [word for word in re.split(r"\s+", _LEADING_THE.sub("", speaker.strip())) if word]
    if not words:
        return False
    name = r"\s+".join(re.escape(word) if len(word) == 1 else rf"(?i:{re.escape(word)})" for word in words)
    return bool(
        re.search(rf"(?<![\w-]){name}(?:\s+(?:has|have|had|also|later|then))?\s+(?i:{_VERBS})\b", text)
        or re.search(rf"[,\"”’]\s*(?i:{_VERBS})\s+(?:[\w-]+\s+){{0,4}}{name}(?!\w)", text)
        or re.search(rf"\b(?i:according\s+to)\s+[^,;.]*?(?<!\w){name}(?!\w)", text)
        or re.search(rf"\b(?i:{_VERBS})\s+(?:[\w-]+\s+){{0,3}}?by\s+(?:the\s+)?{name}(?!\w)", text)
    )


def _is_generic(word: str) -> bool:
    folded = word.casefold()
    return folded in GENERIC_OPENERS or folded in SPEAKER_PLACEHOLDERS or bool(_GROUP_NOUN.fullmatch(word))


def _speaker_only(asserted_by: str) -> str:
    return _VIA_ARTICLE.sub("", strip_marks(asserted_by)).strip()


def _names_someone(speaker: str) -> bool:
    if _is_unnamed_group(speaker):
        return False
    return bool(_LEADING_THE.match(speaker)) or _is_name(speaker)


def identifies_speaker(speaker: str) -> bool:
    who = _PARENTHESES.sub(" ", _speaker_only(speaker)).strip()
    words = _SPEAKER_WORD.findall(who)
    if not words or _is_unnamed_group(who):
        return False
    last = words[-1]
    folded = last.casefold()
    return any(ch.isupper() for ch in last) and folded not in (
        FUNCTION_WORDS | GENERIC_OPENERS | SPEAKER_PLACEHOLDERS | _STAND_INS
    )


def contradicts_unnamed_group(sentence: str, speaker: str) -> bool:
    plain, who = strip_marks(sentence), _speaker_only(speaker)
    clauses = _unnamed_group_clauses(plain)
    if not clauses or not content_words(who):
        return False
    if _sentence_names_a_speaker(plain) or _is_reported_as_speaking(who, plain):
        return False
    named = _names_someone(who)
    qualifiers = [word for word in content_words(who) if word[0].isupper() and not _is_generic(word)]
    stated = SourceVocabulary.from_text(plain)
    if not named and not all(stated.mentions(word) for word in qualifiers):
        return True
    for clause in clauses:
        vocabulary = SourceVocabulary.from_text(clause)
        if vocabulary.mentions_all(who) or (not named and vocabulary.mentions_any(who)):
            return False
    return True


def has_anonymous_attribution(sentence: str, *, identified_speaker: str | None, paragraph: str = "") -> bool:
    plain = strip_marks(sentence)
    clauses = _unnamed_group_clauses(plain)
    if not (clauses or _ANONYMITY.search(plain) or _BARE_PASSIVE.search(plain)):
        return False
    if identified_speaker is not None:
        speaker = _speaker_only(identified_speaker)
        if _names_someone(speaker):
            if any(SourceVocabulary.from_text(clause).mentions_all(speaker) for clause in clauses):
                return False
            if _is_reported_as_speaking(speaker, plain if clauses else f"{plain}\n{strip_marks(paragraph)}"):
                return False
    return not _sentence_names_a_speaker(plain)


_NUMBER_WORD = r"(?:\d[\d.,]*|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|a\s+hundred|several|many)"
_QUANTIFIED_CHANGE = re.compile(
    r"\d\s*%|\bper\s?cent\b|\bpercentage\s+points?\b"
    r"|\b(?:doubl|tripl|trebl|quadrupl|quintupl|halv)(?:e|es|ed|ing)\b"
    rf"|\b{_NUMBER_WORD}[\s-]?fold\b"
    rf"|\b(?:{_NUMBER_WORD}\s+times|twice)\s+(?:more|less|fewer|higher|lower|greater|larger|bigger|smaller|faster|"
    r"as\s+(?:many|much|likely|high|large|big|often|fast))\b",
    re.I,
)
_LOOSE_CHANGE = re.compile(
    r"\b(?:surg(?:e|es|ed|ing)|jump(?:s|ed|ing)?|drop(?:s|ped|ping)?|soar(?:s|ed|ing)?|plung(?:e|es|ed|ing)|"
    r"spik(?:e|es|ed|ing)|plummet(?:s|ed|ing)?|skyrocket(?:s|ed|ing)?|ris(?:e|es|ing|en)|rose|fall(?:s|en|ing)?|fell|"
    r"increas(?:e|es|ed|ing)|decreas(?:e|es|ed|ing)|declin(?:e|es|ed|ing)|times\s+(?:more|less|higher|lower))\b",
    re.I,
)
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)"
)
_PERIOD = r"(?:day|week|month|quarter|year|decade|century|season|hour|summer|winter|autumn)s?"
_AMOUNT = r"(?:[$£€]\s?)?\d"
_BASELINE = re.compile(
    rf"\bfrom\s+(?:(?:about|around|nearly|roughly|just|under|over|a|an|the)\s+)*{_AMOUNT}"
    r"|\b(?:compared|comparison)\s+(?:with|to)\b|\brelative\s+to\b|\bversus\b|\bvs\b"
    r"|\bthan\s+(?:in|at|during|on|the|a|an|its|their|those|last|before)\b"
    r"|(?:%|\bper\s?cent)\s+of\b|\bout\s+of\s+(?:every\s+)?\d|\bone\s+in\s+(?:every\s+)?\w+"
    r"|\b\d[\d,]*\s+(?:in|of)\s+(?:the\s+)?\d"
    r"|\b(?:survey|sample|poll|study)\s+of\b|\bsample\s+size\b|\bsurveyed\b|\brespondents\b|\bparticipants\b|\bn\s?=\s?\d"
    r"|\b(?:year|month|quarter|week)[\s-](?:on|over)[\s-](?:year|month|quarter|week)\b|\bannual(?:ly|ised|ized)?\b"
    rf"|\bsince\s+\w+|\b(?:over|in|during|within)\s+(?:the\s+|its\s+|their\s+)?(?:past|last|first|second|third|fourth|final|previous)\s+(?:\w+\s+)?{_PERIOD}\b"
    r"|\b(?:per|for\s+every)\s+\d|\b(?:last|this|next|previous)\s+(?:spring|fall)\b"
    rf"|\b(?:last|this|previous|next|same|each|every|per|a|prior)\s+{_PERIOD}\b"
    rf"|\b(?:in|within|over|after)\s+(?:\w+\s+)?\w+\s+{_PERIOD}\b"
    r"|\b(?:in|by|between|during|until|before)\s+(?:early\s+|late\s+|mid-?)?(?:19|20)\d\d\b",
    re.I,
)
_IN_MONTH = re.compile(rf"\b(?:[Ii]n|[Bb]y|[Dd]uring|[Bb]etween|[Uu]ntil|[Bb]efore)\s+(?:early\s+|late\s+|mid-?)?{_MONTH}\b")


def quantified_change_span(sentence: str) -> tuple[int, int] | None:
    match = _QUANTIFIED_CHANGE.search(sentence)
    if match is None:
        return None
    lead = re.search(r"(?:[$£€]?\d[\d.,]*\s*)?\Z", sentence[max(0, match.start() - 30) : match.start()])
    return match.start() - len(lead.group()), match.end()


def lacks_denominator(sentence: str, paragraph: str, kind: ClaimKind) -> bool:
    relative = _QUANTIFIED_CHANGE.search(sentence) or (kind is ClaimKind.STATISTICAL and _LOOSE_CHANGE.search(sentence))
    return bool(relative) and not (_BASELINE.search(paragraph) or _IN_MONTH.search(paragraph))


_OPINION_CUE = re.compile(
    r"\b(?:ought\s+to|disgrace(?:ful)?|shameful|outrageous|appalling|deplorable|despicable|immoral|"
    r"morally\s+(?:right|wrong))\b",
    re.I,
)
_JUDGMENT = re.compile(
    r"\b(?:should|must|ought|deserves?|(?:i|we)\s+(?:think|believe|feel)|in\s+(?:my|our)\s+(?:view|opinion)|"
    r"good|bad|best|worst|worse|better|great|terrible|awful|horrible|wonderful|excellent|brilliant|beautiful|ugly|"
    r"mess|disasters?|disastrous|failures?|triumph|fair|unfair|unjust|wrong|foolish|stupid|reckless|absurd|ridiculous|"
    r"unacceptable|overdue|welcome|alarming|shocking|scandalous|scandal|embarrassing|embarrassment|insult|tragic|"
    r"tragedy|shame|worth|too\s+(?:many|much|few|little|high|low|expensive|slow|fast|big|small)|"
    r"\d+\s*%\s+(?:sure|certain|right|behind))\b",
    re.I,
)
_MEASUREMENT = re.compile(
    r"[$£€]\s?\d"
    r"|\b\d[\d,.]*\s*(?:(?:thousand|million|billion|trillion)\b|(?:square\s+|cubic\s+)?(?:millimet(?:re|er)s?|"
    r"centimet(?:re|er)s?|kilomet(?:re|er)s?|met(?:re|er)s?|mm|cm|km|miles?|feet|foot|inches|hectares?|acres?|"
    r"kilograms?|grams?|kg|tons?|tonnes?|lit(?:re|er)s?|gallons?|degrees|watts?|kilowatts?|megawatts?|gigawatts?|"
    r"dollars|pounds|euros|dinars|people|residents|workers|"
    r"employees|jobs|homes|houses|votes|voters|deaths|injuries|cases|students|pupils|patients|passengers|vehicles)\b)",
    re.I,
)


def states_a_measurement(quote: str) -> bool:
    return bool(_QUANTIFIED_CHANGE.search(quote) or _MEASUREMENT.search(quote))


_UNFALSIFIABLE = re.compile(
    r"\b(?:unknowable|unprovable|unfalsifiable)\b"
    r"|\b(?:can|could|will|may)\s+never\s+be\s+(?:known|proven|proved|disproven|disproved)\b"
    r"|\b(?:no\s?-?one|nobody)\s+(?:can|could|will)\s+ever\s+(?:know|prove|disprove)\b"
    r"|\bimpossible\s+to\s+(?:ever\s+)?(?:prove|disprove|know)\b"
    r"|\b(?:destined|fated)\s+to\b|\bdivine\s+(?:will|plan|providence)\b",
    re.I,
)


def classify_verifiability(
    kind: ClaimKind,
    *,
    quote: str,
    unresolved_reference: bool,
    about_future: bool,
    reported_speech: bool,
    missing_denominator: bool,
    reports_a_speaker: bool = False,
) -> VerifiabilityKind:
    opinion_cue = _OPINION_CUE.search(quote)
    if opinion_cue and not reported_speech:
        return VerifiabilityKind.NOT_CHECKABLE_OPINION
    if kind is ClaimKind.OPINION:
        measured = missing_denominator or states_a_measurement(quote)
        if not measured or opinion_cue or _JUDGMENT.search(quote):
            return VerifiabilityKind.NOT_CHECKABLE_OPINION
    if _UNFALSIFIABLE.search(quote):
        return VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE
    if (kind is ClaimKind.PREDICTION or about_future) and not reports_a_speaker:
        return VerifiabilityKind.NOT_CHECKABLE_FUTURE
    if missing_denominator or unresolved_reference:
        return VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT
    return VerifiabilityKind.CHECKABLE
