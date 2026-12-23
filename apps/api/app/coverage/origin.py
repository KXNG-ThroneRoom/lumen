from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from itertools import combinations

from .documents import CoverageDocument, share_entities, url_host, url_key
from .types import MAX_EXCERPT_CHARS, CoverageCluster, DependencySignal, OverlapReceipt, SignalKind

BYLINE_WINDOW = timedelta(hours=48)
HANDLE_WINDOW = timedelta(hours=72)
COPY_KINDS = frozenset({"exact_copy", "near_duplicate", "trimmed_reprint"})
CREDIT_EDGE_CHARS = 300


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

_X_POST = re.compile(
    r"(?:https?://)?(?<![\w.-])(?:(?:www|mobile|m)\.)?(?:x|twitter)\.com/(\w{1,15})/(?:web/)?status(?:es)?/(\d+)", re.I
)
_TRUTH_POST = re.compile(
    r"(?:https?://)?(?<![\w.-])(?:www\.)?truthsocial\.com/@(\w{1,30})/(?:posts/)?(\d+)", re.I
)
_POST_PLATFORMS = (("x", "X", _X_POST), ("truthsocial", "Truth Social", _TRUTH_POST))
_POSTING = r"(?:post(?:s|ed|ing)?|wrote|writing|said|says|messages?|statement|shared|announced)"


def _post_cue(platform: str) -> str:
    return (
        rf"\b{_POSTING}\b[^\n]{{0,60}}?\b(?:on|to|via)\s+(?:{platform})\b"
        rf"|\b(?:[Oo]n|[Vv]ia)\s+(?:{platform})\b[^\n]{{0,60}}?\b{_POSTING}\b"
        rf"|\b(?:{platform})\s+(?:posts?|messages?|statement)\b"
    )


_TRUTH_CUE = re.compile(_post_cue(r"Truth\s+Social"))
_X_CUE = re.compile(_post_cue("X|Twitter") + r"|\b[Tt]weet(?:ed|s)?\b")
_PROMOTION = re.compile(r"\bfollow(?:ing)?\b", re.I)
_HANDLE = re.compile(r"(?<![\w@./])@(\w{2,30})\b(?!\.\w)")
_SENTENCE = re.compile(r"[^\n.!?]+(?:[.!?](?!\s|$)[^\n.!?]*)*[.!?]?")
_GENERIC_BYLINE = re.compile(r"\b(?:staff|editors?|editorial|admin|newsroom|desk|team|reporters?|correspondents?|news)\b", re.I)


@dataclass(frozen=True)
class OriginEvidence:
    signal_kind: SignalKind
    matched_text: str
    origin_label: str
    link_key: str
    needs_shared_entities: bool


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


def _clip(text: str) -> str:
    return text.strip()[:MAX_EXCERPT_CHARS].strip()


def _origin_key(label: str) -> str:
    return "origin:" + re.sub(r"^the\s+", "", " ".join(label.casefold().split()))


def _on_domain(host: str | None, domains: Iterable[str]) -> bool:
    return host is not None and any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _wire_patterns(wire: WireService) -> tuple[re.Pattern[str], ...]:
    return (
        re.compile(rf"^[^\w\n]*[A-Z][^\n(]{{1,80}}\((?:{wire.codes})\)[ \t]*(?:[—–―-]+)", re.M),
        re.compile(
            rf"^[^\w\n]*(?:(?:by|source|credit|from|via)\b[^\n.!?]{{0,80}}?)?\b(?:the\s+)?(?:{wire.name})"
            r"(?:\s+(?:writers?|staff|reporters?))?[^\w\n]*$",
            re.M | re.I,
        ),
        re.compile(rf"^[^\w\n]*(?:©|\(c\)|copyright)[^\n]{{0,40}}?\b(?:{wire.name})\b[^\n]{{0,100}}$", re.M | re.I),
    )


_WIRE_PATTERNS = {wire.label: _wire_patterns(wire) for wire in WIRE_SERVICES}
_WIRE_PARENTHETICAL = {
    wire.label: re.compile(rf"(?<!Press )(?<!Presse )\((?:{wire.codes})\)") for wire in WIRE_SERVICES
}
_VIA_STORYFUL = re.compile(r"\bvia\s+Storyful\b", re.I)


