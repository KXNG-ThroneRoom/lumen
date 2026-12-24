from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from functools import cached_property

from ..claims.grounding import FUNCTION_WORDS, GENERIC_OPENERS, strip_marks

MAX_NEGATION_WORDS = 6
APPROXIMATE_MARGIN = 0.1
NEARBY_CHARS = 60
MAX_ASIDE_WORDS = 30
MAX_CUE_GAP = 5

_SCAN = re.compile(
    r"(?P<pair>(?<![\w.,$£€])\d{1,3}[-–]\d{1,3}(?![\w%-]|\.\d))"
    r"|(?P<number>(?<![\w.])(?P<currency>[$£€])?\s?(?P<value>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<scale>thousand|million|billion|trillion|bn|k|m)\b)?"
    r"(?:[\s-]?(?P<ratio>%|percentage[\s-]points?|per\s?cent(?:age\s+points?)?))?"
    r"(?:[\s-]?(?P<measure>km/h|kph|mph|km|cm|mm|kg|lbs?|oz|ft|mi|°\s?[cf]|(?-i:[CF])))?(?!\w))"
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
_MONEY_WORDS = {"dollar": "$", "usd": "$", "pound": "£", "gbp": "£", "euro": "€", "eur": "€"}


@dataclass(frozen=True)
class Measure:
    name: str
    dimension: str
    factor: float
    offset: float = 0.0
    rate: str | None = None


_MEASURES = {
    form: Measure(words.split()[0], dimension, factor)
    for dimension, factor, words in (
        ("length", 0.001, "millimeter millimetre mm"),
        ("length", 0.01, "centimeter centimetre cm"),
        ("length", 1.0, "meter metre"),
        ("length", 1000.0, "kilometer kilometre km"),
        ("length", 0.0254, "inch inches"),
        ("length", 0.3048, "foot feet ft"),
        ("length", 0.9144, "yard"),
        ("length", 1609.344, "mile mi"),
        ("mass", 0.001, "gram gramme"),
        ("mass", 1.0, "kilogram kilogramme kilo kg"),
        ("mass", 0.45359237, "lb"),
        ("mass", 0.028349523125, "ounce oz"),
        ("mass", 1000.0, "tonne"),
        ("volume", 0.001, "milliliter millilitre ml"),
        ("volume", 1.0, "liter litre"),
        ("area", 4046.8564224, "acre"),
        ("area", 10000.0, "hectare"),
        ("duration", 1.0, "seconds"),
        ("duration", 60.0, "minute"),
        ("duration", 3600.0, "hour"),
        ("duration", 86400.0, "day"),
        ("duration", 604800.0, "week"),
        ("calendar", 1.0, "month"),
        ("calendar", 12.0, "year"),
        ("calendar", 120.0, "decade"),
        ("calendar", 1200.0, "century centuries"),
    )
    for word in words.split()
    for form in (word, f"{word}s")
}
_SPEEDS = {
    "mph": Measure("mile", "length", 1609.344, rate="hour"),
    "km/h": Measure("kilometer", "length", 1000.0, rate="hour"),
    "kph": Measure("kilometer", "length", 1000.0, rate="hour"),
}
_CELSIUS = Measure("celsius", "temperature", 1.0)
_FAHRENHEIT = Measure("fahrenheit", "temperature", 5 / 9, -160 / 9)
_TEMPERATURES = {"c": _CELSIUS, "celsius": _CELSIUS, "f": _FAHRENHEIT, "fahrenheit": _FAHRENHEIT}
_POWERS = {"square": ("area", 2, 1.0), "sq": ("area", 2, 1.0), "cubic": ("volume", 3, 1000.0)}
POUND_MASS = _MEASURES["lb"]
POUND_WORD = frozenset({"pound"})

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
_ADDING = frozenset("add adds added adding".split())
_NEGATORS = frozenset("not no never neither nor none nobody without cannot".split())
_NEGATORS_BEFORE_TO = frozenset("fail failed fails refuse refused refuses decline declined declines".split())
_NOT_A_NEGATION_AFTER = frozenset("only just until merely".split())
_NO_FINDING = frozenset("evidence proof indication sign signs record".split())
_FALSITY = frozenset("false untrue incorrect baseless unfounded wrong".split())
_FALSE_ADJECTIVES = _FALSITY | frozenset(
    "fabricated fake bogus inaccurate disproven disproved discredited debunked fictitious fictional groundless erroneous "
    "unsupported".split()
)
_FALSE_NOUNS = frozenset("myth hoax fabrication falsehood lie fiction".split())
_FALSE_ADVERBS = frozenset(
    "falsely wrongly misleadingly erroneously incorrectly inaccurately mistakenly baselessly untruthfully dishonestly".split()
)
_LYING = frozenset("lied lying".split())
_DOUBTFUL = frozenset("misleading exaggerated unproven unverified unsubstantiated doubtful questionable".split())
_TRUTH = frozenset("true accurate correct factual".split())
_DEBUNKING = frozenset(
    "debunk debunks debunked debunking disprove disproves disproved disproving discredit discredits discredited".split()
)
ASSERTIONS = frozenset(
    "claim claims claimed claiming assert asserts asserted asserting allege alleges alleged alleging say says said saying "
    "state states stated stating tell tells told telling report reports reported reporting suggest suggests suggested "
    "suggesting insist insists insisted imply implies implied announce announces announced declare declares declared "
    "argue argues argued maintain maintains maintained post posts posted tweet tweeted write writes wrote believe believes "
    "believed describe described".split()
)
_CLAIM_NOUNS = frozenset(
    "claim claims rumor rumors rumour rumours report reports story stories allegation allegations assertion assertions "
    "statement statements post posts narrative notion idea suggestion suggestions theory theories belief news".split()
)
ACCUSATIONS = frozenset("accuse accuses accused accusing blame blames blamed blaming".split())
_CONTRASTS = frozenset("but while whereas although though".split())
_RELATIVES = frozenset("who which that".split())
_AUXILIARIES = frozenset("has have had did does do was were is are will would can could".split())
_FILLERS = frozenset("just also now still long since already so another pure total complete outright even yet ever once".split())
_UNRESOLVED = frozenset("confirm verify determine establish know say prove substantiate corroborate".split())
_SAID = frozenset("said says told according adding saying".split())
_RESUMING = frozenset("be been being have yet even ever once actually".split())
_OCCASIONS = frozenset("point time stage moment way".split())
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
    "north south east west nearly almost hardly barely scarcely falsely wrongly".split()
)
_NARROWING = frozenset(
    "some most few only former second third fourth once half partly mostly deputy acting vice interim assistant ex except "
    "nearly almost hardly barely scarcely falsely".split()
)
_PREPOSITIONS = frozenset("in of at on from near for with to by within across under over into about around".split())
_DETERMINERS = frozenset("a an the its his her their our this that these those".split())
_RATE_LEADS = frozenset("a an per each every".split())
_RATE_PERIODS = frozenset("hour day night week month quarter year".split())
_SHORT_PERIODS = frozenset("second minute".split())
_ROLES = {"from": "from", "to": "to", "at": "to", "by": "by"}
_YEAR_LEADS = frozenset(
    "in since until before after during by from to of between and early late mid fiscal the year through".split()
) | MONTHS
_DATE_BOUNDS = {"since": "since", "until": "until", "through": "until", "before": "before", "by": "before", "after": "after"}
_DATE_COMPARISONS = {"earlier": ("before", "since"), "later": ("after", "before")}
_DATE_LEAD_FILLERS = MONTHS | frozenset("the early mid late".split())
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
    head: str | None = None
    measure: Measure | None = None
    last: int = -1
    elided: bool = False

    @property
    def base(self) -> tuple[float, float]:
        if self.measure is None:
            return self.low, self.high
        return self.low * self.measure.factor + self.measure.offset, self.high * self.measure.factor + self.measure.offset

    @property
    def figure(self) -> tuple[str, str]:
        low, high = self.base
        return self.unit, f"{low:.10g}:{high:.10g}"


