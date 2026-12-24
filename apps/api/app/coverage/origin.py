from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from itertools import combinations

from .documents import CoverageDocument, share_entities, share_subject, url_host, url_key
from .publisher import publisher_domain, shared_publisher
from .similarity import Fingerprint, containment, split_words
from .social import handle_mentions, post_references, quoted_posts
from .types import MAX_RECEIPT_CHARS, CoverageCluster, DependencySignal, OverlapReceipt, SignalKind

BYLINE_WINDOW = timedelta(hours=48)
HANDLE_WINDOW = timedelta(hours=72)
COPY_KINDS = frozenset({"exact_copy", "near_duplicate", "trimmed_reprint"})
JOINING_KINDS = COPY_KINDS | {"shared_narration"}
MIN_HEADLINE_WORDS = 6
MAX_CAPTION_WORDS = 40
MIN_CAPTURE_CONTAINMENT = 0.20
MIN_CAPTURE_RUNS = 10
CAPTURE_WINDOW = timedelta(days=30)
CREDIT_EDGE_CHARS = 300
IMAGE_CREDIT_CHARS = 200
_QUOTED_FROM = "the same words quoted from a "


@dataclass(frozen=True)
class WireService:
    label: str
    name: str
    codes: str
    domains: frozenset[str]


WIRE_SERVICES = (
    WireService("Associated Press", r"Associated\s+Press", "AP", frozenset({"apnews.com", "ap.org"})),
    WireService("Reuters", r"Reuters", "Reuters|REUTERS", frozenset({"reuters.com"})),
    WireService("Agence France-Presse", r"Agence\s+France[\s-]Presse", "AFP", frozenset({"afp.com"})),
    WireService("Bloomberg News", r"Bloomberg\s+News", "Bloomberg|BLOOMBERG", frozenset({"bloomberg.com"})),
    WireService("Press Trust of India", r"Press\s+Trust\s+of\s+India", "PTI", frozenset({"ptinews.com"})),
    WireService("Deutsche Presse-Agentur", r"Deutsche\s+Presse[\s-]Agentur", "dpa|DPA", frozenset({"dpa.com"})),
    WireService("Storyful", r"Storyful", "Storyful", frozenset({"storyful.com"})),
)
PRESS_SERVICES = (
    ("PR Newswire", re.compile(r"/\s?PR\s?Newswire(?:-\w+)?\s?/|\bPR\s?Newswire\b", re.I), "prnewswire.com"),
    ("Business Wire", re.compile(r"\(?\b(?:Business\s?Wire|BUSINESS\s?WIRE)\b\)?"), "businesswire.com"),
    ("GlobeNewswire", re.compile(r"\(?\bGlobe\s?Newswire\b\)?", re.I), "globenewswire.com"),
)
_PRESS_HOSTS = {host: label for label, _, host in PRESS_SERVICES}
_PRESS_PATH = re.compile(r"/(?:press|news|media)-?releases?(?:/|$)", re.I)

_NAMED = r"[A-Z][\w&'’-]*"
_LABEL = rf"(?P<label>(?:[Tt]he\s+)?{_NAMED}(?:[ \t]+(?:(?:of|the|and|&)[ \t]+)?{_NAMED}){{0,6}}|[\w-]+(?:\.[\w-]+)+)"
_SYNDICATION = re.compile(
    r"(?:^[^\w\n]*|\b(?i:article|story|report|column|post|piece|content|version)\b[^\n.!?]{0,40}?)"
    r"(?i:originally\s+(?:published|appeared)\s+(?:by|on|in|at)|first\s+(?:published|appeared)\s+(?:by|on|in|at)"
    r"|(?:re)?published\s+(?:here\s+)?with\s+permission\s+(?:from|of)|republished\s+from|distributed\s+by"
    rf"|syndicated\s+(?:by|from))\s+{_LABEL}",
    re.M,
)

_GENERIC_BYLINE = re.compile(r"\b(?:staff|editors?|editorial|admin|newsroom|desk|team|reporters?|correspondents?|news)\b", re.I)


@dataclass(frozen=True)
class OriginEvidence:
    signal_kind: SignalKind
    matched_text: str
    origin_label: str
    link_key: str
    needs_shared_entities: bool
    handle_key: str | None = None
    one_of_several: bool = False


@dataclass(frozen=True)
class Citation:
    source: str
    target: str
    matched_text: str
    origin_label: str


@dataclass(frozen=True)
class _Link:
    left: str
    right: str
    kind: str
    detail: str


@dataclass(frozen=True)
class OriginGraph:
    clusters: list[CoverageCluster]
    signals: list[DependencySignal]
    cross_stream_overlaps: list[OverlapReceipt]
    warnings: list[str]
    may_be_too_high: bool