def _attribution(name: str) -> re.Pattern[str]:
    return re.compile(
        rf"\b(?i:according\s+to|reported\s+by|told|citing|cited\s+by|quoted\s+by)\s+(?:[Tt]he\s+)?(?:{name})(?!\w)"
        rf"|(?<!\w)(?:{name})\s+(?:first\s+|has\s+|had\s+)?(?:reported|reports|contributed)\b"
    )


_WIRE_ATTRIBUTION = {
    wire.label: _attribution(wire.name if wire.label == "Bloomberg News" else f"{wire.name}|{wire.codes}")
    for wire in WIRE_SERVICES
}


def _wire_credit(document: CoverageDocument, wire: WireService) -> str | None:
    if _on_domain(document.host, wire.domains):
        return document.final_url
    exact = re.compile(rf"(?:the\s+)?(?:{wire.name}|{wire.codes})(?:\s+news)?", re.I)
    for field in (*document.authors, document.site_name, document.source_label):
        if field and exact.fullmatch(field.strip()):
            return field
    for pattern in _WIRE_PATTERNS[wire.label]:
        if match := pattern.search(document.text):
            return match.group()
    for match in _WIRE_PARENTHETICAL[wire.label].finditer(document.text):
        if match.start() <= CREDIT_EDGE_CHARS or match.end() >= len(document.text) - CREDIT_EDGE_CHARS:
            return match.group()
    if wire.label == "Storyful" and (match := _VIA_STORYFUL.search(document.text)):
        return match.group()
    return None


def _press_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found = []
    for label, pattern, host in PRESS_SERVICES:
        receipt = document.final_url if _on_domain(document.host, (host,)) else None
        if receipt is None and (match := pattern.search(document.text)):
            receipt = match.group()
        if receipt:
            found.append(OriginEvidence("press_release_origin", _clip(receipt), label, _origin_key(label), True))
    for url in document.links:
        host = url_host(url)
        key = url_key(url)
        if host is None or key is None or key in document.page_urls:
            continue
        service = next((label for domain, label in _PRESS_HOSTS.items() if _on_domain(host, (domain,))), None)
        if service or _PRESS_PATH.search(url):
            found.append(OriginEvidence("press_release_origin", _clip(url), service or host, f"page:{key}", False))
    return found


def _social_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found = []
    linked: set[str] = set()
    searched = "\n".join((document.text, *document.links))
    for platform, name, pattern in _POST_PLATFORMS:
        for match in pattern.finditer(searched):
            handle = match.group(1).lower()
            linked.add(f"{platform}:{handle}")
            label = f"{name} post {match.group(2)}" if handle == "i" else f"@{handle}"
            key = f"post:{platform}:{match.group(2)}"
            found.append(OriginEvidence("single_social_origin", _clip(match.group()), label, key, False))
    for sentence in _SENTENCE.finditer(document.text):
        passage = sentence.group()
        platform = "truthsocial" if _TRUTH_CUE.search(passage) else "x" if _X_CUE.search(passage) else None
        if platform is None or _PROMOTION.search(passage):
            continue
        for match in _HANDLE.finditer(passage):
            handle = match.group(1).lower()
            if f"{platform}:{handle}" in linked:
                continue
            start = max(0, min(match.start(), len(passage) - MAX_EXCERPT_CHARS))
            receipt = _clip(passage if len(passage) <= MAX_EXCERPT_CHARS else passage[start:])
            found.append(
                OriginEvidence("single_social_origin", receipt, f"@{handle}", f"handle:{platform}:{handle}", True)
            )
    return found


def detect_origins(document: CoverageDocument) -> list[OriginEvidence]:
    found: list[OriginEvidence] = []
    for wire in WIRE_SERVICES:
        if receipt := _wire_credit(document, wire):
            found.append(OriginEvidence("wire_credit", _clip(receipt), wire.label, _origin_key(wire.label), True))
    for match in _SYNDICATION.finditer(document.text):
        label = re.sub(r"^the\s+", "", " ".join(match["label"].split()), flags=re.I)
        found.append(OriginEvidence("syndication_notice", _clip(match.group()), label, _origin_key(label), True))
    canonical_host = url_host(document.canonical_url)
    canonical_key = url_key(document.canonical_url)
    if canonical_key and canonical_host and document.host and canonical_host != document.host:
        receipt = _clip(document.canonical_url or "")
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
) -> dict[tuple[str, str], Citation]:
    citations: dict[tuple[str, str], Citation] = {}
    pages: dict[str, CoverageDocument] = {}
    credited: dict[str, list[CoverageDocument]] = defaultdict(list)
    for document in ordered:
        for key in document.page_urls:
            pages.setdefault(key, document)
        for item in evidence[document.document_id]:
            if item.signal_kind == "wire_credit":
                credited[item.origin_label].append(document)

    def add(source: CoverageDocument, target: CoverageDocument, receipt: str, label: str) -> None:
        pair = (source.document_id, target.document_id)
        if pair[0] != pair[1]:
            citations.setdefault(pair, Citation(*pair, _clip(receipt), label))

    for document in ordered:
        for url in document.links:
            key = url_key(url)
            if key in pages and key not in document.page_urls:
                add(document, pages[key], url, pages[key].outlet)
        for item in evidence[document.document_id]:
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
    return citations


