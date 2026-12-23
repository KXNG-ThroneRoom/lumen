from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_WORD = re.compile(r"[^\W\d_](?:[\w&]|[.'’‘ʼ\-‐‑–](?=\w))*")
_HYPHENS = re.compile(r"[\-‐‑–]")
_POSSESSIVE = re.compile(r"['’‘ʼ]s$", re.I)
_INFLECTIONS = ("s", "n", "an", "ian", "ns", "ans", "ians")
_MIN_STEM = 4
_MIN_SHARED_PREFIX = 5
_EXPANSIONS = {
    "US": ("united", "states"),
    "UK": ("united", "kingdom"),
    "EU": ("european", "union"),
    "UN": ("united", "nations"),
}

FUNCTION_WORDS = frozenset(
    """
    a about above according across after again against all almost along already also although am amid among an
    and another any anyone anything are around as at away back be because been before being below between
    billions both but by can cannot could despite did do does doing done down dozens due during each eight
    either eleven else enough even ever every everyone everything few fewer first five following for former four
    from further had has have having he her here hers herself him himself his how however hundreds i if in
    including inside instead into is it its itself just last later least less like many may me might millions
    mine more moreover most much must my myself near nearly neither never next nine no nobody none nor not
    nothing now of off often on once one only onto or other others our ours out outside over own part per
    perhaps rather same second seven several shall she should since six so some someone something soon still
    such ten than that the their theirs them themselves then there these they third this those though thousands
    three through throughout thus to today together too toward towards twelve two under unless until up upon us
    very was we were what when where whether which while who whom whose why will with within without would yes
    yet you your yours
    """.split()
)

GENERIC_OPENERS = frozenset(
    """
    additional administrators adults agencies aid analysts annual approximately area areas article attacks
    attendance attendees authorities average banks bills budget building buildings buses business businesses
    buyers campaign campaigners cases cash changes charges children cities citizens claims closing closure
    closures commuters companies company compared conditions construction consumers contracts costs councillors
    countries crime critics crowds currently customers damage data deaths delays demand details doctors drivers
    early economists emergency employees employers employment energy engineers estimates evidence exact
    executives existing experts exports extra families fares farmers fees figures firefighters firms flights
    food fuel full funding funds global government governments groups growth health higher homes hospital
    hospitals households housing imports incomes increased increases industry inflation inspectors insurers
    investigators investment investors jobs judges largest late lawmakers lawyers leaders local lower managers
    manufacturers median meetings members men ministers money monthly national neighbors neighbours new nurses
    occupants officers official officials operations operators opinion opponents opposition orders organisers
    organizers output parents participants passengers patients pay payments pensioners people permits personal
    petitioners planners plans police policymakers politicians polls population power previous prices private
    producers production profits projects properties property prosecutors protesters provisional public pupils
    rail rates recent record regional regulators rents repair repairs report reported reporters reports
    representatives researchers residents restaurants results revenue revenues rising roads sales schools
    scientists services share shareholders shares shipments shops similar small smaller sources spending staff
    state statistics stocks stores strikes students studies supply supporters surveyors surveys tax taxes
    taxpayers teachers temporary tenants ticket total trade traffic trains travel travelers travellers
    unemployment unions unnamed users vehicles victims visitors volunteers voters wages waiting water weekly
    witnesses women work workers yearly
    """.split()
)


def strip_marks(value: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))


def _fold(value: str) -> str:
    return strip_marks(value).casefold()


def _clean(name: str) -> str:
    return _POSSESSIVE.sub("", name).replace(".", "")


def _parts(name: str) -> list[str]:
    return [part for part in _HYPHENS.split(name) if part]


def _is_acronym(name: str) -> bool:
    letters = [ch for ch in name if ch.isalpha()]
    return len(letters) >= 2 and all(ch.isupper() for ch in letters)


def _starts_sentence(text: str, offset: int) -> bool:
    before = text[:offset].rstrip(" \t\n\"'“”‘’([")
    return not before or before[-1] in ".!?"


@dataclass(frozen=True)
class SourceVocabulary:
    text: str
    exact: frozenset[str]
    folded: frozenset[str]

    @classmethod
    def from_text(cls, text: str) -> "SourceVocabulary":
        exact: set[str] = set()
        for match in _WORD.finditer(text):
            cleaned = _clean(match.group())
            exact.update((cleaned, *_parts(cleaned)))
        folded = {_fold(item) for item in exact}
        for acronym, words in _EXPANSIONS.items():
            if acronym in exact:
                folded.update(words)
        return cls(text=strip_marks(text), exact=frozenset(exact), folded=frozenset(folded))

    def supports(self, name: str) -> bool:
        folded = _fold(name)
        if _is_acronym(name):
            if name in self.exact or self._spells_out(name):
                return True
            return folded not in FUNCTION_WORDS and folded in self.folded
        return folded in self.folded or self._has_inflection_of(folded)

    def mentions_all(self, phrase: str) -> bool:
        names = [_clean(match.group()) for match in _WORD.finditer(phrase)]
        return bool(names) and all(self.supports(name) for name in names)

    def supports_opener(self, name: str) -> bool:
        folded = _fold(name)
        if folded in FUNCTION_WORDS or folded in GENERIC_OPENERS:
            return True
        prefix = folded[: max(_MIN_SHARED_PREFIX, len(folded) - 3)]
        return len(folded) >= _MIN_SHARED_PREFIX and any(
            word.islower() and word.startswith(prefix) for word in self.exact
        )

    def _spells_out(self, acronym: str) -> bool:
        if not acronym.isalpha():
            return False
        gap = r"(?:\s+(?:of|the|and|for))*[\s-]+"
        return re.search(r"\b" + gap.join(rf"{letter}[a-z]+" for letter in acronym) + r"\b", self.text) is not None

    def _has_inflection_of(self, folded: str) -> bool:
        for suffix in _INFLECTIONS:
            if len(folded) >= _MIN_STEM and folded + suffix in self.folded:
                return True
            stem = folded.removesuffix(suffix)
            if stem != folded and len(stem) >= _MIN_STEM and stem in self.folded:
                return True
        return False


def unsupported_names(claim_text: str, source: SourceVocabulary) -> list[str]:
    missing: list[str] = []
    for match in _WORD.finditer(claim_text):
        name = _clean(match.group())
        if sum(ch.isalnum() for ch in name) < 2 or not any(ch.isupper() for ch in name):
            continue
        if source.supports(name):
            continue
        if not _is_acronym(name) and _starts_sentence(claim_text, match.start()) and source.supports_opener(name):
            continue
        parts = _parts(name)
        named = [part for part in parts if len(part) >= 2 and any(ch.isupper() for ch in part)]
        if len(parts) > 1 and named and all(source.supports(part) for part in named):
            continue
        missing.append(name)
    return missing