@dataclass(frozen=True)
class DatePart:
    unit: str
    value: str
    index: int
    clause: int
    bound: str | None = None
    labels: bool = False


@dataclass(frozen=True)
class Hedge:
    kind: str
    clause: int


@dataclass(frozen=True)
class Denial:
    cue: int
    certain: frozenset[int]
    possible: frozenset[int]
    needs_finite_verb: bool = False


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
    asides: list[range] = field(default_factory=list)
    denials: list[Denial] = field(default_factory=list)
    consumed: set[int] = field(default_factory=set)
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
        end = min((item.cue for item in self.denials if item.cue > index), default=len(self.pieces))
        by = next(
            (at for at in range(index + 1, end) if self.pieces[at].lower == "by" and self.pieces[at].clause == clause),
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
            if piece.lower in _QUALIFIERS and at not in bounded and at not in self.consumed and (clauses is None or piece.clause in clauses)
        }

    def narrowing(self, clauses: set[int]) -> set[str]:
        return self.qualifiers(clauses) & _NARROWING

    def leads(self, key: str) -> set[str]:
        return {self.pieces[term.index - 1].lower for term in self.terms if term.key == key and term.index > 0}

    def forms(self, key: str) -> set[str]:
        return {self.pieces[term.index].lower for term in self.terms if term.key == key}

    @cached_property
    def action_keys(self) -> frozenset[str]:
        return frozenset(term.key for term in self.terms if term.action)

    def governing_actions(self, item: Quantity, known: frozenset[str]) -> frozenset[str]:
        acts = {term.index: term.key for term in self.terms if term.clause == item.clause and term.key in known and not term.named}
        acts |= {
            at: stem(piece.raw)
            for at, piece in enumerate(self.pieces)
            if piece.clause == item.clause and piece.lower in _REFUSALS | _ADDING
        }
        acts |= {axis.index: f"{axis.axis}:{axis.sign}" for axis in self.axes if axis.clause == item.clause}
        start = max(item.index, item.last)
        following = min((other.index for other in self.quantities if other.index > start), default=len(self.pieces))
        before = max((at for at in acts if at < item.index), default=None)
        after = min((at for at in acts if start < at < following), default=None)
        if after is None and before is None:
            return self._shared_action(item, known)
        if before is None or after is None:
            return frozenset({acts[after if before is None else before]})
        between = self.pieces[start + 1 : after]
        if any(piece.lower in _COPULAS | _AUXILIARIES for piece in between):
            return frozenset({acts[after]})
        if any(stem(piece.raw) not in item.nouns and not _is_filler(piece.lower) for piece in between):
            return frozenset({acts[before]})
        return frozenset({acts[before], acts[after]})

    def _shared_action(self, item: Quantity, known: frozenset[str]) -> frozenset[str]:
        own = [piece for piece in self.pieces if piece.clause == item.clause]
        earlier = [other for other in self.quantities if other.index < item.index]
        listed = own[0].lower == "and" and not any(piece.lower in _COPULAS | _AUXILIARIES for piece in own)
        return self.governing_actions(earlier[-1], known) if listed and earlier else frozenset()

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
        skipped = {position for aside in self.asides if at not in aside for position in aside}
        for position in range(at + 1, len(self.pieces)):
            if position in skipped:
                continue
            if self.pieces[position].clause != origin.clause or len(reach) >= MAX_NEGATION_WORDS:
                break
            reach.add(position)
        return reach

    def denied(self, other: Reading) -> bool | None:
        if not self.denials:
            return False
        axes = {item.axis for item in other.axes}
        anchors = {item.index for item in self.axes if item.axis in axes}
        anchors |= {term.index for term in self.terms if term.action and term.key in other.keys}
        cues = {item.cue for item in self.denials}
        anchors = anchors or {term.index for term in self.terms if term.key in other.keys and term.index not in cues}
        states: set[bool | None] = set()
        for at in anchors:
            holding = [item for item in self.denials if at in item.certain or at in item.possible]
            if len(holding) > 1:
                return None
            certain = bool(holding) and at in holding[0].certain
            if certain and holding[0].needs_finite_verb and not self._is_finite(at):
                certain = False
            states.add(False if not holding else True if certain else None)
        return states.pop() if len(states) == 1 else None

    def _is_finite(self, at: int) -> bool:
        before = self.pieces[at - 1].lower if at else ""
        after = self.pieces[at + 1].lower if at + 1 < len(self.pieces) else ""
        return before in _COPULAS or bool(after) and after not in _PREPOSITIONS and after not in _COPULAS

    def reports_speech(self) -> bool:
        return any(piece.lower in ASSERTIONS for piece in self.pieces)


