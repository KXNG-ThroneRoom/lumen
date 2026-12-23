from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import cached_property

from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS, strip_marks

MAX_NEGATION_WORDS = 6
APPROXIMATE_MARGIN = 0.1
NEARBY_CHARS = 60

_SCAN = re.compile(
    r"(?P<pair>(?<![\w.,$£€])\d{1,3}[-–]\d{1,3}(?![\w%-]|\.\d))"
    r"|(?P<number>(?<![\w.])(?P<currency>[$£€])?\s?(?P<value>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<scale>thousand|million|billion|trillion|bn|k|m)\b)?"
    r"(?:[\s-]?(?P<ratio>%|percentage[\s-]points?|per\s?cent(?:age\s+points?)?))?(?!\w))"
    r"|(?P<word>[^\W_]*[^\W\d_][^\W_]*(?:['’ʼ][^\W\d_]+)*)"
    r"|(?P<boundary>[,;:()—]|\s[-–]\s)",
    re.I,
)
_SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9, "trillion": 1e12}
_SMALL_NUMBERS = {
    name: value
    for value, name in enumerate(
        "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen twenty".split(),
        start=2,
    )
} | {name: value * 10 for value, name in enumerate("thirty forty fifty sixty seventy eighty ninety".split(), start=3)}
_MONEY_WORDS = {"dollar": "$", "pound": "£", "euro": "€"}

MONTHS = frozenset(
    "january february march april may june july august september october november december".split()
)
WEEKDAYS = frozenset("monday tuesday wednesday thursday friday saturday sunday".split())
_TIME_WORDS = frozenset(
    "year years month months week weeks day days quarter quarters today yesterday tomorrow early late recently "
    "annual annually overnight ago morning evening afternoon night fiscal".split()
)
_REPORTING = frozenset(
    "say says said saying tell tells told state states stated report reports reported announce announces announced "
    "add adds added according statement confirm confirms confirmed show shows showed shown figures data also".split()
)
_CLAUSE_WORDS = frozenset(
    "and but while whereas although though because after before when as since despite until".split()
)
_IRREGULAR = {
    "took": "take", "taken": "take", "gave": "give", "given": "give", "paid": "pay", "sold": "sell",
    "bought": "buy", "built": "build", "made": "make", "left": "leave", "held": "hold", "met": "meet",
    "sent": "send", "spent": "spend", "ran": "run", "went": "go", "gone": "go", "came": "come",
    "became": "become", "wrote": "write", "written": "write", "led": "lead", "kept": "keep", "broke": "break",
    "broken": "break", "spoke": "speak", "spoken": "speak", "stole": "steal", "stolen": "steal",
    "knew": "know", "known": "know", "saw": "see", "seen": "see", "found": "find", "brought": "bring",
    "caught": "catch", "taught": "teach", "fought": "fight", "hid": "hide", "hidden": "hide",
    "drove": "drive", "driven": "drive", "flew": "fly", "flown": "fly", "struck": "strike", "died": "die",
    "sued": "sue", "burnt": "burn", "sank": "sink", "sunk": "sink", "hit": "hit", "quit": "quit",
}
_PLURALS = {"men": "man", "women": "woman", "children": "child", "news": "news"}