def _receipt(document: CoverageDocument, text: str, focus: str = "") -> str:
    limit = max(1, min(MAX_RECEIPT_CHARS, len(document.text) // 2))
    trimmed = text.strip()
    start = max(0, min(trimmed.find(focus), len(trimmed) - limit))
    return trimmed[start : start + limit].strip()


def _origin_key(label: str) -> str:
    return "origin:" + re.sub(r"^the\s+", "", " ".join(label.casefold().split()))


def _on_domain(host: str | None, domains: Iterable[str]) -> bool:
    return host is not None and any(host == domain or host.endswith(f".{domain}") for domain in domains)


_PROSE = r"(?:[^\n.!?]|\b[A-Z]\.)"
_IMAGE = (
    r"(?:(?:file|cover|lead|main|featured|header)\s+)?"
    r"(?:photo(?:s|graphs?|graphy)?|images?|pictures?|pics?|credits?|captions?|illustrations?|graphics?|videos?|handouts?)"
)
_IMAGE_CREDIT = re.compile(
    rf"(?:^|[.!?(\[|])[^\w\n]*{_IMAGE}\b[^\n.!?]{{0,40}}?"
    rf"(?::|/|©|\b(?:by|via|from|courtesy|credit|source)\b){_PROSE}{{0,80}}$",
    re.I,
)
_IMAGE_LABEL_LINE = re.compile(rf"(?:^|\n)[^\w\n]*{_IMAGE}(?:\s+(?:credit|source|by))?[^\w\n]*\n\s*$", re.I)


def _is_image_credit(text: str, at: int) -> bool:
    line_start = text.rfind("\n", 0, at) + 1
    lead = text[max(line_start, at - IMAGE_CREDIT_CHARS) : at]
    before = text[max(0, line_start - 80) : line_start]
    return bool(_IMAGE_CREDIT.search(lead) or _IMAGE_LABEL_LINE.search(before))


def _wire_patterns(wire: WireService) -> tuple[re.Pattern[str], ...]:
    either = f"(?i:{wire.name})|{wire.codes}"
    return (
        re.compile(rf"^[^\w\n]*[A-Z][^\n(]{{1,80}}\((?P<name>{wire.codes})\)[ \t]*(?:[—–―-]+)", re.M),
        re.compile(
            rf"^[^\w\n]*(?:by|source|from|via)\b{_PROSE}{{0,80}}?\b(?:the\s+)?(?P<name>{wire.name})"
            r"(?:\s+(?:writers?|staff|reporters?))?[^\w\n]*$",
            re.M | re.I,
        ),
        re.compile(rf"^[^\w\n]*(?i:by)\s{_PROSE}{{2,80}}?[,/|(—–-]\s*(?P<name>{either})[^\w\n]*$", re.M),
        re.compile(
            rf"(?:^|\(|[.!?]\s)[^\w\n]{{0,10}}(?i:reporting\s+by)\s{_PROSE}{{0,200}}?\b(?P<name>{either})\b"
            r"(?=\s*(?:[.;,)]|$))",
            re.M,
        ),
        re.compile(
            r"^[^\w\n]{0,10}(?=[^\n]{0,160}(?:\b(?:19|20)\d\d\b|copyright|rights\s+reserved))"
            rf"(?:©|\(c\)|copyright)[^\n]{{0,40}}?\b(?P<name>{wire.name})\b(?!\s*/)[^\n]{{0,100}}$",
            re.M | re.I,
        ),
        re.compile(
            rf"^[^\w\n]*(?:[Tt]he\s+)?(?P<name>{wire.name})\s+(?i:writers?|journalists?|reporters?)\s{_PROSE}{{2,300}}?\bcontributed\s+to\s+(?:this|the)\s+(?:report|story|article)\b",
            re.M,
        ),
    )


_WIRE_PATTERNS = {wire.label: _wire_patterns(wire) for wire in WIRE_SERVICES}
_WIRE_LINE = {
    wire.label: re.compile(
        rf"^[^\w\n©]*(?:the\s+)?(?:{wire.name})(?:\s+(?:writers?|staff|reporters?))?[^\w\n]*$", re.M | re.I
    )
    for wire in WIRE_SERVICES
}
_WIRE_PARENTHETICAL = {
    wire.label: re.compile(rf"(?<!Press )(?<!Presse )\((?:{wire.codes})\)") for wire in WIRE_SERVICES
}
_ANY_AGENCY = "|".join(
    [f"(?i:{wire.name})" for wire in WIRE_SERVICES]
    + [code for wire in WIRE_SERVICES for code in wire.codes.split("|") if code.casefold() != wire.name.casefold()]
)
_AGENCY_LIST = rf"(?:{_ANY_AGENCY})(?:\s*(?:/|,\s*and\b|,|&|\+|\band\b)\s*(?:{_ANY_AGENCY}))*"
_WITH_INPUTS = r"(?:(?i:with)\s+(?:[a-z]+\s+){0,2}(?:inputs?|material)\s+from\s+)"
_OUTLET = r"(?:[A-Z\d][\w&'’-]*(?:\s+[A-Z\d][\w&'’-]*){0,6}|(?i:staff|agencies))"
_CLOSING_CREDITS = (
    re.compile(rf"^[^\w\n©]*(?:{_WITH_INPUTS}|(?i:with)\s+)?(?P<agencies>{_AGENCY_LIST})[^\w\n]*$"),
    re.compile(rf"\((?:{_WITH_INPUTS}|(?i:with)\s+|{_OUTLET}\s+(?:with|and)\s+)??(?P<agencies>{_AGENCY_LIST})\)[^\w\n]*$"),
    re.compile(r"[.!?”\"'’)\]]\s+(?P<agencies>(?:AP|AFP|REUTERS|PTI)(?:/(?:AP|AFP|REUTERS|PTI))*)[^\w\n]*$"),
)
_IMAGE_WORD = re.compile(rf"\b{_IMAGE}\b", re.I)
_FORMER = re.compile(r"\b(?:former|formerly|ex)\b", re.I)
_FOOTER_LINE = re.compile(r"\s*(?:(?:first\s+)?published|(?:last\s+)?updated|copyright)\b[^\n]{0,120}|\s*©[^\n]{0,120}", re.I)
_VIA_STORYFUL = re.compile(r"\bvia\s+Storyful\b", re.I)


def _is_credit_line(text: str, match: re.Match[str]) -> bool:
    before = text[: match.start()].rstrip()
    if not text[match.end() :].strip():
        return True
    return match.start() <= CREDIT_EDGE_CHARS and not before.endswith((".", "!", "?", '"', "”"))


def _is_credit_mark(text: str, match: re.Match[str]) -> bool:
    if match.end() >= len(text) - CREDIT_EDGE_CHARS:
        return True
    if match.start() > CREDIT_EDGE_CHARS:
        return False
    line_start = text.rfind("\n", 0, match.start()) + 1
    line_end = text.find("\n", match.end())
    if text[match.end() : line_end if line_end >= 0 else len(text)].strip(" \t."):
        return True
    lead = text[line_start : match.start()].strip()
    return lead.isupper() or lead.casefold().startswith("by ")


def _attribution(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"\b(?i:according\s+to|reported\s+by|told|citing|cited\s+by|quoted\s+by)\s+(?:[Tt]he\s+)?(?:{name})(?!\w)"
        rf"|(?<!\w)(?:{name})\s+(?:first\s+|has\s+|had\s+)?(?:reported|reports|contributed)\b"
    )


_WIRE_ATTRIBUTION = {
    wire.label: _attribution(wire.name if wire.label == "Bloomberg News" else f"{wire.name}|{wire.codes}")
    for wire in WIRE_SERVICES
}


def _wire_author(wire: WireService) -> re.Pattern[str]:
    initials = "|".join(code for code in wire.codes.split("|") if code.isupper() and len(code) <= 4)
    ending = rf"(?:^|\s)(?:[Tt]he\s+)?(?i:{wire.name})|[,/|(–—-]\s*(?:{wire.codes})" + (rf"|\s(?:{initials})" if initials else "")
    return re.compile(rf"(?:{ending})(?:\s+(?i:writers?|staff|reporters?|journalists?))?(?:\s+in\s+[^,;]{{1,60}})?\)?$")


_WIRE_AUTHOR = {wire.label: _wire_author(wire) for wire in WIRE_SERVICES}


def _closing_agencies(document: CoverageDocument) -> tuple[str, frozenset[str]]:
    text = document.text
    end = len(text.rstrip())
    start = text.rfind("\n", 0, end) + 1
    while start and _FOOTER_LINE.fullmatch(text[start:end]):
        end = len(text[:start].rstrip())
        start = text.rfind("\n", 0, end) + 1
    line = text[start:end]
    for pattern in _CLOSING_CREDITS:
        match = pattern.search(line)
        if match is None or _IMAGE_WORD.search(line[match.start() : match.start("agencies")]):
            continue
        if not _is_image_credit(text, start + match.start("agencies")):
            listed = match["agencies"]
            names = {wire.label for wire in WIRE_SERVICES if re.search(rf"(?<!\w)(?:(?i:{wire.name})|{wire.codes})(?!\w)", listed)}
            return match.group().strip(), frozenset(names)
    return "", frozenset()


def _wire_credit(document: CoverageDocument, wire: WireService) -> str | None:
    if _on_domain(document.host, wire.domains):
        return document.final_url
    text = document.text
    exact = re.compile(rf"(?:the\s+)?(?:{wire.name}|{wire.codes})(?:\s+news)?", re.I)
    for field in (*document.authors, document.site_name, document.source_label):
        if field and exact.fullmatch(field.strip()):
            return field
    for author in document.authors:
        if _WIRE_AUTHOR[wire.label].search(author.strip()) and not _FORMER.search(author):
            return author
    for pattern in _WIRE_PATTERNS[wire.label]:
        for match in pattern.finditer(text):
            if not _is_image_credit(text, match.start("name")):
                return match.group()
    for pattern, accepted in ((_WIRE_LINE, _is_credit_line), (_WIRE_PARENTHETICAL, _is_credit_mark)):
        for match in pattern[wire.label].finditer(text):
            if accepted(text, match) and not _is_image_credit(text, match.start()):
                return match.group()
    if wire.label == "Storyful" and (match := _VIA_STORYFUL.search(text)):
        return match.group()
    return None


def _press_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found = []
    for label, pattern, host in PRESS_SERVICES:
        receipt = document.final_url if _on_domain(document.host, (host,)) else None
        if receipt is None and (match := pattern.search(document.text)):
            receipt = match.group()
        if receipt:
            shown = _receipt(document, receipt)
            found.append(OriginEvidence("press_release_origin", shown, label, _origin_key(label), True))
    for url in document.links:
        host = url_host(url)
        key = url_key(url)
        if host is None or key is None or key in document.page_urls:
            continue
        service = next((label for domain, label in _PRESS_HOSTS.items() if _on_domain(host, (domain,))), None)
        if service or _PRESS_PATH.search(url):
            found.append(
                OriginEvidence("press_release_origin", _receipt(document, url), service or host, f"page:{key}", False)
            )
    return found


def _social_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found = []
    linked: set[str] = set()
    for post in post_references("\n".join((document.text, *document.links))):
        platform = post.platform
        handle_key = f"handle:{platform.key}:{post.handle}" if post.handle else None
        if handle_key:
            linked.add(handle_key)
        label = f"@{post.handle}" if post.handle else f"{platform.name} post {post.post_id}"
        receipt = _receipt(document, post.matched_text, post.post_id)
        key = f"post:{platform.key}:{post.post_id}"
        found.append(OriginEvidence("single_social_origin", receipt, label, key, False, handle_key))
    for mention in handle_mentions(document.text):
        key = f"handle:{mention.platform.key}:{mention.handle}"
        if key not in linked:
            receipt = _receipt(document, mention.passage, mention.focus)
            found.append(OriginEvidence("single_social_origin", receipt, f"@{mention.handle}", key, True, key))
    for quoted in quoted_posts(document):
        receipt = _receipt(document, quoted.passage)
        key = f"quote:{quoted.platform.key}:{quoted.key}"
        found.append(OriginEvidence("single_social_origin", receipt, f"{quoted.platform.name} post", key, True))
    return found


def _main_credit(document: CoverageDocument, credits: dict[str, str | None]) -> str | None:
    def place(wire: WireService) -> tuple[bool, int]:
        at = document.text.find(credits[wire.label] or "")
        return not _on_domain(document.host, wire.domains), at if at >= 0 else len(document.text)

    direct = [wire for wire in WIRE_SERVICES if credits[wire.label]]
    return min(direct, key=place).label if direct else None


def detect_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found: list[OriginEvidence] = []
    closing, agencies = _closing_agencies(document)
    credits = {wire.label: _wire_credit(document, wire) for wire in WIRE_SERVICES}
    main = _main_credit(document, credits)
    for wire in WIRE_SERVICES:
        if receipt := credits[wire.label] or (closing if wire.label in agencies else None):
            focus = re.search(rf"(?i:{wire.name})|{wire.codes}", receipt)
            shown = _receipt(document, receipt, focus.group() if focus else "")
            several = main != wire.label if main else len(agencies) > 1
            found.append(
                OriginEvidence("wire_credit", shown, wire.label, _origin_key(wire.label), True, one_of_several=several)
            )
    for match in _SYNDICATION.finditer(document.text):
        label = re.sub(r"^the\s+", "", " ".join(match["label"].split()), flags=re.I)
        receipt = _receipt(document, match.group())
        found.append(OriginEvidence("syndication_notice", receipt, label, _origin_key(label), True))
    canonical_host = url_host(document.canonical_url)
    canonical_key = url_key(document.canonical_url)
    if canonical_key and canonical_host and document.host and canonical_host != document.host:
        receipt = _receipt(document, document.canonical_url or "")
        found.append(
            OriginEvidence("syndication_notice", receipt, canonical_host, f"page:{canonical_key}", False)
        )
    found.extend(_press_origins(document))
    found.extend(_social_origins(document))
    unique: dict[tuple[str, str], OriginEvidence] = {}
    for item in found:
        unique.setdefault((item.signal_kind, item.link_key), item)
    return list(unique.values())


def _byline(document: CoverageDocument) -> dict[str, str]:
    names: dict[str, str] = {}
    wires = [re.compile(rf"\b(?:{wire.name}|{wire.codes})\b", re.I) for wire in WIRE_SERVICES]
    for author in document.authors:
        name = re.sub(r"^by\s+", "", " ".join(author.split()), flags=re.I)
        if len(name.split()) >= 2 and not _GENERIC_BYLINE.search(name) and not any(p.search(name) for p in wires):
            names.setdefault(name.casefold(), name)
    return names


def _find_citations(
    ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]
) -> tuple[dict[tuple[str, str], Citation], list[tuple[str, str]]]:
    citations: dict[tuple[str, str], Citation] = {}
    unrelated: list[tuple[str, str]] = []
    pages: dict[str, CoverageDocument] = {}
    credited: dict[str, list[CoverageDocument]] = defaultdict(list)
    for document in ordered:
        for key in document.page_urls:
            pages.setdefault(key, document)
        for item in evidence[document.document_id]:
            if item.signal_kind == "wire_credit" and not item.one_of_several:
                credited[item.origin_label].append(document)

    def add(source: CoverageDocument, target: CoverageDocument, receipt: str, label: str) -> None:
        pair = (source.document_id, target.document_id)
        if pair[0] != pair[1]:
            citations.setdefault(pair, Citation(*pair, _receipt(source, receipt), label))

    for document in ordered:
        has_own_wire = any(
            item.signal_kind == "wire_credit" and not item.one_of_several for item in evidence[document.document_id]
        )
        for url in document.links:
            key = url_key(url)
            if key not in pages or key in document.page_urls:
                continue
            target = pages[key]
            if share_subject(document, target) or post_references(url):
                add(document, target, url, target.outlet)
            else:
                unrelated.append((document.document_id, target.document_id))
        for item in evidence[document.document_id]:
            if item.one_of_several and not has_own_wire:
                source = next((other for other in credited[item.origin_label] if share_entities(document, other)), None)
                if source is not None:
                    add(document, source, item.matched_text, item.origin_label)
            if item.signal_kind != "syndication_notice" or not item.link_key.startswith("origin:"):
                continue
            for other in ordered:
                outlets = {_origin_key(name) for name in (other.site_name, other.source_label, other.host) if name}
                if item.link_key in outlets and share_entities(document, other):
                    add(document, other, item.matched_text, item.origin_label)
                    break
        named: set[str] = set()
        for other in ordered:
            name = other.site_name or other.source_label
            if not name or len(name) < 4 or name in named or name in (document.site_name, document.source_label):
                continue
            if other is document or not share_entities(document, other):
                continue
            if match := _attribution(re.escape(name)).search(document.text):
                named.add(name)
                add(document, other, match.group(), name)
        for wire in WIRE_SERVICES:
            if document in credited[wire.label] or not (
                match := _WIRE_ATTRIBUTION[wire.label].search(document.text)
            ):
                continue
            target = next((item for item in credited[wire.label] if share_entities(document, item)), None)
            if target is not None:
                add(document, target, match.group(), wire.label)
    return citations, [pair for pair in dict.fromkeys(unrelated) if pair not in citations]


def _reachable(edges: dict[str, list[str]], start: str) -> set[str]:
    seen: set[str] = set()
    queue = list(edges.get(start, ()))
    while queue:
        node = queue.pop()
        if node not in seen:
            seen.add(node)
            queue.extend(edges.get(node, ()))
    return seen


def _split_conflicts(links: list[_Link], posts: dict[str, set[str]]) -> tuple[list[_Link], list[list[str]]]:
    linked = sorted({item for link in links for item in (link.left, link.right)})
    conflicts = []
    for members in _group(linked, links).values():
        claimed = [posts[item] for item in members if posts.get(item)]
        if len(claimed) > 1 and not set.intersection(*claimed):
            conflicts.append(members)
    dropped = {item for members in conflicts for item in members}
    return [link for link in links if link.left not in dropped], conflicts


def _handle_links(
    ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]
) -> tuple[list[_Link], list[tuple[str, list[str]]]]:
    links: list[_Link] = []
    conflicts: list[tuple[str, list[str]]] = []
    holders: dict[str, dict[str, OriginEvidence]] = defaultdict(dict)
    posts: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for document in ordered:
        for item in evidence[document.document_id]:
            if item.handle_key:
                holders[item.handle_key].setdefault(document.document_id, item)
                if item.link_key.startswith("post:"):
                    posts[item.handle_key][document.document_id].add(item.link_key)
    for key in sorted(holders):
        candidates = []
        for left, right in combinations([item for item in ordered if item.document_id in holders[key]], 2):
            if posts[key][left.document_id] and posts[key][right.document_id]:
                continue
            if left.published.within(right.published, HANDLE_WINDOW) is False or not share_entities(left, right):
                continue
            item = holders[key][left.document_id]
            candidates.append(_Link(left.document_id, right.document_id, item.signal_kind, item.origin_label))
        kept, split = _split_conflicts(candidates, posts[key])
        links.extend(kept)
        conflicts.extend((f"@{key.split(':', 2)[2]}", members) for members in split)
    return links, conflicts