def _reachable(edges: dict[str, list[str]], start: str) -> set[str]:
    seen: set[str] = set()
    queue = list(edges.get(start, ()))
    while queue:
        node = queue.pop()
        if node not in seen:
            seen.add(node)
            queue.extend(edges.get(node, ()))
    return seen


def _shared_origin_links(
    ordered: list[CoverageDocument], evidence: dict[str, list[OriginEvidence]]
) -> list[_Link]:
    links: list[_Link] = []
    holders: dict[str, list[tuple[CoverageDocument, OriginEvidence]]] = defaultdict(list)
    posts: dict[str, set[str]] = defaultdict(set)
    for document in ordered:
        for item in evidence[document.document_id]:
            holders[item.link_key].append((document, item))
            if item.link_key.startswith("post:"):
                platform = item.link_key.split(":")[1]
                posts[f"handle:{platform}:{item.origin_label.removeprefix('@')}"].add(document.document_id)
    by_id = {document.document_id: document for document in ordered}
    for key in sorted(holders):
        members = holders[key]
        for (left, item), (right, _) in combinations(members, 2):
            if item.needs_shared_entities and not share_entities(left, right):
                continue
            if key.startswith("handle:") and left.published.within(right.published, HANDLE_WINDOW) is False:
                continue
            links.append(_Link(left.document_id, right.document_id, item.signal_kind, item.origin_label))
        for post_holder in sorted(posts.get(key, ())):
            origin = by_id[post_holder]
            for document, item in members:
                recent = document.published.within(origin.published, HANDLE_WINDOW) is not False
                if document is not origin and recent and share_entities(document, origin):
                    links.append(_Link(origin.document_id, document.document_id, item.signal_kind, item.origin_label))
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


def _reasons(members: list[str], links: list[_Link], receipts: list[OverlapReceipt]) -> list[str]:
    reasons = [
        f"{item.match_kind}: {item.target_doc_id} repeats text found in {item.source_doc_id} "
        f"(containment {item.containment_ratio:.2f}, Jaccard {item.shingle_jaccard:.2f})."
        for item in receipts
        if item.match_kind in COPY_KINDS
    ]
    shared: dict[tuple[str, str], set[str]] = defaultdict(set)
    for link in links:
        if link.kind not in COPY_KINDS:
            shared[(link.kind, link.detail)].update((link.left, link.right))
    for (kind, detail), holders in sorted(shared.items()):
        listed = ", ".join(item for item in members if item in holders)
        reasons.append(f"{kind}: {listed} are linked by {detail}.")
    return reasons


def _origin_label(root: CoverageDocument, members: list[str], evidence: dict[str, list[OriginEvidence]]) -> str:
    priority = ("wire_credit", "press_release_origin", "syndication_notice", "single_social_origin")
    counts: Counter[tuple[int, str]] = Counter()
    for member in members:
        counts.update({(priority.index(item.signal_kind), item.origin_label) for item in evidence[member]})
    own = {(priority.index(item.signal_kind), item.origin_label) for item in evidence[root.document_id]}
    eligible = [entry for entry, count in counts.items() if count >= 2 or entry in own]
    if not eligible:
        return root.outlet
    return min(eligible, key=lambda entry: (-counts[entry], entry))[1]