@dataclass(frozen=True)
class _Boundary:
    mark: str
    at: int
    start: int


def _pieces(text: str) -> tuple[list[Piece], list[_Boundary]]:
    found: list[Piece] = []
    boundaries: list[_Boundary] = []
    clause = 0
    for match in _SCAN.finditer(text):
        kind = str(match.lastgroup if match.lastgroup in ("pair", "word", "boundary") else "number")
        if kind == "boundary":
            clause += 1
            mark = match.group().strip()
            boundaries.append(_Boundary("-" if mark in "-–—" else mark, len(found), match.start()))
            continue
        raw = match.group().strip()
        lower = strip_marks(raw).casefold().replace("’", "'").replace("ʼ", "'")
        if kind == "word" and lower in _CLAUSE_WORDS and not (lower == "and" and _joins_nouns(text, match)):
            clause += 1
        found.append(Piece(kind, raw, lower, match.start(), match.end(), clause, match))
    return found, boundaries


def _is_negator(word: str) -> bool:
    return word in {"not", "never", "cannot"} or word.endswith("n't")


def _is_filler(word: str) -> bool:
    return word in _FILLERS or word.endswith("ly")


def _left_open(pieces: list[Piece], last: int) -> str | None:
    if last < 0:
        return None
    if last and pieces[last - 1].lower == "no" and pieces[last].lower in _OCCASIONS:
        return "inverted"
    if pieces[last].lower in _NEGATORS_BEFORE_TO:
        return "to"
    at = last
    while at > max(0, last - 2) and (_is_filler(pieces[at].lower) or pieces[at].lower in _RESUMING):
        at -= 1
    if not _is_negator(pieces[at].lower) or pieces[at].clause != pieces[last].clause:
        return None
    return "verb" if at else "inverted"


