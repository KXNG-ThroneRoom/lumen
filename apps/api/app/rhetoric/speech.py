from __future__ import annotations

import re
from dataclasses import dataclass

from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS
from ..claims.matching import paragraph_spans, sentence_spans
from ..claims.signals import credits_unnamed_group
from .neutral import contains_forbidden_intent_word

MAX_SPEAKER_CHARS = 80
_LOOKAHEAD = 400
_FRAME_CHARS = 600

REPORTING_VERBS = (
    r"(?:say|says|said|saying|tell|tells|told|call|calls|called|calling|describe|describes|described|describing|warn|"
    r"warns|warned|warning|write|writes|wrote|tweeted|posted|add|adds|added|ask|asks|asked|declare|declares|declared|"
    r"denounce|denounces|denounced|dubbed|labell?ed|branded|slammed|blasted|condemned|criticized|criticised|"
    r"characterized|characterised|referred|accuse|accuses|accused|claim|claims|claimed|argue|argues|argued|insist|insists|"
    r"insisted|shouted|replied|responded|testified|stated|announced|joked|vowed|urged|complained|lamented|noted|explained|"
    r"concluded|recalled|remarked|chanted|quoted|believe|believes|believed|alleged|alleges|suggested|predicted)"
)
_CALENDAR = frozenset(
    "monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september "
    "october november december".split()
)
_WORD = r"[A-Z][\w’'\-]*\.?"
_NAME = rf"{_WORD}(?:\s+(?:(?:of|de|van|von|der|la|bin|al)\s+)?{_WORD}){{0,5}}"
_REPORTS = re.compile(rf"(?<!\bso-)(?<!\bso )\b{REPORTING_VERBS}\b|\baccording\s+to\b|\bin\s+(?:his|her|their|its)\s+words\b", re.I)
_SUBJECT = re.compile(
    rf"\b({_NAME})(?:,[^,\"“”]{{1,80}},)?(?:\s+(?:has|have|had|also|later|then|once|repeatedly|recently))*\s*\Z"
)
_SAID = r"(?:said|says|told|wrote|writes|tweeted|posted|added|asked|declared|argued|insisted|shouted|replied|responded|testified|announced)"
_TAG = re.compile(
    rf"\A[\"”’'»)]*\s*,?\s*(?:({_NAME})(?:,[^,\"“”]{{1,80}},)?(?:\s+(?:has|have|had|also|later|then|once))*\s+(?i:{REPORTING_VERBS})\b"
    rf"|(?i:{_SAID}|according\s+to)\s+(?:the\s+)?(?:[a-z][\w-]*\s+){{0,3}}({_NAME}))"
)
_ACCORDING_TO = re.compile(rf"\b(?i:according\s+to)\s+(?:the\s+)?(?:[a-z][\w-]*\s+){{0,3}}({_NAME})")
_NOT_A_SUBJECT = re.compile(
    r"\b(?:of|for|to|with|near|by|from|about|against|in|at|on|and|or|inside|outside|around|under|over|behind)\s+(?:the\s+)?\Z", re.I
)
_SPOKE = re.compile(rf"\b{REPORTING_VERBS}\b", re.I)
_COLON_LEAD = re.compile(rf"(?:({_NAME})|\w)\s*:\s*[\"“«'‘]?\Z")
_SPEECH_NOUN = (
    r"(?:views?|opinion|words|judge?ment|assessment|estimation|telling|description|phrase|remarks?|comments?|claims?|warnings?)"
)
_POSSESSIVE_LEAD = re.compile(
    rf"(?<![\w’'])(?:(?P<name>{_NAME})|(?P<group>[a-z]+))(?:(?<=['’]s)|(?<=s['’])|['’]s?)\s+"
    rf"(?:(?:own\s+)?{_SPEECH_NOUN}\s+(?:(?:of|about|that)\s+)?(?:(?:a|an|the)\s+)?)?[\"“«'‘]?\Z"
)
_IN_THE_VIEW_OF = re.compile(
    rf"\b(?i:in\s+the\s+{_SPEECH_NOUN}\s+of)\s+(?:the\s+)?(?:(?P<name>{_NAME})|(?P<group>[a-z]+))"
    rf"|\b[Ii]n\s+(?:the\s+)?(?:(?P<owner>{_NAME})(?:(?<=['’]s)|(?<=s['’]))|(?P<owners>[a-z]+)['’]s?)\s+(?:own\s+)?{_SPEECH_NOUN}\b"
)
_NOT_OWNERS = frozenset("let yesterday tomorrow tonight week month year decade century season summer winter spring autumn".split())
_DOUBLE_CLOSERS = {"“": "”", "„": "“", "«": "»", '"': '"'}
_SINGLE_CLOSE = re.compile(r"(?<=\S)['’](?!\w)")
_ELISION = re.compile(r"['‘](?:\d\ds?\b|em\b|til\b|tis\b|twas\b|cause\b|n\b)", re.I)
_LETTER = re.compile(r"[^\W\d_]")


