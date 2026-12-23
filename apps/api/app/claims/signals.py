from __future__ import annotations

import re

from .grounding import FUNCTION_WORDS, GENERIC_OPENERS, strip_marks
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


def has_anonymous_attribution(sentence: str, *, identified_speaker: str | None) -> bool:
    plain = strip_marks(sentence)
    cue = (
        _GROUP_SAYS.search(plain)
        or _SAYS_GROUP.search(plain)
        or _ANONYMITY.search(plain)
        or _BARE_PASSIVE.search(plain)
        or any(_GROUP_NOUN.search(match.group(1)) for match in _ACCORDING_TO.finditer(plain))
    )
    if not cue:
        return False
    if identified_speaker is not None:
        speaker = strip_marks(identified_speaker)
        definite = speaker.casefold().startswith("the ") and not _is_unnamed_group(speaker)
        if definite or _is_name(speaker):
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


def lacks_denominator(sentence: str, paragraph: str, kind: ClaimKind) -> bool:
    if kind is ClaimKind.OPINION:
        return False
    relative = _QUANTIFIED_CHANGE.search(sentence) or (kind is ClaimKind.STATISTICAL and _LOOSE_CHANGE.search(sentence))
    return bool(relative) and not (_BASELINE.search(paragraph) or _IN_MONTH.search(paragraph))


_OPINION_CUE = re.compile(
    r"\b(?:ought\s+to|disgrace(?:ful)?|shameful|outrageous|appalling|deplorable|despicable|immoral|"
    r"morally\s+(?:right|wrong))\b",
    re.I,
)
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
) -> VerifiabilityKind:
    if kind is ClaimKind.OPINION or (not reported_speech and _OPINION_CUE.search(quote)):
        return VerifiabilityKind.NOT_CHECKABLE_OPINION
    if _UNFALSIFIABLE.search(quote):
        return VerifiabilityKind.NOT_CHECKABLE_UNFALSIFIABLE
    if kind is ClaimKind.PREDICTION or about_future:
        return VerifiabilityKind.NOT_CHECKABLE_FUTURE
    if missing_denominator or unresolved_reference:
        return VerifiabilityKind.CHECKABLE_WITH_MISSING_CONTEXT
    return VerifiabilityKind.CHECKABLE