def _can_resume(piece: Piece, opening: str) -> bool:
    if opening == "to":
        return piece.lower == "to"
    if opening == "inverted":
        return piece.lower in _AUXILIARIES
    if piece.kind != "word" or not piece.raw[0].islower() or piece.lower in _SAID:
        return False
    if piece.lower in FUNCTION_WORDS:
        return piece.lower in _RESUMING
    return not piece.lower.endswith("s") or piece.lower.endswith("ss")


def _resume_point(text: str, pieces: list[Piece], opener: _Boundary, later: list[_Boundary], opening: str) -> tuple[int | None, bool]:
    closing = ")" if opener.mark == "(" else opener.mark
    starts: list[int] = []
    for boundary in later:
        if boundary.mark in ";:" or boundary.at - opener.at > MAX_ASIDE_WORDS or boundary.at >= len(pieces):
            break
        if re.search(r"[.!?]\s", text[opener.start : boundary.start]):
            break
        if boundary.mark == closing and boundary.at > opener.at:
            starts.append(boundary.at)
    if closing == ")":
        return (starts[0] if starts else None), False
    usable = [at for at in starts if _can_resume(pieces[at], opening)]
    if len(usable) < 2 or pieces[usable[0]].lower in _AXIS_OF or pieces[usable[0]].lower in _REFUSALS:
        return (usable[0] if usable else None), False
    following = next((at for at in starts if at > usable[0]), None)
    listed = following is not None and pieces[following].lower in {"and", "or"}
    return usable[0], listed


def _rejoin_asides(reading: Reading, boundaries: list[_Boundary]) -> None:
    pieces = reading.pieces
    for number, opener in enumerate(boundaries):
        if opener.mark not in {",", "(", "-"} or any(opener.at in aside for aside in reading.asides):
            continue
        opening = _left_open(pieces, opener.at - 1)
        if opening is None:
            continue
        resumed, unclear = _resume_point(reading.text, pieces, opener, boundaries[number + 1 :], opening)
        if resumed is None:
            continue
        reading.unsettled = reading.unsettled or unclear
        origin, moved = pieces[opener.at - 1].clause, pieces[resumed].clause
        for at in range(resumed, len(pieces)):
            if pieces[at].clause != moved:
                break
            pieces[at] = replace(pieces[at], clause=origin)
        reading.asides.append(range(opener.at, resumed))


def _walk_back(pieces: list[Piece], at: int, skipped: frozenset[str] = frozenset()) -> int:
    position = at - 1
    while position >= 0 and (_is_filler(pieces[position].lower) or pieces[position].lower in skipped):
        position -= 1
    return position


def _embedded_after(pieces: list[Piece], cue: int) -> int | None:
    for at in range(cue + 1, min(len(pieces) - 1, cue + 1 + MAX_CUE_GAP)):
        lower, following = pieces[at].lower, pieces[at + 1].lower
        if lower == "that":
            return None if following in _COPULAS or following in _AUXILIARIES else at + 1
        if lower == "to" and following in ASSERTIONS:
            start = at + 2
            return start + 1 if start < len(pieces) and pieces[start].lower == "that" else start
        linking = lower in _DETERMINERS or lower in _CLAIM_NOUNS or lower in ASSERTIONS or lower in {"to", "in", "behind"}
        if not linking and not _is_filler(lower):
            return None
    return None