def _quote_links(
    ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]
) -> tuple[list[_Link], list[tuple[str, list[str]]]]:
    links: list[_Link] = []
    conflicts: list[tuple[str, list[str]]] = []
    quoted = {document.document_id: quoted_posts(document) for document in ordered}
    candidates: dict[tuple[str, str], list[_Link]] = defaultdict(list)
    for left, right in combinations([document.document_id for document in ordered], 2):
        for name, key in sorted(
            {(one.platform.name, one.platform.key) for one in quoted[left] for two in quoted[right] if one.echoes(two)}
        ):
            detail = f"{_QUOTED_FROM}{name} post"
            candidates[(name, key)].append(_Link(left, right, "single_social_origin", detail))
    for (name, key), found in sorted(candidates.items()):
        posts = {
            document_id: {item.link_key for item in items if item.link_key.startswith(f"post:{key}:")}
            for document_id, items in evidence.items()
        }
        kept, split = _split_conflicts(found, posts)
        links.extend(kept)
        conflicts.extend((f"the same quoted {name} words", members) for members in split)
    return links, conflicts


def _shared_origin_links(ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]) -> list[_Link]:
    links: list[_Link] = []
    holders: dict[str, list[tuple[CoverageDocument, OriginEvidence]]] = defaultdict(list)
    for document in ordered:
        for item in evidence[document.document_id]:
            if not item.link_key.startswith(("handle:", "quote:")):
                holders[item.link_key].append((document, item))
    several = {
        document.document_id: frozenset(item.link_key for item in evidence[document.document_id] if item.one_of_several)
        for document in ordered
    }
    for key in sorted(holders):
        for (left, item), (right, _) in combinations(holders[key], 2):
            if several[left.document_id] != several[right.document_id] and key in (
                several[left.document_id] | several[right.document_id]
            ):
                continue
            if not item.needs_shared_entities or share_entities(left, right):
                links.append(_Link(left.document_id, right.document_id, item.signal_kind, item.origin_label))
    return links


