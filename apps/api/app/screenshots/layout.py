from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from itertools import pairwise
from statistics import fmean, median

from .cues import _ENGAGEMENT, _LINK, _PLATFORMS, _has_body_sentence, _is_chrome
from .types import MAX_DETAIL_CHARS, DroppedReason, DroppedText, clean_line

COLUMN_GAP = 1.5
MIN_COLUMN_WORDS = 4
MIN_COLUMN_OVERLAP = 0.2
TOP_STATUS_SHARE = 0.07
ADDRESS_BAR_SHARE = 0.15
MASTHEAD_SHARE = 0.25
TALL_SCREEN_RATIO = 1.5
MIN_LINE_CONFIDENCE = 50.0
UNCERTAIN_CONFIDENCE = 60.0
MAX_UNCERTAIN_WORDS = 20
MAX_DROPPED = 60
GAP_VERSUS_USUAL = 2.0
GAP_VERSUS_HEIGHT = 0.7
MIN_GAP_ROW_WORDS = 4
MAX_GAPS = 10
MIN_READ_WORDS = 2
MIN_HEADLINE_WORDS = 3
MAX_HEADLINE_WORDS = 30
HEADLINE_SIZE = 1.2
HEADLINE_LINE_SIZE = 0.75
SIZE_BREAK = 1.5
JOIN_GAP = 1.0

_ICON_MARKS = frozenset("=<>|©®{}\\^~_")
_SPLIT_RANGE = re.compile(r"(?<=\d[-–])\s(?=\d)")
_NUMBER = re.compile(r"\d[\d.,]*")
_CLOCK = re.compile(r"\d{1,2}[:.]\d{2}")
_BATTERY_OR_NETWORK = re.compile(r"\d{1,3}%|[2345]G[E+]?|LTE\+?|VoLTE|Wi-?Fi", re.IGNORECASE)
_STATUS_WORD = re.compile(
    r"[ap]\.?m\.?|\d{1,3}|\W+|[^\W\d_]{1,2}\W?|SOS|Verizon|T-Mobile|AT&T|Vodafone|EE|O2|Orange|Telekom", re.IGNORECASE
)
_READING_TIME = re.compile(r"(?:\d{1,3}\s*[- ]?\s*min(?:ute)?s?(?:\s+(?:read|listen))?|listen(?:\s+\(?\d{1,3}(?::\d{2})?\s*min(?:ute)?s?\)?)?)", re.I)
_ACTIONS = frozenset(
    """sign in|sign up|log in|log out|register|subscribe|subscribe now|share|share this article|save|save article|menu|search|
    follow|following|advertisement|advertising|skip to content|skip to main content|open in app|open app|get the app|download app|
    install|copy link|print|gift article|gift this article|add to favorites|bookmark|aa|cancel|done|back|close|post your reply|
    join the conversation|show comments|view comments|accept all|accept all cookies|reject all|manage preferences|translate post""".replace(
        "\n", ""
    ).split("|")
)
_SECTIONS = frozenset(
    """home|news|latest|world|us|u.s.|uk|europe|africa|asia|business|markets|money|economy|finance|politics|opinion|sport|sports|
    culture|lifestyle|life|tech|technology|science|health|climate|environment|travel|video|videos|live|weather|arts|entertainment|
    breaking|more|for you|explore|notifications|messages|profile|games|audio|podcasts|legal|sustainability|investigations|
    facebook|twitter|x|whatsapp|email|linkedin|reddit|telegram|threads|bluesky""".replace("\n", "").split("|")
)
_PHRASES = {" ".join(item.split()): True for item in _ACTIONS} | {" ".join(item.split()): False for item in _SECTIONS}
_LONGEST_PHRASE = max(len(item.split()) for item in _PHRASES)
_OUTLETS = {
    "ABC News": "abcnews", "Al Jazeera": "aljazeera", "AP News": "apnews", "Associated Press": "ap", "Axios": "axios",
    "BBC": "bbc", "BBC News": "bbcnews", "Bloomberg": "bloomberg", "CBC News": "cbc", "CBS News": "cbsnews", "CNBC": "cnbc",
    "CNN": "cnn", "Daily Mail": "dailymail", "Deutsche Welle": "dw", "Euronews": "euronews", "Financial Times": "ft",
    "Forbes": "forbes", "Fox News": "foxnews", "France 24": "france24", "Le Monde": "lemonde", "Los Angeles Times": "latimes",
    "MSNBC": "msnbc", "NBC News": "nbcnews", "Newsweek": "newsweek", "NPR": "npr", "Politico": "politico", "Reuters": "reuters",
    "Sky News": "skynews", "The Atlantic": "theatlantic", "The Economist": "economist", "The Guardian": "theguardian",
    "The Hill": "thehill", "The Independent": "independent", "The New York Times": "nytimes", "The Telegraph": "telegraph",
    "The Times": "thetimes", "The Wall Street Journal": "wsj", "The Washington Post": "washingtonpost", "Time": "time",
    "USA Today": "usatoday",
}
_OUTLET_NAMES = {name.casefold(): name for name in _OUTLETS}
_OUTLET_DOMAINS = {label: name for name, label in _OUTLETS.items()}
_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})
_NOT_OUTLETS = frozenset({"google", "bing", "yahoo", "duckduckgo", "twitter", "x", "facebook", "archive", "wikipedia"})