_AXES: dict[str, tuple[str, str]] = {
    "direction": (
        "rose rise rises rising risen increase increased increases increasing climb climbed climbs climbing grew grow "
        "grows growing grown surge surged surges surging jump jumped jumps jumping soar soared soars gain gained gains "
        "raise raised raises raising hike hiked hikes expand expanded expands double doubled doubles triple tripled "
        "higher",
        "fell fall falls falling fallen drop dropped drops dropping decline declined declines declining decrease "
        "decreased decreases decreasing cut cuts cutting reduce reduced reduces reducing lower lowered lowers lowering "
        "shrank shrink shrinks shrunk plunge plunged plunges slid slump slumped slash slashed halve halved",
    ),
    "approval": (
        "approve approved approves approving pass passed passes passing adopt adopted adopts adopting ratify ratified "
        "ratifies accept accepted accepts accepting",
        "veto vetoed vetoes block blocked blocks blocking",
    ),
    "support": ("support supported supports supporting back backed backs endorse endorsed endorses", "oppose opposed opposes opposing"),
    "operation": (
        "open opened opens opening reopen reopened reopens reopening",
        "close closed closes closing shut shuts shutting",
    ),
    "outcome": ("win won wins winning", "lose lost loses losing"),
    "activity": (
        "begin began begins begun start started starts launch launched launches resume resumed resumes",
        "end ended ends stop stopped stops halt halted halts cancel cancelled canceled cancels suspend suspended suspends",
    ),
    "ruling": ("convicted guilty", "acquitted innocent"),
    "permission": ("allow allowed allows permitted legalize legalized", "ban banned bans prohibit prohibited prohibits outlawed"),
    "safety": ("safe", "unsafe"),
    "legality": ("legal lawful constitutional", "illegal unlawful unconstitutional"),
}
_AXIS_OF = {
    word: (axis, sign)
    for axis, sides in _AXES.items()
    for sign, words in zip((1, -1), sides, strict=True)
    for word in words.split()
}
_REFUSALS = frozenset(
    "deny denied denies denying reject rejected rejects rejecting refute refuted refutes dismiss dismissed dismisses "
    "dispute disputed disputes".split()
)
_NEGATORS = frozenset("not no never neither nor none nobody without cannot".split())
_NEGATORS_BEFORE_TO = frozenset("fail failed fails refuse refused refuses decline declined declines".split())
_NOT_A_NEGATION_AFTER = frozenset("only just until merely".split())
_NO_FINDING = frozenset("evidence proof indication sign signs record".split())
_FALSITY = frozenset("false untrue incorrect baseless unfounded wrong".split())
_COPULAS = frozenset("is was are were be been as".split())
_POSSIBLE = frozenset(
    "might could possibly perhaps reportedly allegedly alleged likely unlikely whether unclear unconfirmed unknown "
    "rumored rumoured suspected appears seems appeared seemed".split()
)
_PLANNED = frozenset(
    "will would shall plan plans planned planning intend intends intended expect expects expected propose proposes "
    "proposed proposal promise promised promises pledge pledged vow vowed considering scheduled if unless won't".split()
)
_INTENDED = frozenset(
    "urged asked ordered advised told wants wanted hopes hoped seeks sought seeking tried tries trying attempted "
    "threatened demanded agreed vowed".split()
)
_REQUESTS_BEFORE_NOT = frozenset("urged asked ordered advised told warned".split())
_QUALIFIERS = frozenset(
    "all every each some most many few several only both first second third fourth last former once before after "
    "until since inside outside without except than half partly mostly deputy acting vice interim assistant ex "
    "north south east west nearly almost hardly barely scarcely falsely".split()
)
_NARROWING = frozenset(
    "some most few only former second third fourth once half partly mostly deputy acting vice interim assistant ex except "
    "nearly almost hardly barely scarcely falsely".split()
)
_PREPOSITIONS = frozenset("in of at on from near for with to by within across under over into about around".split())
_DETERMINERS = frozenset("a an the its his her their our this that these those".split())
_RATE_LEADS = frozenset("a an per each every".split())
_RATE_PERIODS = frozenset("hour day night week month quarter year".split())
_ROLES = {"from": "from", "to": "to", "at": "to", "by": "by"}
_YEAR_LEADS = frozenset(
    "in since until before after during by from to of between and early late mid fiscal the year through".split()
) | MONTHS
_LOWER_BOUND = frozenset("over above exceeding".split())
_UPPER_BOUND = frozenset("under below".split())
_APPROXIMATE = frozenset("about around roughly approximately nearly almost some".split())
_VOWEL = re.compile(r"[aeiouy]")


def stem(word: str) -> str:
    base = strip_marks(word).casefold().replace("’", "'").replace("ʼ", "'").removesuffix("'s")
    if base in _PLURALS:
        return _PLURALS[base]
    base = _IRREGULAR.get(base, base)
    if len(base) > 4 and base.endswith("ies"):
        base = base[:-3] + "y"
    elif base.endswith("ing") and len(base) >= 6 and _VOWEL.search(base[:-3]):
        base = base[:-3]
    elif base.endswith("ed") and not base.endswith("eed") and len(base) >= 5 and _VOWEL.search(base[:-2]):
        base = base[:-2]
    elif base.endswith("es") and len(base) > 4 and base[:-2].endswith(("s", "x", "z", "ch", "sh", "o")):
        base = base[:-2]
    elif base.endswith("s") and len(base) > 3 and not base.endswith(("ss", "us", "is")):
        base = base[:-1]
    if len(base) > 3 and base.endswith("e"):
        base = base[:-1]
    if len(base) > 3 and base[-1] == base[-2] and base[-1] not in "aeiou":
        base = base[:-1]
    return base