def _group(ids: list[str], links: list[_Link]) -> dict[str, list[str]]:
    parent = {item: item for item in ids}

    def find(item: str) -> str:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    for link in links:
        left, right = find(link.left), find(link.right)
        if left != right:
            parent[max(left, right)] = min(left, right)
    groups: dict[str, list[str]] = defaultdict(list)
    for item in ids:
        groups[find(item)].append(item)
    return groups


@dataclass(frozen=True)
class _Stream:
    root: str
    members: list[str]


def _streams(
    ids: list[str], equivalent: list[_Link], edges: dict[str, list[str]], reach: dict[str, set[str]]
) -> list[_Stream]:
    rank = {item: index for index, item in enumerate(ids)}
    joined = list(equivalent)
    while True:
        groups = _group(ids, joined)
        group_of = {item: key for key, members in groups.items() for item in members}
        roots = {
            key: next(
                item
                for item in members
                if all(group_of[target] != key or item in reach[target] for target in edges.get(item, ()))
            )
            for key, members in groups.items()
        }
        upstream = {
            key: sorted({group_of[target] for target in edges.get(root, ())} - {key}) for key, root in roots.items()
        }
        above = {key: _reachable(upstream, key) for key in groups}
        loops = [
            _Link(left, right, "circular_reference", "")
            for left in above
            for right in sorted(above[left])
            if left != right and left in above[right]
        ]
        if not loops:
            break
        joined.extend(loops)

    gathered: dict[str, list[str]] = defaultdict(list)
    for item in ids:
        key = group_of[item]
        origins = [other for other in above[key] if not upstream[other]] or [key]
        gathered[min(origins, key=lambda other: rank[roots[other]])].append(item)
    return [_Stream(roots[key], members) for key, members in gathered.items()]