@dataclass(frozen=True)
class Word:
    text: str
    group: tuple[int, int, int]
    line: int
    left: int
    top: int
    width: int
    height: int
    confidence: float

    @property
    def right(self) -> int:
        return self.left + self.width


@dataclass(frozen=True)
class Row:
    words: tuple[Word, ...]

    @property
    def text(self) -> str:
        return _SPLIT_RANGE.sub("", " ".join(word.text for word in self.words))

    @property
    def left(self) -> int:
        return min(word.left for word in self.words)

    @property
    def right(self) -> int:
        return max(word.right for word in self.words)

    @property
    def top(self) -> int:
        return min(word.top for word in self.words)

    @property
    def bottom(self) -> int:
        return max(word.top + word.height for word in self.words)

    @cached_property
    def size(self) -> float:
        return median(word.height for word in self.words)

    @property
    def group(self) -> tuple[int, int, int]:
        return self.words[0].group


@dataclass(frozen=True)
class Layout:
    text: str
    context: str
    headline: str | None
    outlet: str | None
    dropped: list[DroppedText] = field(default_factory=list)
    uncertain_words: list[str] = field(default_factory=list)
    possible_gaps: list[str] = field(default_factory=list)


def parse_words(table: str) -> list[Word]:
    found = []
    for line in table.split("\n"):
        cells = line.rstrip("\r").split("\t", 11)
        if len(cells) != 12 or cells[0] != "5":
            continue
        text = clean_line(cells[11], MAX_DETAIL_CHARS)
        if text is None:
            continue
        try:
            page, block, paragraph, number, _, left, top, width, height = (int(cell) for cell in cells[1:10])
            confidence = float(cells[10])
        except ValueError:
            continue
        found.append(Word(text, (page, block, paragraph), number, left, top, width, height, confidence))
    return found


def _segments(words: list[Word]) -> list[Row]:
    lines: dict[tuple[tuple[int, int, int], int], list[Word]] = {}
    for word in words:
        lines.setdefault((word.group, word.line), []).append(word)
    found = []
    for line in lines.values():
        ordered = sorted(line, key=lambda word: word.left)
        current = [ordered[0]]
        for word in ordered[1:]:
            if word.left - current[-1].right > COLUMN_GAP * max(word.height, current[-1].height):
                found.append(Row(tuple(current)))
                current = []
            current.append(word)
        found.append(Row(tuple(current)))
    return found