def _denial_after(reading: Reading, cue: int, start: int, certain: bool) -> Denial:
    pieces = reading.pieces
    end = next(
        (
            at
            for at in range(start + 1, len(pieces))
            if pieces[at].lower in _CONTRASTS or ";" in reading.text[pieces[at - 1].end : pieces[at].start]
        ),
        len(pieces),
    )
    if any(piece.lower in {"who", "which"} and piece.clause == pieces[cue].clause for piece in pieces[:cue]):
        end = next((at for at in range(start, end) if pieces[at].clause != pieces[start].clause), end)
    turn = next((at for at in range(start + 1, end) if pieces[at].lower in _CLAUSE_WORDS), end)
    inside = frozenset(range(start, turn)) if certain else frozenset()
    return Denial(cue, inside, frozenset(range(start, end)) - inside)


def _denial_before(reading: Reading, cue: int, end: int) -> Denial:
    pieces = reading.pieces
    last = end - 1
    while last >= 0 and (pieces[last].lower in _AUXILIARIES or _is_filler(pieces[last].lower)):
        last -= 1
    if last >= 0 and pieces[last].lower in _RELATIVES:
        return Denial(cue, frozenset(), frozenset(range(last)))
    openers = [
        at for at in range(last) if pieces[at].lower == "that" and (at == 0 or pieces[at - 1].lower in _CLAIM_NOUNS | ASSERTIONS)
    ]
    if openers:
        return Denial(cue, frozenset(range(openers[0] + 1, end)), frozenset())
    own = frozenset(at for at in range(end) if pieces[at].clause == pieces[cue].clause)
    named = any(pieces[at].lower in _CLAIM_NOUNS for at in sorted(own)[:3])
    return Denial(cue, own, frozenset(), needs_finite_verb=not named)


def _deny(reading: Reading, cue: int, copula: int | None) -> Denial | None:
    pieces = reading.pieces
    lower = pieces[cue].lower
    embedded = _embedded_after(pieces, cue)
    if embedded is not None and embedded < len(pieces):
        return _denial_after(reading, cue, embedded, True)
    following = cue + 1 < len(pieces)
    if following and cue == 0 and ":" in reading.text[pieces[0].end : pieces[1].start]:
        return _denial_after(reading, cue, 1, True)
    if lower in _LYING:
        return None
    if copula is not None:
        return _denial_before(reading, cue, copula)
    if cue + 2 < len(pieces) and lower in _FALSE_NOUNS and pieces[cue + 1].lower in ASSERTIONS:
        return _denial_after(reading, cue, cue + 2, True)
    if following and lower in _DEBUNKING and pieces[cue + 1].clause == pieces[cue].clause:
        return _denial_after(reading, cue, cue + 1, True)
    if following and pieces[cue + 1].lower in _CLAIM_NOUNS:
        return _denial_after(reading, cue, cue + 1, False)
    at = _walk_back(pieces, cue, frozenset({"a", "an"}))
    if cue and at >= 0 and pieces[at].clause != pieces[cue].clause and lower in _FALSE_NOUNS | _DEBUNKING | _FALSE_ADJECTIVES:
        return Denial(cue, frozenset(), frozenset(range(at + 1)))
    return None


def _copula_before(pieces: list[Piece], cue: int, negator: int | None) -> int | None:
    if negator is not None and pieces[negator].lower.endswith("n't"):
        return negator
    at = _walk_back(pieces, cue, frozenset({"a", "an", "the", "any", "no", "not", "never"}))
    if at < 0 or pieces[at].clause != pieces[cue].clause:
        return None
    return at if pieces[at].lower in _COPULAS or pieces[at].lower.endswith(("'s", "'re")) else None


def _negator_before(pieces: list[Piece], cue: int) -> int | None:
    at = _walk_back(pieces, cue, _COPULAS | {"a", "an", "the", "any", "have", "has"})
    if at < 0 or pieces[at].clause != pieces[cue].clause:
        return None
    return at if _is_negator(pieces[at].lower) or pieces[at].lower == "no" else None


def _false_assertion(reading: Reading, index: int) -> Denial | None:
    pieces = reading.pieces
    verbs = [at for at in (*range(index + 1, min(len(pieces), index + 4)), index - 1) if at >= 0 and pieces[at].lower in ASSERTIONS]
    if not verbs:
        return None
    verb = max(index, verbs[0])
    reading.consumed |= {index, verbs[0]}
    embedded = _embedded_after(pieces, verb)
    if embedded is None and (verb + 1 == len(pieces) or pieces[verb + 1].clause != pieces[verb].clause):
        clause = pieces[index].clause
        return Denial(index, frozenset(at for at in range(index) if pieces[at].clause != clause), frozenset())
    return _denial_after(reading, index, embedded if embedded is not None else verb + 1, True)