def _headlines(page: CoverageDocument) -> set[str]:
    title = page.title or ""
    shown = [title, *(title.rpartition(mark)[0] for mark in (" - ", " | ", " – ", " — "))]
    found = {" ".join(word.value for word in split_words(item)) for item in shown}
    return {item for item in found if len(item.split()) >= MIN_HEADLINE_WORDS}


def _shown_headline(capture: CoverageDocument, page: CoverageDocument) -> str | None:
    wanted = _headlines(page)
    lines = [*capture.text.split("\n\n"), *capture.text.split("\n")]
    shown = next((item for item in lines if " ".join(word.value for word in split_words(item)) in wanted), None)
    if shown is None:
        return None
    rest = len(capture.fingerprint.words) - len(split_words(shown))
    alike = containment(capture.fingerprint.shingles, page.fingerprint.shingles)
    return shown if rest <= MAX_CAPTION_WORDS or alike >= MIN_CAPTURE_CONTAINMENT else None


@dataclass(frozen=True)
class _Capture:
    capture: CoverageDocument
    page: CoverageDocument
    headline: str
    joined: bool


def _shares_body(capture: CoverageDocument, page: CoverageDocument, headline: str) -> bool:
    title = Fingerprint(headline).shingles
    body = capture.fingerprint.shingles - title
    shared = body & page.fingerprint.shingles
    return len(shared) >= MIN_CAPTURE_RUNS and len(shared) >= MIN_CAPTURE_CONTAINMENT * len(body)


