from __future__ import annotations

import re
import unicodedata

FORBIDDEN_INTENT_WORDS: tuple[str, ...] = (
    "propagandist", "propaganda", "propagandize", "biased", "manipulates", "manipulative", "lies", "lying", "liar", "agenda",
    "smear", "deceptive", "deceiving", "malicious", "dishonest", "brainwash", "brainwashing", "disinformation campaign",
    "deliberate", "deliberately", "intentional", "intentionally", "purposely", "purposefully", "on purpose", "knowingly",
    "willfully", "wilfully", "trick", "tricked", "tricking", "tricks", "fraud", "fraudulent", "in bad faith", "bad faith",
    "designed to", "trying to scare", "trying to mislead", "trying to frighten", "meant to mislead", "meant to frighten",
    "spin doctor", "gaslight", "gaslighting",
)
_TERMS = (
    r"(?:propagand\w*|bias(?:ed|es|ing)?|manipulat\w*|lie[sd]?|lying|liars?|agendas?|smear\w*|decei[tv]\w*|"
    r"decepti\w*|malic\w*|dishonest\w*|brainwash\w*|disinform\w*|misinform\w*|mislead\w*|misled|deliberate(?:ly)?|"
    r"intentional(?:ly)?|purposely|purposeful(?:ly)?|on purpose|knowingly|will?ful(?:ly)?|trick(?:s|ed|ing|ery|sters?)?|"
    r"fraud\w*|bad faith|designed to|(?:try|tries|tried|trying|meant|means|intend(?:s|ed|ing)?|aim(?:s|ed|ing)?|"
    r"want(?:s|ed|ing)?|seek(?:s|ing)?|sought|hop(?:es|ed|ing)) to (?:scare|frighten|terrify|fool|confuse)|"
    r"spin doctor\w*|gaslight\w*|gaslit)"
)
_FORBIDDEN = re.compile(rf"(?<![^\W_]){_TERMS}(?![^\W_])")
_FORBIDDEN_LETTERS = re.compile(_TERMS)
_LOOKALIKES = str.maketrans(
    {
        lookalike: latin
        for latin, group in {
            "a": "\u0430\u0410\u03b1\u0391\u0251\u1d00",
            "b": "\u0432\u0412\u0392\u03b2\u0253\u0299\u042c\u044c",
            "c": "\u0441\u0421\u03f2\u03f9\u1d04",
            "d": "\u0501\u0500\u0257\u0111\u0110\u1d05",
            "e": "\u0435\u0415\u03b5\u0395\u0454\u0404\u04bd\u0259\u1d07",
            "f": "\u0192\u03dd\ua730",
            "g": "\u0261\u0581\u0262",
            "h": "\u04bb\u04ba\u043d\u041d\u0397\u0570\u029c",
            "i": "\u0456\u0406\u03b9\u0399\u0131\u026a\u04c0\u04cf\u0269",
            "j": "\u0458\u0408\u03f3\u1d0a",
            "k": "\u043a\u041a\u03ba\u039a\u1d0b",
            "l": "\u0142\u0141\u026d\u029f",
            "m": "\u043c\u041c\u039c\u1d0d",
            "n": "\u039d\u0578\u03b7\u043f\u0274",
            "o": "\u043e\u041e\u03bf\u039f\u03c3\u0585\u00f8\u00d8\u1d0f",
            "p": "\u0440\u0420\u03c1\u03a1\u1d18",
            "q": "\u051b\u051a\u0566",
            "r": "\u0433\u0280",
            "s": "\u0455\u0405\ua731",
            "t": "\u0442\u0422\u03c4\u03a4\u1d1b",
            "u": "\u057d\u03c5\u1d1c",
            "v": "\u0475\u0474\u03bd\u1d20",
            "w": "\u051d\u051c\u0461\u03c9\u1d21",
            "x": "\u0445\u0425\u03c7\u03a7",
            "y": "\u0443\u0423\u03a5\u04af\u04ae\u03b3\u028f",
            "z": "\u0396\u1d22",
            "-": "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u02d7\u30fb\u00b7\u2022",
        }.items()
        for lookalike in group
    }
)
_BLANKS = frozenset("\u115f\u1160\u2800")
_BREAK = re.compile(r"[-_]+")
_INNER_BREAK = re.compile(r"(?<=[^\W_])(?:[-_.*'\u2019]+|-\s+)(?=[^\W_])")
_SPELLED_OUT = re.compile(r"(?<![^\W_])[^\W_](?:[\s\-_.*]+[^\W_](?![^\W_])){2,}")


def _plain(text: str) -> str:
    kept = (
        ch
        for ch in unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
        if unicodedata.category(ch)[0] != "M" and unicodedata.category(ch) != "Cf" and ch not in _BLANKS
    )
    return "".join(kept).translate(_LOOKALIKES).casefold()


def contains_forbidden_intent_word(text: str) -> bool:
    plain = " ".join(_plain(text).split())
    spaced = " ".join(_BREAK.sub(" ", plain).split())
    closed = _INNER_BREAK.sub("", plain)
    if any(_FORBIDDEN.search(reading) for reading in (plain, spaced, closed)):
        return True
    return any(_FORBIDDEN_LETTERS.search(re.sub(r"[\W_]+", "", match.group())) for match in _SPELLED_OUT.finditer(plain))


def require_no_intent_words(text: str) -> str:
    if contains_forbidden_intent_word(text):
        raise ValueError("generated framing text must not accuse anyone of an intent or a character flaw")
    return text