def _drop_repeated_refusal(reading: Reading, cue: int) -> None:
    at = _walk_back(reading.pieces, cue, _DETERMINERS | {"as", "being"})
    if at >= 0 and reading.pieces[at].lower in _REFUSALS:
        reading.consumed.add(at)


def _read_denials(reading: Reading) -> None:
    pieces = reading.pieces
    for index, piece in enumerate(pieces):
        lower = piece.lower
        denial = None
        negator = _negator_before(pieces, index)
        if lower in _FALSE_ADVERBS:
            denial = _false_assertion(reading, index)
        elif lower in _TRUTH or (lower == "truth" and negator is not None and pieces[negator].lower == "no"):
            if negator is None:
                continue
            before = _walk_back(pieces, negator)
            linked = before >= 0 and pieces[before].lower in _COPULAS
            contracted = pieces[negator].lower.endswith("n't")
            denial = _deny(reading, index, before if linked else negator if contracted else None)
            if denial is not None:
                reading.consumed.add(negator)
                negator = None
        elif lower in _FALSE_ADJECTIVES | _FALSE_NOUNS | _DEBUNKING | _DOUBTFUL | _LYING:
            denial = _deny(reading, index, _copula_before(pieces, index, negator))
        if denial is None:
            continue
        if negator is not None:
            reading.unsettled = True
        if lower in _DOUBTFUL:
            denial = replace(denial, certain=frozenset(), possible=denial.certain | denial.possible)
        if lower in _FALSITY | _DOUBTFUL | _TRUTH:
            reading.consumed.add(index)
        _drop_repeated_refusal(reading, index)
        reading.denials.append(denial)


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


def _following_nouns(pieces: list[Piece], index: int) -> list[str]:
    nouns: list[str] = []
    for piece in pieces[index + 1 : index + 5]:
        if piece.kind != "word" or piece.clause != pieces[index].clause or piece.lower in FUNCTION_WORDS or piece.lower in _AXIS_OF:
            break
        nouns.append(stem(piece.raw))
        if len(nouns) == 3:
            break
    return nouns


def _measure(pieces: list[Piece], index: int) -> tuple[Measure | None, int]:
    shown = pieces[index].match["measure"] if pieces[index].kind == "number" else None
    if shown:
        lower = shown.casefold().replace("°", "").strip()
        return _SPEEDS.get(lower) or _TEMPERATURES.get(lower) or _MEASURES[lower], index
    following = [piece.lower for piece in pieces[index + 1 : index + 3] if piece.clause == pieces[index].clause]
    if not following:
        return None, index
    if following[0] in {"degree", "degrees"} and following[-1] in _TEMPERATURES:
        return _TEMPERATURES[following[-1]], index + 2
    if following[0] in _POWERS and len(following) == 2:
        dimension, power, scale = _POWERS[following[0]]
        side = _MEASURES.get(following[1])
        if side is not None and side.dimension == "length":
            return Measure(f"{following[0]} {side.name}", dimension, side.factor**power * scale), index + 2
        return None, index
    found = _SPEEDS.get(following[0]) or _MEASURES.get(following[0])
    if found is None and following[0] in {"celsius", "fahrenheit"}:
        found = _TEMPERATURES[following[0]]
    return found, index + 1 if found else index


def _below_zero(text: str, piece: Piece, pieces: list[Piece], index: int) -> bool:
    at = piece.match.start("value") if piece.kind == "number" else piece.start
    signed = at > 0 and text[at - 1] in "-−" and (at == 1 or not text[at - 2].isalnum())
    return signed or (index > 0 and pieces[index - 1].lower == "minus")


def _measured(
    reading: Reading, index: int, last: int, low: float, high: float, shown: str, measure: Measure, end: int
) -> Quantity:
    pieces = reading.pieces
    if measure.dimension == "temperature" and _below_zero(reading.text, pieces[index], pieces, index):
        low, high = -high, -low
    reading.consumed.update(range(last + 1, end + 1))
    nouns = _following_nouns(pieces, last)
    rate = measure.rate or _rate(pieces, last)
    clause = pieces[last].clause
    role = _role(pieces, index)
    return Quantity(
        low, high, measure.dimension, frozenset(nouns), role, index, clause, shown, rate, nouns[0] if nouns else None, measure, end
    )