def _main_column(segments: list[Row], width: int) -> tuple[int, int] | None:
    clusters: list[list[Row]] = []
    for segment in sorted((item for item in segments if len(item.words) >= MIN_COLUMN_WORDS), key=lambda item: item.left):
        if clusters and segment.left - clusters[-1][-1].left <= 0.03 * width:
            clusters[-1].append(segment)
        else:
            clusters.append([segment])
    if not clusters:
        return None
    main = max(clusters, key=lambda rows: sum(len(row.text) for row in rows))
    return min(row.left for row in main), max(row.right for row in main)


def _in_column(row: Row, column: tuple[int, int] | None) -> bool:
    if column is None:
        return True
    shared = min(row.right, column[1]) - max(row.left, column[0])
    return shared >= MIN_COLUMN_OVERLAP * max(1, row.right - row.left)


def _rows(segments: list[Row]) -> list[Row]:
    lines: dict[tuple[tuple[int, int, int], int], list[Word]] = {}
    for segment in segments:
        lines.setdefault((segment.group, segment.words[0].line), []).extend(segment.words)
    rows = [Row(tuple(sorted(words, key=lambda word: word.left))) for words in lines.values()]
    return sorted(rows, key=lambda row: (row.top, row.left))


def _is_status_word(word: str) -> bool:
    return any(pattern.fullmatch(word) for pattern in (_CLOCK, _BATTERY_OR_NETWORK, _STATUS_WORD))


def _is_status_bar(row: Row, width: int, height: int) -> bool:
    if row.bottom > TOP_STATUS_SHARE * height:
        return False
    words = [word.text for word in row.words]
    if not any(_CLOCK.fullmatch(word) for word in words):
        return False
    if height < TALL_SCREEN_RATIO * width and not any(_BATTERY_OR_NETWORK.fullmatch(word) for word in words):
        return False
    return all(_is_status_word(word) for word in words)


def _address(row: Row, height: int) -> str | None:
    if ADDRESS_BAR_SHARE * height < row.top and row.bottom < (1 - ADDRESS_BAR_SHARE) * height:
        return None
    words = [word.text for word in row.words if len(word.text) > 2]
    if len(words) != 1:
        return None
    match = _LINK.fullmatch(words[0].rstrip("/"))
    return match.group() if match else None


def _is_interface(text: str) -> bool:
    if _READING_TIME.fullmatch(text.strip()):
        return True
    words = [word for word in (item.strip("|•·>+-—_").casefold() for item in text.split()) if word]
    actions = sections = position = 0
    while position < len(words):
        for size in range(min(_LONGEST_PHRASE, len(words) - position), 0, -1):
            kind = _PHRASES.get(" ".join(words[position : position + size]))
            if kind is not None:
                actions, sections, position = actions + kind, sections + (not kind), position + size
                break
        else:
            return False
    return actions > 0 or sections >= 2


def _is_count_line(text: str) -> bool:
    return bool(_ENGAGEMENT.match(text)) and any(ch.isdigit() for ch in text) and any(ch.isalpha() for ch in text)


def outlet_from_address(address: str) -> str | None:
    host = re.sub(r"^https?://", "", address.casefold()).partition("/")[0]
    if any(pattern.search(f"{host}/a") for _, pattern in _PLATFORMS):
        return None
    labels = host.split(".")
    if len(labels) < 2:
        return None
    index = -3 if len(labels) > 2 and labels[-2] in _SECOND_LEVEL else -2
    label = labels[index]
    return None if label in _NOT_OUTLETS else _OUTLET_DOMAINS.get(label, label)


def _outlet_line(row: Row, height: int) -> str | None:
    if row.top > MASTHEAD_SHARE * height:
        return None
    return _OUTLET_NAMES.get(" ".join(row.text.split()).strip("|•·").strip().casefold())


