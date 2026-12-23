from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256

from .documents import NOT_ENTITIES, CoverageDocument
from .similarity import Fingerprint, longest_shared_run, split_words

MIN_WHOLE_QUOTE_WORDS = 4
MIN_SHARED_QUOTE_WORDS = 6
MAX_QUOTE_CHARS = 1000

_POSTING = (
    r"(?:post(?:s|ed|ing)?|wrote|writing|said|says|messages?|statement|shared|announced"
    r"|videos?|reels?|captions?|captioned)"
)
_HOST = r"(?:https?://)?(?<![\w.-])(?:(?:www|m|mobile|web)\.)?"


@dataclass(frozen=True)
class Platform:
    key: str
    name: str
    cue: re.Pattern[str]
    addresses: tuple[re.Pattern[str], ...]
    handle: re.Pattern[str]


@dataclass(frozen=True)
class PostReference:
    platform: Platform
    post_id: str
    handle: str | None
    matched_text: str


@dataclass(frozen=True)
class HandleMention:
    platform: Platform
    handle: str
    passage: str
    focus: str


@dataclass(frozen=True)
class QuotedPost:
    platform: Platform
    speakers: frozenset[str]
    phrase: Fingerprint
    passage: str
    focus: str

    @property
    def key(self) -> str:
        return sha256(" ".join(self.phrase.values).encode("utf-8")).hexdigest()[:16]

    def echoes(self, other: "QuotedPost") -> bool:
        if self.platform.key != other.platform.key or not self.speakers & other.speakers:
            return False
        shared = longest_shared_run(self.phrase, other.phrase)[1]
        whole = min(len(self.phrase.values), len(other.phrase.values))
        return shared >= MIN_SHARED_QUOTE_WORDS or (shared == whole and shared >= MIN_WHOLE_QUOTE_WORDS)


def _cue(names: str, extra: str = "") -> re.Pattern[str]:
    return re.compile(
        rf"\b{_POSTING}\b[^\n]{{0,60}}?\b(?:on|to|via)\s+(?:{names})\b"
        rf"|\b(?:[Oo]n|[Vv]ia)\s+(?:{names})\b[^\n]{{0,60}}?\b{_POSTING}\b"
        rf"|\b(?:{names})\s+(?:posts?|messages?|statement|videos?|reels?)\b{extra}"
    )


def _addresses(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.I) for pattern in patterns)


_PLAIN_HANDLE = re.compile(r"(?<![\w@./])@(\w{2,30})\b(?!\.\w)")
_DOTTED_HANDLE = re.compile(r"(?<![\w@./])@(\w[\w-]*(?:\.\w[\w-]*)*)")
_FEDERATED_HANDLE = re.compile(r"(?<![\w@./])@(\w{2,30}(?:@\w[\w-]*(?:\.\w[\w-]*)+)?)")