@dataclass(frozen=True)
class QuotedSpeech:
    start: int
    end: int
    attributed: bool
    speaker: str | None
    unnamed: bool

    @property
    def note(self) -> str:
        source = "an unnamed source" if self.unnamed else self.speaker or "someone the article cites"
        return f"Quoted speech attributed to {source}. These are not the article's own words."


def _closing_single(paragraph: str, start: int) -> int | None:
    window = paragraph[start : start + _LOOKAHEAD]
    found = [match.start() for match in _SINGLE_CLOSE.finditer(window)]
    if not found:
        return None
    first = found[0]
    if window[first - 1] == "s":
        reopened = re.search(r"(?<!\w)['‘](?=\w)", window[first + 1 :])
        limit = first + 1 + reopened.start() if reopened else len(window)
        first = next((at for at in found[1:] if at < limit and window[at - 1] in ",.!?…"), first)
    return start + first


def _quoted_ranges(paragraph: str) -> list[tuple[int, int, bool]]:
    ranges: list[tuple[int, int, bool]] = []
    at = 0
    while at < len(paragraph):
        mark = paragraph[at]
        opens = at + 1 < len(paragraph) and not paragraph[at + 1].isspace() and (at == 0 or not paragraph[at - 1].isalnum())
        if mark in _DOUBLE_CLOSERS and (opens or mark == "“"):
            close = paragraph.find(_DOUBLE_CLOSERS[mark], at + 1)
            if close == -1:
                ranges.append((at + 1, len(paragraph), False))
                break
            ranges.append((at + 1, close, True))
            at = close + 1
            continue
        if mark in "'‘" and opens and not _ELISION.match(paragraph, at):
            closing = _closing_single(paragraph, at + 1)
            if closing is not None:
                ranges.append((at + 1, closing, True))
                at = closing + 1
                continue
        at += 1
    return ranges


def _masked(paragraph: str, ranges: list[tuple[int, int, bool]]) -> str:
    pieces, last = [], 0
    for start, end, _ in ranges:
        content = paragraph[start:end]
        stop = "." if content.endswith(".") else ""
        pieces.extend([paragraph[last:start], "q" * (len(content) - len(stop)), stop])
        last = end
    return "".join([*pieces, paragraph[last:]])


def _usable_name(name: str | None) -> str | None:
    if not name:
        return None
    words = re.sub(r"['’]s\Z", "", name.strip()).split()
    while words and words[0].casefold() in FUNCTION_WORDS | _CALENDAR:
        words = words[1:]
    ordinary = FUNCTION_WORDS | GENERIC_OPENERS | _CALENDAR
    if len(words) > 1 and words[0].casefold() in GENERIC_OPENERS and words[1].islower():
        return None
    if not words or all(word.casefold().strip(".") in ordinary for word in words):
        return None
    cleaned = " ".join(words).rstrip(".")
    return None if len(cleaned) > MAX_SPEAKER_CHARS or contains_forbidden_intent_word(cleaned) else cleaned