@dataclass
class _Sorted:
    kept: list[Row] = field(default_factory=list)
    context: list[str] = field(default_factory=list)
    dropped: list[DroppedText] = field(default_factory=list)
    outlet: str | None = None

    def drop(self, row: Row, reason: DroppedReason) -> None:
        self.dropped.append(DroppedText(text=clean_line(row.text, MAX_DETAIL_CHARS) or "", reason=reason))


def _sort_rows(rows: list[Row], width: int, height: int) -> _Sorted:
    result = _Sorted()
    address_outlet = None
    alone: dict[tuple[int, int, int], int] = {}
    for row in rows:
        alone[row.group] = alone.get(row.group, 0) + (not _is_interface(row.text) and not _is_count_line(row.text))
    for row in rows:
        address, name = _address(row, height), _outlet_line(row, height)
        separate = alone[row.group] == 0
        counts = _is_count_line(row.text) and (separate or len(_NUMBER.findall(row.text)) > 1)
        if _is_status_bar(row, width, height):
            result.drop(row, "status_bar")
        elif address is not None:
            address_outlet = address_outlet or outlet_from_address(address)
            result.context.append(address)
            result.drop(row, "address_bar")
        elif name is not None:
            result.outlet = result.outlet or name
            result.drop(row, "outlet_name")
        elif counts:
            result.context.append(row.text)
            result.drop(row, "interaction_counts")
        elif separate and _is_interface(row.text):
            result.drop(row, "navigation")
        else:
            result.context.append(row.text)
            result.kept.append(row)
    result.outlet = result.outlet or address_outlet
    return result


def _continues(previous: Row, row: Row) -> bool:
    unfinished = previous.text[-1].isalnum() or previous.text[-1] in ",-"
    mid_sentence = unfinished and row.text[0].islower()
    if _is_chrome(previous.text) or (_is_chrome(row.text) and not mid_sentence):
        return False
    if previous.group == row.group:
        return mid_sentence or previous.size < SIZE_BREAK * row.size
    return mid_sentence and row.top - previous.bottom <= JOIN_GAP * min(previous.size, row.size)


def _paragraphs(rows: list[Row]) -> list[list[Row]]:
    found: list[list[Row]] = []
    for row in rows:
        if found and _continues(found[-1][-1], row):
            found[-1].append(row)
        else:
            found.append([row])
    return found


def _joined(rows: list[Row]) -> str:
    text = rows[0].text
    for row in rows[1:]:
        hyphenated = len(text) > 1 and text[-1] == "-" and text[-2].isalpha() and row.text[0].isalpha()
        text += row.text if hyphenated else f" {row.text}"
    return text


def _size(paragraph: list[Row]) -> float:
    return median(row.size for row in paragraph)


def _word_count(paragraph: list[Row]) -> int:
    return sum(any(ch.isalnum() for ch in word.text) for row in paragraph for word in row.words)


def _headline_words(paragraph: list[Row]) -> int:
    return sum(
        any(ch.isalnum() for ch in word.text) and word.confidence >= MIN_LINE_CONFIDENCE and not _ICON_MARKS & set(word.text)
        for row in paragraph
        for word in row.words
    )