def _stream_warnings(
    ordered: list[CoverageDocument],
    evidence: dict[str, list[OriginEvidence]],
    stream_of: dict[str, str],
    cross: list[OverlapReceipt],
) -> list[str]:
    warnings: list[str] = []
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
            warnings.append(
                f"{label} is credited or cited in {len(streams)} separate streams. The articles do not show enough "
                "in common to group them, so the stream count may be too high."
            )
    for key, holders in sorted(outside.items()):
        if len({stream_of[item] for item in holders}) > 1:
            warnings.append(
                f"{', '.join(sorted(holders))} link to the same page, which was not analyzed: {key[:MAX_EXCERPT_CHARS]}"
            )
    for item in cross:
        warnings.append(
            f"{item.source_doc_id} and {item.target_doc_id} share a passage but were kept as separate streams. "
            "They may rely on the same statement or source."
        )
    return warnings


def build_origin_graph(documents: Iterable[CoverageDocument], receipts: list[OverlapReceipt]) -> OriginGraph:
    ordered = sorted(documents, key=lambda item: item.order_key)
    by_id = {item.document_id: item for item in ordered}
    rank = {item.document_id: index for index, item in enumerate(ordered)}
    evidence = {item.document_id: detect_origins(item) for item in ordered}
    receipts = sorted(receipts, key=lambda item: (rank[item.source_doc_id], rank[item.target_doc_id]))

    links = [
        _Link(item.source_doc_id, item.target_doc_id, item.match_kind, "")
        for item in receipts
        if item.match_kind in COPY_KINDS
    ]
    links.extend(_shared_origin_links(ordered, evidence))

    signals: set[tuple[str, SignalKind, str, str, str | None]] = {
        (document_id, item.signal_kind, item.matched_text, item.origin_label, None)
        for document_id, items in evidence.items()
        for item in items
    }
    for earlier, later in combinations(ordered, 2):
        same_page = sorted(earlier.page_urls.keys() & later.page_urls.keys())
        if same_page:
            url = _clip(later.page_urls[same_page[0]])
            label = url_host(url) or earlier.outlet
            links.append(_Link(earlier.document_id, later.document_id, "syndication_notice", f"the same page address ({label})"))
            signals.discard((later.document_id, "syndication_notice", url, label, None))
            signals.add((later.document_id, "syndication_notice", url, label, earlier.document_id))
        bylines = _byline(earlier)
        shared = sorted(bylines.keys() & _byline(later).keys())
        if shared and earlier.published.within(later.published, BYLINE_WINDOW) and share_entities(earlier, later):
            name = bylines[shared[0]]
            links.append(_Link(earlier.document_id, later.document_id, "shared_byline_dateline", f"the byline {name}"))
            signals.add((earlier.document_id, "shared_byline_dateline", _clip(name), name, later.document_id))
            signals.add((later.document_id, "shared_byline_dateline", _clip(name), name, earlier.document_id))

    citations = _find_citations(ordered, evidence)
    edges: dict[str, list[str]] = defaultdict(list)
    for (source, target), item in citations.items():
        edges[source].append(target)
        links.append(_Link(source, target, "citation_link", f"a citation of {item.origin_label}"))
        signals.add((source, "citation_link", item.matched_text, item.origin_label, target))
    reach = {document_id: _reachable(edges, document_id) for document_id in by_id}
    for (source, target), item in citations.items():
        if source in reach[target]:
            links.append(_Link(source, target, "circular_reference", "citations that lead back to each other"))
            signals.add((source, "circular_reference", item.matched_text, item.origin_label, target))

    clusters: list[CoverageCluster] = []
    stream_of: dict[str, str] = {}
    for members in _group([item.document_id for item in ordered], links).values():
        inside = set(members)
        own_links = [item for item in links if item.left in inside]
        own_receipts = [item for item in receipts if item.source_doc_id in inside and item.target_doc_id in inside]
        primary = [
            item for item in members if all(item in reach[target] for target in edges.get(item, ()))
        ]
        root = by_id[(primary or members)[0]]
        cluster_id = "stream-" + sha256("\n".join(sorted(members)).encode("utf-8")).hexdigest()[:12]
        stream_of.update(dict.fromkeys(members, cluster_id))
        clusters.append(
            CoverageCluster(
                cluster_id=cluster_id,
                root_document_id=root.document_id,
                root_origin_label=_origin_label(root, members, evidence),
                member_document_ids=members,
                dependency_reasons=_reasons(members, own_links, own_receipts),
                overlap_receipts=own_receipts,
            )
        )
    cross = [item for item in receipts if stream_of[item.source_doc_id] != stream_of[item.target_doc_id]]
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
        warnings=_stream_warnings(ordered, evidence, stream_of, cross),
    )