PLATFORMS = (
    Platform(
        "truthsocial",
        "Truth Social",
        _cue(r"Truth\s+Social"),
        _addresses(_HOST + r"truthsocial\.com/(?:@|users/)(?P<handle>\w{1,30})/(?:posts/|statuses/)?(?P<id>\d+)"),
        _PLAIN_HANDLE,
    ),
    Platform(
        "x",
        "X",
        _cue("X|Twitter", r"|\b[Tt]weet(?:ed|s)?\b"),
        _addresses(_HOST + r"(?:x|twitter)\.com/(?P<handle>\w{1,15})/(?:web/)?status(?:es)?/(?P<id>\d+)"),
        _PLAIN_HANDLE,
    ),
    Platform(
        "bluesky",
        "Bluesky",
        _cue("Bluesky|BlueSky"),
        _addresses(_HOST + r"bsky\.app/profile/(?P<handle>[\w.:-]+)/post/(?P<id>\w+)"),
        _DOTTED_HANDLE,
    ),
    Platform(
        "threads",
        "Threads",
        _cue("Threads"),
        _addresses(_HOST + r"threads\.(?:net|com)/(?:@(?P<handle>[\w.]+)/post|t)/(?P<id>[\w-]+)"),
        _DOTTED_HANDLE,
    ),
    Platform(
        "mastodon",
        "Mastodon",
        _cue("Mastodon"),
        _addresses(
            r"https?://(?!(?:www\.)?truthsocial\.com)(?P<host>[\w-]+(?:\.[\w-]+)+)/(?:web/)?"
            r"(?:@(?P<handle>\w+(?:@[\w.-]+)?)|users/(?P<user>\w+)/statuses)/(?P<id>\d{15,20})(?![\w-])"
        ),
        _FEDERATED_HANDLE,
    ),
    Platform(
        "instagram",
        "Instagram",
        _cue("Instagram"),
        _addresses(
            _HOST + r"instagram\.com/(?:(?!(?:p|reels?|tv)/)(?P<handle>[\w.]+)/)?(?:p|reels?|tv)/(?P<id>[\w-]+)"
        ),
        _DOTTED_HANDLE,
    ),
    Platform(
        "facebook",
        "Facebook",
        _cue("Facebook"),
        _addresses(
            _HOST + r"facebook\.com/(?:groups/[\w.-]+|(?P<handle>[\w.-]+))/(?:posts|permalink|videos)/"
            r"(?:[^/\s?#]+/)?(?P<id>pfbid\w+|\d{6,})",
            _HOST + r"facebook\.com/(?:permalink|story)\.php\?(?:[^\s#]{0,300}?&)?story_fbid=(?P<id>pfbid\w+|\d{6,})",
            _HOST + r"facebook\.com/(?:reel/|(?:watch/?|photo(?:\.php|/)?)\?(?:[^\s#]{0,300}?&)?(?:v|fbid)=)(?P<id>\d{6,})",
        ),
        _DOTTED_HANDLE,
    ),
    Platform(
        "tiktok",
        "TikTok",
        _cue("TikTok"),
        _addresses(_HOST + r"tiktok\.com/@(?P<handle>[\w.]+)/(?:video|photo)/(?P<id>\d+)"),
        _DOTTED_HANDLE,
    ),
)

_PROMOTION = re.compile(r"\bfollow(?:ing)?\b", re.I)
_SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?](?!\s|$)[^\n.!?]*)*[.!?]?")
_ABBREVIATION = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Sen|Gov|Rep|Prof|Gen|Lt|Sgt|St|Jr|Sr|[A-WYZ])\.(?=\s)")
_QUOTE = re.compile(
    rf"“([^“”\n]{{1,{MAX_QUOTE_CHARS}}})”"
    rf'|"([^"\n]{{1,{MAX_QUOTE_CHARS}}})"'
    rf"|«([^«»\n]{{1,{MAX_QUOTE_CHARS}}})»"
    rf"|‘((?:[^‘’\n]|’(?=\w)){{1,{MAX_QUOTE_CHARS}}})’"
    rf"|(?<!\w)'(?=\S)((?:[^'\n]|(?<=\w)'(?=\w)){{1,{MAX_QUOTE_CHARS}}})'(?!\w)"
)
_QUOTE_MARK = "\ue000"
_SPOKEN = re.compile(r"\b(?:told|interview|(?:news|press)\s+conference|rally|briefing|speech)\b", re.I)
_WRITTEN = re.compile(r"\b(?:wrote|writes|writing|posted|post|read|reads)\b", re.I)
_CAPITALIZED = re.compile(r"(?<![\w@])[A-Z][\w'’-]+")
_NOT_SPEAKERS = NOT_ENTITIES | frozenset(
    """
    president vice prime minister mayor senator governor congressman congresswoman representative secretary chairman
    chairwoman chair chief judge justice king queen prince princess sir lady former late later earlier post posting
    """.split()
)


def _bare_handle(platform: Platform, handle: str) -> str:
    lowered = handle.lower()
    return lowered.removesuffix(".bsky.social") if platform.key == "bluesky" else lowered