def _captured_pages(ordered: list[CoverageDocument]) -> list[_Capture]:
    found = []
    for capture in ordered:
        if capture.host is not None:
            continue
        shown = [
            (page, headline)
            for page in ordered
            if page.host is not None and (headline := _shown_headline(capture, page)) is not None
        ]
        same_text = [page for page, headline in shown if _shares_body(capture, page, headline)]
        newest = [page for page, _ in shown if page.published.moment is not None][-1:]
        anchors = same_text or newest
        for page, headline in shown:
            near = not anchors or any(
                page is anchor or page.published.within(anchor.published, CAPTURE_WINDOW) is not False for anchor in anchors
            )
            found.append(_Capture(capture, page, headline, near))
    return found


def _outside_origins(document: CoverageDocument, evidence: list[OriginEvidence]) -> set[str]:
    own = publisher_domain(document.host)
    names = {_origin_key(item) for item in (document.site_name, document.source_label, document.host) if item}
    domains = {wire.label: wire.domains for wire in WIRE_SERVICES}
    found = set()
    for item in evidence:
        if item.signal_kind == "wire_credit":
            outside = not _on_domain(document.host, domains[item.origin_label])
        elif item.signal_kind == "syndication_notice":
            linked = item.link_key.startswith("page:")
            outside = publisher_domain(item.origin_label) != own if linked else item.link_key not in names
        else:
            outside = item.signal_kind == "press_release_origin" and item.link_key.startswith("origin:")
        if outside:
            found.add(item.link_key)
    return found


def _publisher_links(ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]) -> list[_Link]:
    origins = {item.document_id: _outside_origins(item, evidence[item.document_id]) for item in ordered}
    return [
        _Link(left.document_id, right.document_id, "same_publisher", f"the publisher {domain}")
        for left, right in combinations(ordered, 2)
        if origins[left.document_id] == origins[right.document_id] and (domain := shared_publisher(left, right)) is not None
    ]


def _reasons(members: list[str], links: list[_Link], receipts: list[OverlapReceipt]) -> list[str]:
    reasons = [
        f"{item.match_kind}: {item.target_doc_id} repeats text found in {item.source_doc_id} "
        f"(containment {item.containment_ratio:.2f}, Jaccard {item.shingle_jaccard:.2f})."
        for item in receipts
        if item.match_kind in JOINING_KINDS
    ]
    shared: dict[tuple[str, str], set[str]] = defaultdict(set)
    for link in links:
        if link.kind not in JOINING_KINDS:
            shared[(link.kind, link.detail)].update((link.left, link.right))
    for (kind, detail), holders in sorted(shared.items()):
        listed = ", ".join(item for item in members if item in holders)
        reasons.append(f"{kind}: {listed} are linked by {detail}.")
    return reasons


