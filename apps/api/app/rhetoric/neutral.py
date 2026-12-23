from __future__ import annotations

import re
import unicodedata

FORBIDDEN_INTENT_WORDS: tuple[str, ...] = (
    "propagandist", "propaganda", "biased", "manipulates", "manipulative", "lies", "lying", "liar", "agenda", "smear",
    "deceptive", "deceiving", "malicious", "dishonest", "brainwash", "disinformation campaign",
)
_FORBIDDEN = re.compile(
    r"(?<![^\W_])(?:propagand\w*|bias(?:ed|es|ing)?|manipulat\w*|lie[sd]?|lying|liars?|agendas?|smear\w*|decei[tv]\w*|"
    r"decepti\w*|malic\w*|dishonest\w*|brainwash\w*|disinform\w*|misinform\w*|mislead\w*|misled|deliberately|"
    r"intentionally)(?![^\W_])"
)


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in folded if not unicodedata.combining(ch) and unicodedata.category(ch) != "Cf").casefold()


def contains_forbidden_intent_word(text: str) -> bool:
    return bool(_FORBIDDEN.search(_plain(text)))


def require_no_intent_words(text: str) -> str:
    if contains_forbidden_intent_word(text):
        raise ValueError("generated framing text must not accuse anyone of an intent or a character flaw")
    return text