def _rate(pieces: list[Piece], index: int) -> str | None:
    for position in range(index + 1, min(len(pieces) - 1, index + 5)):
        period = pieces[position + 1].lower
        if pieces[position].lower in _RATE_LEADS and period in _RATE_PERIODS:
            return period
        if pieces[position].lower == "per" and period in _SHORT_PERIODS:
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


def _date_bound(pieces: list[Piece], index: int) -> str | None:
    at = index - 1
    while at >= 0 and (pieces[at].lower in _DATE_LEAD_FILLERS or (pieces[at].kind == "number" and len(pieces[at].raw) <= 2)):
        at -= 1
    if at < 0:
        return None
    word, earlier = pieces[at].lower, [piece.lower for piece in pieces[max(0, at - 2) : at]]
    if word == "to" and earlier[-1:] == ["prior"]:
        return "before"
    if word == "than":
        plain, reversed_bound = _DATE_COMPARISONS.get(earlier[-1] if earlier else "", ("than", "than"))
        return reversed_bound if earlier[0:1] and earlier[0] in {"no", "not"} else plain
    return _DATE_BOUNDS.get(word)


def _names_a_thing(pieces: list[Piece], index: int) -> bool:
    previous = pieces[index - 1].lower if index else ""
    return (previous in _DETERMINERS or previous.endswith("'s")) and bool(_following_nouns(pieces, index))


def _read_number(reading: Reading, index: int) -> None:
    pieces, piece = reading.pieces, reading.pieces[index]
    measure, end = _measure(pieces, index)
    if piece.kind == "pair":
        if measure is not None:
            low, high = sorted(float(part) for part in re.split("[-–]", piece.raw))
            reading.quantities.append(_measured(reading, index, index, low, high, _shown(reading, index, end), measure, end))
            return
        reading.quantities.append(
            Quantity(0, 0, f"pair:{re.sub('–', '-', piece.raw)}", frozenset(), None, index, piece.clause, piece.raw)
        )
        return
    match = piece.match
    value = float(match["value"].replace(",", ""))
    scale = (match["scale"] or "").casefold()
    unit = match["currency"] or "count"
    nouns: list[str] = []
    if scale and (scale not in {"k", "m"} or match["currency"]):
        value *= _SCALES[scale]
    elif scale:
        nouns = [scale]
    if ratio := match["ratio"]:
        unit = "points" if "point" in ratio.casefold() else "percent"
    elif unit == "count" and measure is not None and not nouns:
        low, high = _bounds(value, pieces, index)
        reading.quantities.append(_measured(reading, index, index, low, high, _shown(reading, index, end), measure, end))
        return
    elif unit == "count":
        previous = pieces[index - 1].lower if index else ""
        after = pieces[index + 1].lower if index + 1 < len(pieces) else ""
        if not scale and value <= 31 and value == int(value) and (previous in MONTHS or after in MONTHS):
            month = previous if previous in MONTHS else after
            reading.dates.append(DatePart(f"day:{month}", str(int(value)), index, piece.clause, _date_bound(pieces, index)))
            return
        if not scale and _is_year(pieces, index, value):
            labels = _names_a_thing(pieces, index)
            reading.dates.append(DatePart("year", piece.raw, index, piece.clause, _date_bound(pieces, index), labels))
            return
        nouns = nouns or _following_nouns(pieces, index)
        money = next((sign for word, sign in _MONEY_WORDS.items() if word in nouns), None)
        if money:
            unit, nouns = money, _money_nouns(nouns)
    low, high = _bounds(value, pieces, index)
    reading.quantities.append(
        Quantity(
            low, high, unit, frozenset(nouns), _role(pieces, index), index, piece.clause, piece.raw, _rate(pieces, index),
            nouns[0] if nouns else None,
        )
    )


def _shown(reading: Reading, first: int, last: int) -> str:
    return reading.text[reading.pieces[first].start : reading.pieces[last].end].strip()


def _money_nouns(nouns: list[str]) -> list[str]:
    return [noun for noun in nouns if noun in POUND_WORD]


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
    measure, end = _measure(pieces, position - 1)
    if measure is not None:
        low, high = _bounds(value, pieces, index)
        reading.quantities.append(
            _measured(reading, index, position - 1, low, high, _shown(reading, index, end), measure, end)
        )
        return position
    nouns = [] if percent else _following_nouns(pieces, position - 1)
    money = next((sign for word, sign in _MONEY_WORDS.items() if word in nouns), None)
    unit = "percent" if percent else money or "count"
    low, high = _bounds(value, pieces, index)
    shown = reading.text[pieces[index].start : last.end]
    reading.quantities.append(
        Quantity(
            low, high, unit, frozenset(_money_nouns(nouns) if money else nouns), _role(pieces, index), index, last.clause, shown,
            _rate(pieces, position - 1), nouns[0] if nouns else None,
        )
    )
    return position


