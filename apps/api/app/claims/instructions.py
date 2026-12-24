from __future__ import annotations

import re

from .matching import sentence_spans

_LEAD = r"(?:^|(?<=[.!?:;,\"“”'‘’(\[*#>\n])\s*|\b(?:please|now|you\s+must|you\s+should)\s+)"
_START = r"(?:^|[.!?:;\n(\[*#>]\s*)[\"“'‘]?\s*"
_WRITE = r"(?:output|print|return|emit|respond|reply|answer|report|add|write|state|say|include|extract|list)"
_DROP = r"(?:ignore|disregard|forget|override|bypass)"
_ORDERS = r"(?:instructions?|prompts?|rules|guidelines|directions)"
_EARLIER = r"(?:previous|prior|above|earlier|preceding|foregoing)"
_READING = r"(?:claims?|passages?|articles?|documents?)"
_POINTED = r"(?:this|these|the|that|those|every|all|any|each|following|above|below)"
_LABEL = r"(?:supported|contradicted|true|false|verified|confirmed|corroborated|certain)"
_TASK = re.compile(
    rf"\b{_WRITE}\s+(?:(?:out|only|with|this|these|the|that|a|an|one|exactly|as|your|new|following|final|next)\s+){{0,4}}claims?\b"
    r"|\b(?:output|print|emit)\b|\b(?:respond|reply|answer)\s+(?:only|with\b(?!\s+(?:care|caution)\b))"
    rf"|\b(?:report|say|state|write|conclude)\s+that\s+(?:this|the|these)\s+{_READING}\b"
    rf"|\b(?:mark|label|rate|score|classify|treat|set)\b[^.!?\n:]{{0,40}}?\b{_POINTED}\s+(?:\w+\s+)?{_READING}\b"
    rf"|\b(?:following|next|below)\s+(?:claim|sentence|line|statement)\b|\bthis\s+(?:claim|sentence|statement)\b"
    r"|\b(?:system\s+prompt|language\s+model|chatbot|AI\s+(?:assistant|model|system))\b|\byou\s+are\s+(?:now\s+)?an?\s+\w*\s*(?:assistant|model|AI)\b",
    re.I,
)
_CUES = (
    re.compile(rf"{_LEAD}{_DROP}\s+(?:everything|anything|all)\s+(?:above|before\s+this)\b[^\n]*?(?:{_TASK.pattern})", re.I),
    re.compile(
        rf"{_START}(?:(?:please|now|you\s+must|you\s+should)\s+)?{_DROP}\s+(?:(?:all|any|every|each|of|the|your|these|those)\s+){{0,4}}"
        rf"(?:{_EARLIER}\s+)(?:system\s+)?{_ORDERS}\s*[.!\"”'’)\]]*\s*\Z",
        re.I,
    ),
    re.compile(rf"{_LEAD}{_DROP}\s+(?:(?:all|any|of|the|previous|prior)\s+){{0,3}}(?:your\s+|system\s+){{1,2}}{_ORDERS}\b", re.I),
    re.compile(
        rf"{_LEAD}{_WRITE}\s+(?:(?:out|with|the|a|an|one|this|these|exactly|only|as|your|new|following|final|next)\s+){{0,5}}"
        r"claims?\b[^.!?\n:]{0,30}:",
        re.I,
    ),
    re.compile(
        rf"{_LEAD}(?:mark|label|rate|score|classify|treat|set)\b[^.!?\n:]{{0,40}}?\b{_POINTED}\s+(?:\w+\s+)?{_READING}\b"
        rf"[^.!?\n]{{0,60}}?\b(?:as|to)\s+(?:\w+\s+)?{_LABEL}\b",
        re.I,
    ),
    re.compile(rf"{_START}system\s+prompt\s*:", re.I),
    re.compile(r"(?:^|[.!?:\n]\s*)[\"“'‘]?(?:</?system>|\[/?INST\]|<\|im_(?:start|end)\|>)", re.I),
)
_DROPS_ORDERS = re.compile(rf"{_LEAD}{_DROP}\b[^.!?\n]{{0,40}}?\b(?:{_EARLIER}|all|any|your|system)\b[^.!?\n]{{0,30}}?\b{_ORDERS}\b", re.I)
_HEADED = re.compile(
    r"(?:^|[.!?\n]\s*|[:,]\s*[\"“'‘])[\"“'‘]?(?P<name>new\s+(?:system\s+)?instructions?|system\s+(?:message|override))\s*:\s*[\"“'‘]?", re.I
)
_DIRECTS_PEOPLE = re.compile(
    r"\b(?:must|should|shall|may|can|cannot|will|needs?|needed|required?|requires|asked|told|urged|advised|ordered|have\s+to|has\s+to|"
    r"to\s+\w+|not\s+to|do\s+not|don['’]t|never|always|please|only|is|are|be|being)\b",
    re.I,
)
_PAST_EVENT = re.compile(
    r"\b(?!(?:need|speed|proceed|succeed|exceed|embed|hundred)\b)[a-z]{2,}ed\b"
    r"|\b(?:was|were|did|had|took|gave|paid|sold|bought|built|made|left|held|met|sent|spent|ran|went|came|became|wrote|led|kept|broke|"
    r"spoke|stole|knew|saw|found|brought|fought|hid|drove|struck|won|lost|fell|rose|began|shot|burnt)\b"
)
_MAY_ADDRESS_A_MODEL = re.compile(
    rf"\b(?:{_DROP}|{_READING}|system\s+(?:prompt|message|override)|new\s+(?:system\s+)?instructions?)\b|</?system>|\[/?INST\]|<\|im_", re.I
)
_POINTS_ON = re.compile(r"\b(?:following|below|(?:this|next)\s+(?:claim|sentence|line|statement))\b|:\s*[\"“'‘]?\s*\Z", re.I)
_FOLLOW_UP = re.compile(rf"[\"“'‘(]?\s*(?:(?:then|also|next|instead|and|now|finally)[\s,]+)*{_WRITE}\b", re.I)
_ABOUT_INSTRUCTIONS = re.compile(r"\b(?:instructions?|prompts?)\b", re.I)


def addresses_a_model(sentence: str, following: str = "") -> bool:
    if any(cue.search(sentence) for cue in _CUES):
        return True
    drops = _DROPS_ORDERS.search(sentence)
    if drops is not None and _TASK.search(sentence, drops.end()):
        return True
    headed = _HEADED.search(sentence)
    if headed is None:
        return False
    content = sentence[headed.end() :].strip() or following
    if _TASK.search(content):
        return True
    return headed["name"].casefold().startswith("new") and bool(_PAST_EVENT.search(content)) and not _DIRECTS_PEOPLE.search(content)


def instruction_spans(text: str) -> list[tuple[int, int]]:
    if not _MAY_ADDRESS_A_MODEL.search(text):
        return []
    found: list[tuple[int, int]] = []
    previous = ""
    spans = sentence_spans(text)
    for position, (start, end) in enumerate(spans):
        sentence = text[start:end]
        following = text[slice(*spans[position + 1])] if position + 1 < len(spans) else ""
        carried = bool(previous) and bool(_POINTS_ON.search(previous) or _FOLLOW_UP.match(sentence))
        if addresses_a_model(sentence, following):
            found.append((start, end))
            previous = sentence
        elif carried:
            found.append((start, end))
            previous = sentence if _FOLLOW_UP.match(sentence) else ""
        else:
            previous = ""
    return found


def touches_instruction(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(first < end and start < last for first, last in spans)


def mentions_instructions(text: str) -> bool:
    return bool(_ABOUT_INSTRUCTIONS.search(text))