def _origin_label(
    root: CoverageDocument, members: list[str], evidence: dict[str, list[OriginEvidence]], links: list[_Link]
) -> str:
    priority = ("wire_credit", "press_release_origin", "syndication_notice", "single_social_origin")
    counts: Counter[tuple[int, str]] = Counter()
    for member in members:
        counts.update({(priority.index(item.signal_kind), item.origin_label) for item in evidence[member]})
    own = {(priority.index(item.signal_kind), item.origin_label) for item in evidence[root.document_id]}
    social = priority.index("single_social_origin")
    joined_by_post = {
        link.detail.removeprefix(_QUOTED_FROM) for link in links if link.kind == "single_social_origin"
    }
    eligible = [
        entry
        for entry, count in counts.items()
        if (entry[1] in joined_by_post if entry[0] == social else count >= 2 or entry in own)
    ]
    if not eligible:
        return root.outlet
    return min(eligible, key=lambda entry: (-counts[entry], entry))[1]


def _stream_warnings(
    ordered: list[CoverageDocument],
    evidence: dict[str, list[OriginEvidence]],
    stream_of: dict[str, str],
    cross: list[OverlapReceipt],
    citations: Iterable[tuple[str, str]],
    unrelated: Iterable[tuple[str, str]],
    conflicts: Iterable[tuple[str, list[str]]],
    captures: Iterable[_Capture],
) -> tuple[list[str], bool]:
    warnings: list[str] = []
    too_high = bool(cross)
    undated = [item.document_id for item in ordered if item.published.moment is None]
    if undated and len(ordered) > 1:
        warnings.append(
            f"No usable publication date for {', '.join(undated)}. Their place in time is unknown, so the article "
            "shown as the origin of a stream may not be the first one published."
        )
    vague = [item.document_id for item in ordered if item.published.moment is not None and not item.published.precise]
    if vague and len(ordered) > 1:
        warnings.append(
            f"The publication date has no time or no time zone for {', '.join(vague)}. Order within a day is uncertain."
        )

    wire_streams: dict[str, set[str]] = defaultdict(set)
    outside: dict[str, set[str]] = defaultdict(set)
    known = {key for item in ordered for key in item.page_urls}
    for document in ordered:
        stream = stream_of[document.document_id]
        for item in evidence[document.document_id]:
            if item.link_key.startswith("origin:"):
                wire_streams[item.origin_label].add(stream)
        for wire in WIRE_SERVICES:
            if _WIRE_ATTRIBUTION[wire.label].search(document.text):
                wire_streams[wire.label].add(stream)
        for url in document.links:
            key = url_key(url)
            if key is not None and key not in known:
                outside[key].add(document.document_id)
    for label, streams in sorted(wire_streams.items()):
        if len(streams) > 1:
            too_high = True
            warnings.append(
                f"{label} is credited or cited in {len(streams)} separate streams. The articles do not show enough "
                "in common to group them, so the stream count may be too high."
            )
    for key, holders in sorted(outside.items()):
        if len({stream_of[item] for item in holders}) > 1:
            warnings.append(
                f"{', '.join(sorted(holders))} link to the same page, which was not analyzed: {key[:MAX_RECEIPT_CHARS]}"
            )
    elsewhere: dict[str, list[str]] = defaultdict(list)
    for source, target in sorted(citations):
        if stream_of[source] != stream_of[target]:
            elsewhere[source].append(target)
    for source, targets in elsewhere.items():
        warnings.append(
            f"{source} also cites {', '.join(targets)}, counted in another stream. An article that cites several "
            "separate sources is placed in one stream and does not join the others."
        )
    for source, target in sorted(unrelated):
        if stream_of[source] != stream_of[target]:
            warnings.append(
                f"{source} links to {target}, but the two share few names or words, so the link was not counted as "
                "a dependency."
            )
    for origin, members in conflicts:
        if len({stream_of[item] for item in members}) > 1:
            warnings.append(
                f"{', '.join(sorted(members))} mention {origin} but link to different posts, so it is unclear which "
                "post each one relies on. They were not grouped by it."
            )
    shown_on: dict[str, list[str]] = defaultdict(list)
    for item in captures:
        if item.joined:
            shown_on[item.capture.document_id].append(item.page.document_id)
        elif stream_of[item.capture.document_id] != stream_of[item.page.document_id]:
            too_high = True
            warnings.append(
                f"{item.capture.document_id} shows a headline that {item.page.document_id} also has, but that page was "
                f"published more than {CAPTURE_WINDOW.days} days apart from the closest match, so it was not joined. If it is "
                "the page shown, do not read it as independent support."
            )
    for capture_id, pages in shown_on.items():
        if len(pages) > 1:
            warnings.append(
                f"{capture_id} shows a headline found on more than one page: {', '.join(pages)}. It is unclear which page "
                "it came from, so all of them were counted as one stream. The stream count may be too low."
            )
    divided: dict[str, set[str]] = defaultdict(set)
    for left, right in combinations(ordered, 2):
        if stream_of[left.document_id] != stream_of[right.document_id] and (domain := shared_publisher(left, right)):
            divided[domain].update((left.document_id, right.document_id))
    for domain, holders in sorted(divided.items()):
        warnings.append(
            f"{', '.join(sorted(holders))} come from one publisher ({domain}) but are counted in more than one stream, "
            "because they do not credit the same outside source, or only some of them credit one."
        )
    for item in cross:
        warnings.append(
            f"{item.source_doc_id} and {item.target_doc_id} share a passage but were kept as separate streams. "
            "They may rely on the same statement or source."
        )
    return warnings, too_high