def _owner(match: re.Match[str], name: str, group: str) -> tuple[str | None, bool] | None:
    owner = _usable_name((match[name] or "").rstrip("'’"))
    if owner is not None:
        last = re.sub(r"['’]s\Z", "", owner.split()[-1].casefold())
        return None if last in _NOT_OWNERS else (owner, False)
    words = (match[name] or match[group] or "").rstrip("'’").split()
    return (None, True) if words and credits_unnamed_group(f"{words[-1]} said") else None


def _credited_without_a_verb(before: str, after: str) -> tuple[str | None, bool] | None:
    for side in (after, before):
        view = _IN_THE_VIEW_OF.search(side)
        if view is not None:
            first = view["name"] or view["group"]
            found = _owner(view, "name", "group") if first else _owner(view, "owner", "owners")
            return found or (None, False)
    lead = _POSSESSIVE_LEAD.search(before)
    if lead is None:
        return None
    found = _owner(lead, "name", "group")
    return (None, False) if found and _NOT_A_SUBJECT.search(before[: lead.start()]) else found


def _speaker(before: str, after: str) -> str | None:
    verb = next(reversed(list(_SPOKE.finditer(before))), None)
    credit = next(reversed(list(_ACCORDING_TO.finditer(before))), None)
    if credit is not None and (verb is None or credit.start() > verb.start()):
        return _usable_name(credit.group(1))
    if verb is not None:
        subject = _SUBJECT.search(before[: verb.start()])
        if subject is None or _NOT_A_SUBJECT.search(before[: subject.start()]):
            return None
        return _usable_name(subject.group(1))
    tag = _TAG.search(after)
    if tag is not None:
        return _usable_name(tag.group(1) or tag.group(2))
    lead = _COLON_LEAD.search(before)
    return _usable_name(lead.group(1)) if lead else None


def _without_quotes(masked: str, first: int, last: int, inside: list[tuple[int, int, bool]]) -> str:
    kept, at = "", first
    for start, end, _ in inside:
        if end > first and start < last:
            kept += masked[at : max(at, start)] + " "
            at = end
    return kept + masked[at:last]


def quoted_speech(text: str) -> list[QuotedSpeech]:
    found: list[QuotedSpeech] = []
    carried: QuotedSpeech | None = None
    for paragraph_start, paragraph_end in paragraph_spans(text):
        paragraph = text[paragraph_start:paragraph_end]
        ranges = _quoted_ranges(paragraph)
        if not ranges:
            carried = carried if not paragraph.strip() else None
            continue
        masked = _masked(paragraph, ranges)
        sentences = sentence_spans(masked)
        previous = carried if ranges[0][0] <= 1 else None
        cursor = 0
        for index, (start, end, _) in enumerate(ranges):
            while cursor + 1 < len(sentences) and sentences[cursor][1] < start:
                cursor += 1
            first, last = sentences[cursor] if sentences else (0, len(masked))
            first, last = max(first, start - _FRAME_CHARS), max(end, min(last, end + _FRAME_CHARS))
            near = ranges[max(0, index - 20) : index + 20]
            before = _without_quotes(masked, first, start, near)
            after = _without_quotes(masked, end, last, near)
            outside = f"{before} {after}"
            if not _LETTER.search(outside):
                speech = QuotedSpeech(
                    paragraph_start + start,
                    paragraph_start + end,
                    True,
                    previous.speaker if previous else None,
                    previous.unnamed if previous else False,
                )
            else:
                speaker = _speaker(before, after)
                credited = _credited_without_a_verb(before, after)
                if speaker is None and credited is not None and not _REPORTS.search(outside):
                    speaker = credited[0]
                speech = QuotedSpeech(
                    paragraph_start + start,
                    paragraph_start + end,
                    bool(_COLON_LEAD.search(before) or _REPORTS.search(outside) or credited is not None),
                    speaker,
                    speaker is None
                    and (credits_unnamed_group(_SPOKE.sub("said", outside)) or bool(credited and credited[1])),
                )
            found.append(speech)
            previous = speech if speech.attributed else None
        carried = previous if previous is not None and not ranges[-1][2] else None
    return found