def _usual_size(paragraphs: list[list[Row]]) -> float:
    sizes = sorted(row.size for paragraph in paragraphs for row in paragraph for _ in row.words)
    return sizes[len(sizes) // 2]


def _headline(paragraphs: list[list[Row]]) -> tuple[int, int] | None:
    usable = [item for item in paragraphs if not all(_is_chrome(row.text) for row in item)]
    fitting = [
        item for item in usable if MIN_HEADLINE_WORDS <= _headline_words(item) and _word_count(item) <= MAX_HEADLINE_WORDS
    ]
    if not fitting:
        return None
    first = max(fitting, key=_size)
    start = next(index for index, item in enumerate(paragraphs) if item is first)
    end = start + 1

    def fits(item: list[Row], space: int) -> bool:
        total = _word_count(item) + sum(_word_count(part) for part in paragraphs[start:end])
        near = space <= JOIN_GAP * _size(first)
        same_size = HEADLINE_LINE_SIZE * _size(first) <= _size(item)
        return near and same_size and total <= MAX_HEADLINE_WORDS and any(item is part for part in usable)

    while start > 0 and fits(paragraphs[start - 1], paragraphs[start][0].top - paragraphs[start - 1][-1].bottom):
        start -= 1
    while end < len(paragraphs) and fits(paragraphs[end], paragraphs[end][0].top - paragraphs[end - 1][-1].bottom):
        end += 1
    chosen = paragraphs[start:end]
    others = [item for item in usable if not any(item is part for part in chosen)]
    if others and _size(first) < HEADLINE_SIZE * _usual_size(others):
        return None
    if not others and _joined(chosen[-1]).endswith((".", "…")):
        return None
    return start, end


def _gaps(rows: list[Row]) -> list[str]:
    found = []
    for row in rows:
        if len(row.words) < MIN_GAP_ROW_WORDS:
            continue
        spaces = [(right.left - left.right, left, right) for left, right in pairwise(row.words)]
        usual = median(space for space, _, _ in spaces)
        for space, left, right in spaces:
            if space > GAP_VERSUS_USUAL * usual and space > GAP_VERSUS_HEIGHT * row.size:
                found.append(clean_line(f"{left.text} … {right.text}", MAX_DETAIL_CHARS) or "")
    return list(dict.fromkeys(found))[:MAX_GAPS]


def _clear_rows(segments: list[Row], result: _Sorted) -> list[Row]:
    kept = []
    for segment in segments:
        letters = [word for word in segment.words if any(ch.isalnum() for ch in word.text)]
        if letters and fmean(word.confidence for word in letters) >= MIN_LINE_CONFIDENCE:
            kept.append(segment)
        else:
            result.drop(segment, "unreadable_marks")
    return kept


def read_layout(words: list[Word], width: int, height: int) -> Layout | None:
    unclear = _Sorted()
    segments = _clear_rows(_segments(words), unclear)
    column = _main_column(segments, width)
    main = _sort_rows(_rows([item for item in segments if _in_column(item, column)]), width, height)
    side = _sort_rows(_rows([item for item in segments if not _in_column(item, column)]), width, height)
    beside = []
    for paragraph in _paragraphs(side.kept):
        if not main.kept or _has_body_sentence(_joined(paragraph)):
            beside.append(paragraph)
            continue
        for row in paragraph:
            side.context.remove(row.text)
            side.drop(row, "side_column")
    kept = [*main.kept, *(row for paragraph in beside for row in paragraph)]
    spoken = [word for row in kept for word in row.words if sum(ch.isalpha() for ch in word.text) >= 2]
    dropped = [*main.dropped, *side.dropped, *unclear.dropped][:MAX_DROPPED]
    if len(spoken) < MIN_READ_WORDS:
        return None
    paragraphs = _paragraphs(main.kept)
    headline = _headline(paragraphs) if paragraphs else None
    if headline is not None:
        start, end = headline
        paragraphs[start:end] = [[row for item in paragraphs[start:end] for row in item]]
    uncertain = [
        word.text
        for row in kept
        for word in row.words
        if word.confidence < UNCERTAIN_CONFIDENCE and any(ch.isalnum() for ch in word.text)
    ]
    return Layout(
        text="\n\n".join(_joined(item) for item in (*paragraphs, *beside)),
        context="\n".join((*main.context, *side.context)),
        headline=_joined(paragraphs[headline[0]]) if headline is not None else None,
        outlet=main.outlet or side.outlet,
        dropped=dropped,
        uncertain_words=list(dict.fromkeys(uncertain))[:MAX_UNCERTAIN_WORDS],
        possible_gaps=_gaps(kept),
    )