@dataclass(frozen=True)
class Piece:
    kind: str
    raw: str
    lower: str
    start: int
    end: int
    clause: int
    match: re.Match[str]


@dataclass(frozen=True)
class Term:
    key: str
    index: int
    clause: int
    named: bool
    action: bool


@dataclass(frozen=True)
class AxisWord:
    axis: str
    sign: int
    index: int
    clause: int


@dataclass(frozen=True)
class Quantity:
    low: float
    high: float
    unit: str
    nouns: frozenset[str]
    role: str | None
    index: int
    clause: int
    shown: str
    rate: str | None = None


@dataclass(frozen=True)
class DatePart:
    unit: str
    value: str
    index: int
    clause: int


@dataclass(frozen=True)
class Hedge:
    kind: str
    clause: int


@dataclass
class Reading:
    text: str
    pieces: list[Piece]
    terms: list[Term] = field(default_factory=list)
    axes: list[AxisWord] = field(default_factory=list)
    refusals: list[int] = field(default_factory=list)
    quantities: list[Quantity] = field(default_factory=list)
    dates: list[DatePart] = field(default_factory=list)
    hedges: list[Hedge] = field(default_factory=list)
    negators: list[int] = field(default_factory=list)
    denies_all: bool = False
    unsettled: bool = False

    @cached_property
    def keys(self) -> frozenset[str]:
        return frozenset(term.key for term in self.terms)

    @cached_property
    def names(self) -> list[tuple[str, ...]]:
        groups: list[list[Term]] = []
        for term in self.terms:
            if not term.named:
                continue
            previous = groups[-1][-1] if groups else None
            if (
                previous is not None
                and term.index == previous.index + 1
                and not self.text[self.pieces[previous.index].end : self.pieces[term.index].start].strip()
            ):
                groups[-1].append(term)
            else:
                groups.append([term])
        return list(dict.fromkeys(tuple(term.key for term in group) for group in groups))

    @cached_property
    def name_keys(self) -> frozenset[str]:
        return frozenset(key for group in self.names for key in group)

    @cached_property
    def plain_terms(self) -> dict[str, bool]:
        found: dict[str, bool] = {}
        for term in self.terms:
            if term.key not in self.name_keys:
                found[term.key] = found.get(term.key, False) or term.action
        return found

    def arguments(self, index: int, clause: int) -> frozenset[str]:
        inside = [term for term in self.terms if term.clause == clause]
        found = {term.key for term in inside}
        if not any(term.index < index for term in inside):
            found |= {term.key for term in self.terms if term.clause < clause}
        return frozenset(found)

    def actors(self, index: int) -> frozenset[str]:
        found = {term.key for term in self.terms if term.named and term.index < index}
        agent = self.agent(index)
        return frozenset(found | ({agent} if agent else set()))

    def nearest_actors(self, index: int, clause: int) -> frozenset[str]:
        before = [term for term in self.terms if term.named and term.index < index]
        inside = [term for term in before if term.clause == clause]
        return frozenset({inside[-1].key} if inside else {term.key for term in before})

    def agent(self, index: int) -> str | None:
        clause = self.pieces[index].clause
        by = next(
            (at for at in range(index + 1, len(self.pieces)) if self.pieces[at].lower == "by" and self.pieces[at].clause == clause),
            None,
        )
        if by is None:
            return None
        named = [term for term in self.terms if term.named and term.index > by and term.clause == clause]
        for position, term in enumerate(named):
            if position + 1 == len(named) or named[position + 1].index != term.index + 1:
                return term.key
        return None

    def subject_head(self, index: int, clause: int) -> Term | None:
        for term in reversed([item for item in self.terms if item.index < index and item.clause == clause]):
            lead = [piece.lower for piece in self.pieces[max(0, term.index - 2) : term.index]]
            governed = bool(lead) and (
                lead[-1] in _PREPOSITIONS or (lead[-1] in _DETERMINERS and len(lead) == 2 and lead[0] in _PREPOSITIONS)
            )
            if not governed and not self.pieces[term.index].lower.endswith("ly"):
                return term
        return None

    def direct_object(self, index: int, clause: int) -> Term | None:
        by_index = {term.index: term for term in self.terms}
        for position in range(index + 1, min(len(self.pieces), index + 4)):
            piece = self.pieces[position]
            if piece.clause != clause or piece.lower in _PREPOSITIONS or piece.lower.endswith("ly"):
                return None
            if position in by_index:
                return by_index[position]
            if piece.lower not in _DETERMINERS:
                return None
        return None

    def qualifiers(self, clauses: set[int] | None = None) -> set[str]:
        bounded = {item.index - 1 for item in self.quantities}
        return {
            piece.lower
            for at, piece in enumerate(self.pieces)
            if piece.lower in _QUALIFIERS and at not in bounded and (clauses is None or piece.clause in clauses)
        }

    def narrowing(self, clauses: set[int]) -> set[str]:
        return self.qualifiers(clauses) & _NARROWING

    def leads(self, key: str) -> set[str]:
        return {self.pieces[term.index - 1].lower for term in self.terms if term.key == key and term.index > 0}

    def forms(self, key: str) -> set[str]:
        return {self.pieces[term.index].lower for term in self.terms if term.key == key}

    def is_passive(self) -> bool:
        return any(
            piece.lower == "by" and any(earlier.lower in _COPULAS for earlier in self.pieces[max(0, at - 4) : at])
            for at, piece in enumerate(self.pieces)
        )

    def negated(self, words: dict[int, str]) -> set[int]:
        found: set[int] = set()
        repeated: set[int] = set()
        for at in self.negators:
            scope = self._scope(at, words.get(at) == "refusal")
            axes = {axis.index for axis in self.axes if axis.index in scope}
            reached = axes or {term.index for term in self.terms if term.index in scope}
            repeated |= found & reached
            found |= reached
        if repeated:
            self.unsettled = True
        return found

    def _scope(self, at: int, refusal: bool) -> set[int]:
        origin = self.pieces[at]
        if refusal:
            passive = at > 0 and self.pieces[at - 1].lower in _COPULAS
            return set(range(len(self.pieces))) - {at} if passive else set(range(at + 1, len(self.pieces)))
        reach: set[int] = set()
        for position in range(at + 1, len(self.pieces)):
            if self.pieces[position].clause != origin.clause or len(reach) >= MAX_NEGATION_WORDS:
                break
            reach.add(position)
        return reach