def build_origin_graph(documents: Iterable[CoverageDocument], receipts: list[OverlapReceipt]) -> OriginGraph:
    ordered = sorted(documents, key=lambda item: item.order_key)
    by_id = {item.document_id: item for item in ordered}
    rank = {item.document_id: index for index, item in enumerate(ordered)}
    evidence = {item.document_id: detect_origins(item) for item in ordered}
    receipts = sorted(receipts, key=lambda item: (rank[item.source_doc_id], rank[item.target_doc_id]))

    links = [
        _Link(item.source_doc_id, item.target_doc_id, item.match_kind, "")
        for item in receipts
        if item.match_kind in JOINING_KINDS
    ]
    captures = _captured_pages(ordered)
    joined_captures = [item for item in captures if item.joined]
    for item in joined_captures:
        detail = f"a headline from {item.page.host}, shown in text that Lumen did not read from a web address"
        links.append(_Link(item.capture.document_id, item.page.document_id, "captured_page", detail))
    links.extend(_shared_origin_links(ordered, evidence))
    publisher_links = _publisher_links(ordered, evidence)
    links.extend(publisher_links)
    conflicts: list[tuple[str, list[str]]] = []
    for found, unclear in (_handle_links(ordered, evidence), _quote_links(ordered, evidence)):
        links.extend(found)
        conflicts.extend(unclear)

    signals: set[tuple[str, SignalKind, str, str, str | None]] = {
        (document_id, item.signal_kind, item.matched_text, item.origin_label, None)
        for document_id, items in evidence.items()
        for item in items
    }
    first_from_publisher: dict[str, _Link] = {}
    for link in publisher_links:
        first_from_publisher.setdefault(link.right, link)
    for link in first_from_publisher.values():
        address = _receipt(by_id[link.right], by_id[link.right].final_url or "")
        signals.add((link.right, "same_publisher", address, link.detail.removeprefix("the publisher "), link.left))
    for item in joined_captures:
        shown = _receipt(item.capture, item.headline)
        signals.add((item.capture.document_id, "captured_page", shown, item.page.outlet, item.page.document_id))
    for earlier, later in combinations(ordered, 2):
        same_page = sorted(earlier.page_urls.keys() & later.page_urls.keys())
        if same_page:
            address = later.page_urls[same_page[0]]
            url = _receipt(later, address)
            label = url_host(address) or earlier.outlet
            links.append(_Link(earlier.document_id, later.document_id, "syndication_notice", f"the same page address ({label})"))
            signals.discard((later.document_id, "syndication_notice", url, label, None))
            signals.add((later.document_id, "syndication_notice", url, label, earlier.document_id))
        bylines = _byline(earlier)
        shared = sorted(bylines.keys() & _byline(later).keys())
        if shared and earlier.published.within(later.published, BYLINE_WINDOW) and share_entities(earlier, later):
            name = bylines[shared[0]]
            links.append(_Link(earlier.document_id, later.document_id, "shared_byline_dateline", f"the byline {name}"))
            signals.add((earlier.document_id, "shared_byline_dateline", _receipt(earlier, name), name, later.document_id))
            signals.add((later.document_id, "shared_byline_dateline", _receipt(later, name), name, earlier.document_id))

    citations, unrelated = _find_citations(ordered, evidence)
    cited_links: list[_Link] = []
    edges: dict[str, list[str]] = defaultdict(list)
    for (source, target), item in citations.items():
        edges[source].append(target)
        cited_links.append(_Link(source, target, "citation_link", f"a citation of {item.origin_label}"))
        signals.add((source, "citation_link", item.matched_text, item.origin_label, target))
    reach = {document_id: _reachable(edges, document_id) for document_id in by_id}
    for (source, target), item in citations.items():
        if source in reach[target]:
            links.append(_Link(source, target, "circular_reference", "citations that lead back to each other"))
            signals.add((source, "circular_reference", item.matched_text, item.origin_label, target))

    clusters: list[CoverageCluster] = []
    stream_of: dict[str, str] = {}
    reasoned = [*links, *cited_links]
    for stream in _streams([item.document_id for item in ordered], links, edges, reach):
        members, root = stream.members, by_id[stream.root]
        inside = set(members)
        own_links = [item for item in reasoned if item.left in inside and item.right in inside]
        own_receipts = [item for item in receipts if item.source_doc_id in inside and item.target_doc_id in inside]
        cluster_id = "stream-" + sha256("\n".join(sorted(members)).encode("utf-8")).hexdigest()[:12]
        stream_of.update(dict.fromkeys(members, cluster_id))
        clusters.append(
            CoverageCluster(
                cluster_id=cluster_id,
                root_document_id=root.document_id,
                root_origin_label=_origin_label(root, members, evidence, own_links),
                wire_services=sorted(
                    {item.origin_label for member in members for item in evidence[member] if item.signal_kind == "wire_credit"}
                ),
                member_document_ids=members,
                dependency_reasons=_reasons(members, own_links, own_receipts),
                overlap_receipts=own_receipts,
            )
        )
    cross = [item for item in receipts if stream_of[item.source_doc_id] != stream_of[item.target_doc_id]]
    warnings, may_be_too_high = _stream_warnings(
        ordered, evidence, stream_of, cross, citations, unrelated, conflicts, captures
    )
    return OriginGraph(
        clusters=clusters,
        signals=[
            DependencySignal(
                document_id=document_id, signal_kind=kind, matched_text=text, origin_label=label, target_document_id=target
            )
            for document_id, kind, text, label, target in sorted(
                signals, key=lambda item: (rank[item[0]], item[1], item[3], item[2], item[4] or "")
            )
        ],
        cross_stream_overlaps=cross,
        warnings=warnings,
        may_be_too_high=may_be_too_high,
    )
