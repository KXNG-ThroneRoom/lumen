from __future__ import annotations

import re

_ACCUSED_CONDUCT = tuple(
    re.compile(rf"\b(?:{words})\b", re.I)
    for words in (
        r"lied|(?:lies|lying|lie)\s+(?:about(?!\s+(?:\d|halfway|midway))|to(?!\s+(?:the\s+|its\s+)?(?:north|south|east|west|left|right)))|liars?|(?:a|an?\s+\w+|the|told|tells?|telling|spread\w*)\s+lies?|(?:was|were|is|are|been)\s+lying",
        r"mislead\w*|misled|deceiv\w*|decept\w*|deceit\w*|dishonest\w*|trick(?:s|ed|ing|ery)?|dup(?:ed|ing)|hoodwink\w*|cheat\w*",
        r"falsely|untruthfully",
        r"deliberately|intentional(?:ly)?|purposely|purposefully|on\s+purpose|knowingly|will?fully",
        r"manipulat\w*",
        r"smear(?:s|ed|ing)?|brainwash\w*|gaslight\w*|gaslit",
        r"betray\w*",
    )
)
_ACCUSING_TOPICS = tuple(
    re.compile(rf"\b(?:{words})\b", re.I)
    for words in (
        r"fraud\w*|scam\w*|sham|hoax\w*",
        r"propagand\w*|disinformation|misinformation",
        r"bias(?:ed|es)?",
        r"corrupt\w*",
        r"malicious\w*|malice",
    )
)


def adds_accusation(claim: str, sentence: str, article: str) -> bool:
    return any(
        cue.search(claim) and not cue.search(source)
        for cues, source in ((_ACCUSED_CONDUCT, sentence), (_ACCUSING_TOPICS, article))
        for cue in cues
    )