def _pieces(text: str) -> list[Piece]:
    found: list[Piece] = []
    clause = 0
    for match in _SCAN.finditer(text):
        kind = str(match.lastgroup if match.lastgroup in ("pair", "word", "boundary") else "number")
        if kind == "boundary":
            clause += 1
            continue
        raw = match.group().strip()
        lower = strip_marks(raw).casefold().replace("’", "'").replace("ʼ", "'")
        if kind == "word" and lower in _CLAUSE_WORDS and not (lower == "and" and _joins_nouns(text, match)):
            clause += 1
        found.append(Piece(kind, raw, lower, match.start(), match.end(), clause, match))
    return found


def _joins_nouns(text: str, match: re.Match[str]) -> bool:
    before = re.search(r"([^\W\d_]+)\s*\Z", text[max(0, match.start() - NEARBY_CHARS) : match.start()])
    after = re.match(r"\s*([^\W\d_]+)", text[match.end() : match.end() + NEARBY_CHARS])
    return bool(before and after and before.group(1)[0].isupper() and after.group(1)[0].isupper())


def _starts_sentence(text: str, start: int) -> bool:
    before = text[max(0, start - NEARBY_CHARS) : start].rstrip(" \t\n\"'“”‘’([")
    return before[-1] in ".!?" if before else start <= NEARBY_CHARS


def _is_label(text: str, pieces: list[Piece], index: int) -> bool:
    piece = pieces[index]
    if len(piece.raw) != 1 or not piece.raw.isupper() or index == 0 or _starts_sentence(text, piece.start):
        return False
    if text[piece.end : piece.end + 1] == "." and text[piece.end + 1 : piece.end + NEARBY_CHARS].strip():
        return False
    previous = pieces[index - 1]
    return previous.kind == "word" and (piece.raw != "I" or previous.raw[0].isupper())


def _bounds(value: float, pieces: list[Piece], index: int) -> tuple[float, float]:
    previous = pieces[index - 1].lower if index else ""
    pair = (pieces[index - 2].lower, previous) if index > 1 else ("", previous)
    if pair in {("more", "than"), ("greater", "than"), ("higher", "than")} or previous in _LOWER_BOUND:
        return math.nextafter(value, math.inf), math.inf
    if pair == ("at", "least"):
        return value, math.inf
    if pair in {("fewer", "than"), ("less", "than"), ("lower", "than")} or previous in _UPPER_BOUND:
        return -math.inf, math.nextafter(value, -math.inf)
    if pair in {("at", "most"), ("up", "to")}:
        return -math.inf, value
    if previous in _APPROXIMATE:
        return value * (1 - APPROXIMATE_MARGIN), value * (1 + APPROXIMATE_MARGIN)
    return value, value