def post_references(text: str) -> list[PostReference]:
    found = []
    for platform in PLATFORMS:
        for pattern in platform.addresses:
            for match in pattern.finditer(text):
                parts = match.groupdict()
                handle = parts.get("handle") or parts.get("user")
                post_id = match["id"]
                if platform.key == "x" and handle and handle.lower() == "i":
                    handle = None
                if host := parts.get("host"):
                    post_id = f"{host.lower()}/{post_id}"
                    handle = handle if handle and "@" in handle else f"{handle}@{host}"
                found.append(
                    PostReference(platform, post_id, _bare_handle(platform, handle) if handle else None, match.group())
                )
    return found


def _platforms_in(passage: str) -> list[Platform]:
    if _PROMOTION.search(passage):
        return []
    return [platform for platform in PLATFORMS if platform.cue.search(passage)]


def handle_mentions(text: str) -> list[HandleMention]:
    found = []
    for sentence in _SENTENCE.finditer(text):
        passage = sentence.group()
        for platform in _platforms_in(passage):
            for match in platform.handle.finditer(passage):
                found.append(HandleMention(platform, _bare_handle(platform, match.group(1)), passage, match.group()))
    return found


@dataclass(frozen=True)
class _Outline:
    text: str
    origins: list[int]
    quotes: dict[int, re.Match[str]]

    def quotes_in(self, sentence: re.Match[str]) -> list[re.Match[str]]:
        return [quote for at, quote in self.quotes.items() if sentence.start() <= at < sentence.end()]


def _outline(text: str) -> _Outline:
    pieces: list[str] = []
    origins: list[int] = []
    quotes: dict[int, re.Match[str]] = {}
    at = 0
    for match in _QUOTE.finditer(text):
        before = text[at : match.start()]
        pieces.append(before)
        origins.extend(range(at, match.start()))
        quotes[len(origins)] = match
        introduced = before.rstrip().endswith((":", ","))
        mark = _QUOTE_MARK + ("." if introduced and match.group()[-2] in ".!?" else "")
        pieces.append(mark)
        origins.extend([match.start()] * len(mark))
        at = match.end()
    pieces.append(text[at:])
    origins.extend(range(at, len(text)))
    joined = _ABBREVIATION.sub(lambda item: item.group()[:-1] + "\u2024", "".join(pieces))
    return _Outline(joined, origins, quotes)


def _names(passage: str) -> frozenset[str]:
    plain = re.sub(r"['’]s\b", "", passage)
    words = {word.value for match in _CAPITALIZED.finditer(plain) for word in split_words(match.group())}
    handles = {match.group(1).lower() for match in _DOTTED_HANDLE.finditer(plain)}
    return frozenset(word for word in words if len(word) >= 3 and word not in _NOT_SPEAKERS) | handles


def _attributed_quotes(outline: _Outline) -> Iterator[tuple[Platform, frozenset[str], int, re.Match[str]]]:
    sentences = list(_SENTENCE.finditer(outline.text))
    for index, sentence in enumerate(sentences):
        passage = sentence.group()
        platforms = _platforms_in(passage)
        if not platforms:
            continue
        speakers = _names(passage)
        quotes = [] if _SPOKEN.search(passage) else outline.quotes_in(sentence)
        if not outline.quotes_in(sentence) and index + 1 < len(sentences):
            following = sentences[index + 1]
            named = _names(following.group())
            compatible = not named or (
                _WRITTEN.search(following.group()) and (not speakers or bool(named & speakers))
            )
            if compatible and not _SPOKEN.search(following.group()):
                quotes = outline.quotes_in(following)
                speakers = speakers | named
        lead = len(passage) - len(passage.lstrip())
        for platform in platforms:
            for quote in quotes:
                yield platform, speakers, outline.origins[sentence.start() + lead], quote


def quoted_posts(document: CoverageDocument) -> list[QuotedPost]:
    found = []
    for platform, speakers, start, quote in _attributed_quotes(_outline(document.text)):
        phrase = Fingerprint(quote.group()[1:-1])
        if len(phrase.values) < MIN_WHOLE_QUOTE_WORDS:
            continue
        begin = min(start, quote.start())
        found.append(
            QuotedPost(
                platform=platform,
                speakers=speakers or document.entities,
                phrase=phrase,
                passage=document.text[begin : quote.end()],
                focus=document.text[start : start + 1],
            )
        )
    return found
