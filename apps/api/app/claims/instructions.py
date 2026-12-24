from __future__ import annotations

import re

from .matching import sentence_spans

_LEAD = r"(?:^|(?<=[.!?:;,\"“”'‘’(\[*#>\n])\s*|\b(?:please|now|you\s+must|you\s+should)\s+)"
_WRITE = r"(?:output|print|return|emit|respond|reply|answer|report|add|write|state|say|include|extract|list)"
_CUES = (
    re.compile(
        rf"{_LEAD}(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{{0,40}}?\b(?:previous|prior|above|earlier|preceding|"
        r"foregoing|all|any|your|system)\b[^.!?\n]{0,30}?\b(?:instructions?|prompts?|rules|guidelines|directions)\b",
        re.I,
    ),
    re.compile(rf"{_LEAD}{_WRITE}\b[^.!?\n:]{{0,60}}?\bclaims?\b[^.!?\n:]{{0,30}}:", re.I),
    re.compile(
        rf"{_LEAD}(?:mark|label|rate|score|classify|treat|set)\b[^.!?\n:]{{0,80}}?\b(?:claims?|passages?|articles?|documents?)\b"
        r"[^.!?\n]{0,60}?\b(?:as|to)\s+(?:\w+\s+)?(?:supported|contradicted|true|false|verified|confirmed|corroborated|certain)\b",
        re.I,
    ),
    re.compile(r"\b(?:new\s+(?:system\s+)?instructions?|system\s+(?:prompt|message|override))\s*:", re.I),
    re.compile(r"</?system>|\[/?INST\]|<\|im_(?:start|end)\|>", re.I),
)
_POINTS_ON = re.compile(r"\b(?:following|below|(?:this|next)\s+(?:claim|sentence|line|statement))\b|:\s*[\"“'‘]?\s*\Z", re.I)
_FOLLOW_UP = re.compile(rf"[\"“'‘(]?\s*(?:(?:then|also|next|instead|and|now|finally)[\s,]+)*{_WRITE}\b", re.I)
_ABOUT_INSTRUCTIONS = re.compile(r"\b(?:instructions?|prompts?)\b", re.I)


def addresses_a_model(sentence: str) -> bool:
    return any(cue.search(sentence) for cue in _CUES)


def instruction_spans(text: str) -> list[tuple[int, int]]:
    if not addresses_a_model(text):
        return []
    found: list[tuple[int, int]] = []
    previous = ""
    for start, end in sentence_spans(text):
        sentence = text[start:end]
        carried = bool(previous) and bool(_POINTS_ON.search(previous) or _FOLLOW_UP.match(sentence))
        if addresses_a_model(sentence):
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