def _role(pieces: list[Piece], index: int) -> str | None:
    skipped = _LOWER_BOUND | _UPPER_BOUND | _APPROXIMATE | {"more", "less", "fewer", "than", "least", "most", "a", "an", "just"}
    for position in range(index - 1, max(-1, index - 5), -1):
        lower = pieces[position].lower
        if lower in _ROLES and not (lower == "at" and pieces[position + 1].lower in {"least", "most"}):
            return _ROLES[lower]
        if lower not in skipped:
            return None
    return None


def _following_nouns(pieces: list[Piece], index: int) -> frozenset[str]:
    nouns: list[str] = []
    for piece in pieces[index + 1 : index + 5]:
        if piece.kind != "word" or piece.clause != pieces[index].clause or piece.lower in FUNCTION_WORDS or piece.lower in _AXIS_OF:
            break
        nouns.append(stem(piece.raw))
        if len(nouns) == 3:
            break
    return frozenset(nouns)


def _rate(pieces: list[Piece], index: int) -> str | None:
    for position in range(index + 1, min(len(pieces) - 1, index + 5)):
        period = pieces[position + 1].lower
        if pieces[position].lower in _RATE_LEADS and period in _RATE_PERIODS:
            return period
    return None


def is_past_form(word: str) -> bool:
    return word.endswith("ed") or word in _IRREGULAR


def _is_year(pieces: list[Piece], index: int, value: float) -> bool:
    raw = pieces[index].raw
    if not (len(raw) == 4 and raw.isdigit() and 1900 <= value <= 2099):
        return False
    previous = pieces[index - 1].lower if index else ""
    return previous in _YEAR_LEADS or not _following_nouns(pieces, index)


def _read_number(reading: Reading, index: int) -> None:
    pieces, piece = reading.pieces, reading.pieces[index]
    if piece.kind == "pair":
        reading.quantities.append(
            Quantity(0, 0, f"pair:{re.sub('–', '-', piece.raw)}", frozenset(), None, index, piece.clause, piece.raw)
        )
        return
    match = piece.match
    value = float(match["value"].replace(",", ""))
    scale = (match["scale"] or "").casefold()
    unit = match["currency"] or "count"
    nouns: frozenset[str] = frozenset()
    if scale and (scale not in {"k", "m"} or match["currency"]):
        value *= _SCALES[scale]
    elif scale:
        nouns = frozenset({scale})
    if ratio := match["ratio"]:
        unit = "points" if "point" in ratio.casefold() else "percent"
    elif unit == "count":
        previous = pieces[index - 1].lower if index else ""
        after = pieces[index + 1].lower if index + 1 < len(pieces) else ""
        if not scale and value <= 31 and value == int(value) and (previous in MONTHS or after in MONTHS):
            month = previous if previous in MONTHS else after
            reading.dates.append(DatePart(f"day:{month}", str(int(value)), index, piece.clause))
            return
        if not scale and _is_year(pieces, index, value):
            reading.dates.append(DatePart("year", piece.raw, index, piece.clause))
            return
        nouns = nouns or _following_nouns(pieces, index)
        money = next((sign for word, sign in _MONEY_WORDS.items() if word in nouns), None)
        if money:
            unit, nouns = money, frozenset()
    low, high = _bounds(value, pieces, index)
    reading.quantities.append(Quantity(low, high, unit, nouns, _role(pieces, index), index, piece.clause, piece.raw, _rate(pieces, index)))


def _read_number_words(reading: Reading, index: int) -> int:
    pieces = reading.pieces
    total, current, position = 0.0, 0.0, index
    while position < len(pieces) and pieces[position].kind == "word":
        lower = pieces[position].lower
        if lower in _SMALL_NUMBERS:
            current += _SMALL_NUMBERS[lower]
        elif lower == "hundred" and current:
            current *= 100
        elif lower in {"thousand", "million", "billion"} and current:
            total, current = total + current * _SCALES[lower], 0.0
        else:
            break
        position += 1
    if position == index:
        return index
    value = total + current
    last = pieces[position - 1]
    after = pieces[position].lower if position < len(pieces) else ""
    percent = after in {"percent", "per"}
    nouns = frozenset() if percent else _following_nouns(pieces, position - 1)
    money = next((sign for word, sign in _MONEY_WORDS.items() if word in nouns), None)
    unit = "percent" if percent else money or "count"
    low, high = _bounds(value, pieces, index)
    shown = reading.text[pieces[index].start : last.end]
    reading.quantities.append(
        Quantity(
            low, high, unit, frozenset() if money else nouns, _role(pieces, index), index, last.clause, shown,
            _rate(pieces, position - 1),
        )
    )
    return position