def _join_compound_measures(reading: Reading) -> None:
    joined: list[Quantity] = []
    for item in reading.quantities:
        previous = joined[-1] if joined else None
        if (
            previous is not None
            and previous.measure is not None
            and item.measure is not None
            and previous.unit == item.unit
            and previous.unit != "temperature"
            and item.measure.factor < previous.measure.factor
            and (previous.low, item.low) == (previous.high, item.high)
            and reading.text[reading.pieces[previous.last].end : reading.pieces[item.index].start].strip().casefold() in {"", "and"}
        ):
            total = previous.low + item.low * item.measure.factor / previous.measure.factor
            shown = _shown(reading, previous.index, item.last)
            joined[-1] = replace(previous, low=total, high=total, shown=shown, last=item.last)
        else:
            joined.append(item)
    reading.quantities[:] = joined


def _restore_elided_nouns(reading: Reading) -> None:
    acts = {term.index: term.key for term in reading.terms if term.action} | {axis.index: "" for axis in reading.axes}
    skipped = _LOWER_BOUND | _UPPER_BOUND | _APPROXIMATE | {"at", "least", "most", "more", "less", "fewer", "than", "up", "to", "another"}

    def follows_action(item: Quantity) -> bool:
        at = item.index - 1
        while at >= 0 and reading.pieces[at].lower in skipped:
            at -= 1
        return at in acts

    def lacks_noun(item: Quantity) -> bool:
        if item.unit != "count" or item.measure is not None:
            return False
        if item.head is not None:
            return item.head in acts.values()
        following = next((piece.lower for piece in reading.pieces[item.index + 1 : item.index + 2]), "")
        return follows_action(item) or following in {"was", "were", "are", "is"}

    bare = [lacks_noun(item) for item in reading.quantities]
    named = [item for item, lacking in zip(reading.quantities, bare, strict=True) if item.unit == "count" and item.head and not lacking]
    for position, item in enumerate(reading.quantities):
        if not bare[position] or not named:
            continue
        source = next((other for other in reversed(named) if other.index < item.index), named[0])
        reading.quantities[position] = replace(item, nouns=source.nouns, head=source.head, elided=True)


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
    if index in reading.consumed:
        return
    aside = next((item for item in reading.asides if item.start == index + 1), None)
    if aside is not None and aside.stop < len(pieces):
        after = pieces[aside.stop].lower
    if _is_label(text, pieces, index):
        reading.terms.append(Term(f"label:{lower}", index, piece.clause, True, False))
        return
    acronym = len(piece.raw) >= 2 and piece.raw.isupper() and not text.isupper()
    if lower in MONTHS and piece.raw[0].isupper():
        reading.dates.append(DatePart("month", lower, index, piece.clause, _date_bound(pieces, index)))
        return
    if lower in WEEKDAYS:
        reading.dates.append(DatePart("weekday", lower, index, piece.clause))
        return
    if lower == "may":
        reading.hedges.append(Hedge("possible", piece.clause))
        return
    goal = aside.stop + 1 if aside is not None else index + 2
    if lower in _NEGATORS_BEFORE_TO and after == "to" and goal < len(pieces) and pieces[goal].kind == "word":
        reading.negators.append(index)
        return
    if lower in _NEGATORS or lower.endswith("n't"):
        if lower == "no" and after in _NO_FINDING:
            reading.unsettled = True
        elif lower == "not" and previous in _REQUESTS_BEFORE_NOT:
            reading.unsettled = True
        elif after in _UNRESOLVED:
            reading.unsettled = True
        elif after not in _NOT_A_NEGATION_AFTER and not (lower == "no" and following and following.kind == "number"):
            reading.negators.append(index)
        if lower == "won't":
            reading.hedges.append(Hedge("planned", piece.clause))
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
    pieces, boundaries = _pieces(text)
    reading = Reading(text=text, pieces=pieces)
    _rejoin_asides(reading, boundaries)
    _read_denials(reading)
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
    _join_compound_measures(reading)
    _restore_elided_nouns(reading)
    return reading