def _is_named(text: str, piece: Piece) -> bool:
    if not any(ch.isupper() for ch in piece.raw):
        return False
    initial = _starts_sentence(text, piece.start)
    if len(piece.raw) >= 2 and piece.raw.isupper() and not (initial and piece.lower in FUNCTION_WORDS):
        return True
    return piece.lower not in FUNCTION_WORDS and not (initial and piece.lower in GENERIC_OPENERS)


def _read_word(reading: Reading, index: int) -> None:
    pieces, piece = reading.pieces, reading.pieces[index]
    lower, text = piece.lower, reading.text
    previous = pieces[index - 1].lower if index else ""
    following = pieces[index + 1] if index + 1 < len(pieces) else None
    after = following.lower if following else ""
    if _is_label(text, pieces, index):
        reading.terms.append(Term(f"label:{lower}", index, piece.clause, True, False))
        return
    acronym = len(piece.raw) >= 2 and piece.raw.isupper() and not text.isupper()
    if lower in MONTHS and piece.raw[0].isupper():
        reading.dates.append(DatePart("month", lower, index, piece.clause))
        return
    if lower in WEEKDAYS:
        reading.dates.append(DatePart("weekday", lower, index, piece.clause))
        return
    if lower == "may":
        reading.hedges.append(Hedge("possible", piece.clause))
        return
    if lower in _NEGATORS_BEFORE_TO and after == "to" and index + 2 < len(pieces) and pieces[index + 2].kind == "word":
        reading.negators.append(index)
        return
    if lower in _NEGATORS or lower.endswith("n't"):
        if lower == "no" and after in _NO_FINDING:
            reading.unsettled = True
        elif lower == "not" and previous in _REQUESTS_BEFORE_NOT:
            reading.unsettled = True
        elif after not in _NOT_A_NEGATION_AFTER and not (lower == "no" and following and following.kind == "number"):
            reading.negators.append(index)
        if lower == "won't":
            reading.hedges.append(Hedge("planned", piece.clause))
        return
    if lower in _FALSITY and (previous in _COPULAS or after == "that"):
        reading.denies_all = True
        return
    if lower in _REFUSALS:
        reading.refusals.append(index)
        return
    if lower in {"for", "against"} and previous in {"vote", "voted", "votes", "voting"}:
        reading.axes.append(AxisWord("support", 1 if lower == "for" else -1, index, piece.clause))
        return
    if lower in _INTENDED and after == "to":
        reading.hedges.append(Hedge("intended", piece.clause))
        return
    if lower in _POSSIBLE:
        reading.hedges.append(Hedge("possible", piece.clause))
        return
    if lower in _PLANNED:
        reading.hedges.append(Hedge("planned", piece.clause))
        return
    seasonal = lower == "fall" and previous in {"last", "this", "next", "each"}
    if lower in _AXIS_OF and not seasonal:
        axis, sign = _AXIS_OF[lower]
        reading.axes.append(AxisWord(axis, sign, index, piece.clause))
        return
    pronoun = lower in FUNCTION_WORDS and not (lower == "mine" and previous in _DETERMINERS)
    if not acronym and (pronoun or lower in _TIME_WORDS or lower in _REPORTING or len(lower) < 2):
        return
    if seasonal or lower in {"percent", "per", "cent", "percentage"}:
        return
    action = lower in _IRREGULAR or (len(lower) > 4 and lower.endswith(("ed", "ing")))
    named = _is_named(text, piece)
    reading.terms.append(Term(stem(piece.raw), index, piece.clause, named, action and not named))


def read(text: str) -> Reading:
    reading = Reading(text=text, pieces=_pieces(text))
    if text.rstrip().endswith("?"):
        reading.unsettled = True
    index = 0
    while index < len(reading.pieces):
        if reading.pieces[index].kind != "word":
            _read_number(reading, index)
            index += 1
            continue
        after_number = _read_number_words(reading, index)
        if after_number > index:
            index = after_number
            continue
        _read_word(reading, index)
        index += 1
    return reading
