from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from ..coverage.documents import CoverageDocument, url_host
from ..coverage.origin import WIRE_SERVICES, detect_origins
from ..coverage.types import DependencySignal
from ..screenshots import PROVENANCE_LABEL
from ..storage import StoredDocument
from .types import SourceProximity

HOP_DISTANCE: dict[SourceProximity, int] = {
    SourceProximity.PRIMARY_DOCUMENT: 0,
    SourceProximity.OFFICIAL_STATEMENT: 1,
    SourceProximity.DIRECT_REPORTING: 1,
    SourceProximity.WIRE_COPY: 2,
    SourceProximity.SECONDHAND: 2,
    SourceProximity.SOCIAL_POST: 2,
    SourceProximity.UNKNOWN: 3,
}
HEADING_CHARS = 1500

_SOCIAL_HOSTS = (
    "x.com", "twitter.com", "truthsocial.com", "bsky.app", "threads.net", "threads.com", "mastodon.social",
    "instagram.com", "facebook.com", "tiktok.com", "reddit.com", "t.me",
)
_RECORD_HOSTS = (
    "courtlistener.com", "supremecourt.gov", "uscourts.gov", "congress.gov", "govinfo.gov", "federalregister.gov",
    "ecfr.gov", "legislation.gov.uk", "eur-lex.europa.eu", "data.gov", "data.census.gov", "data.gov.uk",
    "caselaw.nationalarchives.gov.uk",
)
_FILING_ADDRESS = re.compile(r"^https?://(?:[\w-]+\.)*sec\.gov/(?:archives/edgar|cgi-bin/browse-edgar|ix\?doc=)", re.I)
_RELEASE_HOSTS = ("prnewswire.com", "businesswire.com", "globenewswire.com")
_RELEASE_PATH = re.compile(r"/(?:press|news|media)[-_.]?(?:releases?|room|statements?)(?:[/._-]|$)", re.I)
_GOVERNMENT_HOST = re.compile(r"(?:^|\.)(?:gov|mil|gov\.[a-z]{2}|gouv\.fr|gc\.ca|europa\.eu|admin\.ch)$", re.I)

_COURT_CAPTION = re.compile(
    r"^[ \t]*(?:IN THE )?(?:UNITED STATES |SUPREME |SUPERIOR |DISTRICT |CIRCUIT |COUNTY |HIGH |BANKRUPTCY )+COURT\b", re.M
)
_COURT_DETAIL = re.compile(r"\b(?:Case|Docket|Civil Action|Criminal Action)\s+Nos?\.|\b(?:Plaintiffs?|Petitioners?|Defendants?)\b,?", re.I)
_FILING_TITLE = re.compile(r"\bSECURITIES AND EXCHANGE COMMISSION\b")
_FILING_FORM = re.compile(r"^\s*FORM\s+(?:10-[KQ]|8-K|20-F|S-1|DEF 14A)\b", re.M)
_STATUTE = re.compile(r"\bBe it enacted by\b|^\s*(?:Public Law|PUBLIC LAW)\s+\d+[-–]\d+", re.M)
_RELEASE_TEXT = re.compile(r"\bFOR IMMEDIATE RELEASE\b|/\s?PR\s?Newswire(?:-\w+)?\s?/")
_BYLINE = re.compile(r"^\s*By\s+(?P<name>[A-Z][\w'’.-]{1,40}(?:\s+[A-Z][\w'’.-]{1,40}){1,3})\s*(?:$|[,|])", re.M)
_NO_PERSON = re.compile(
    r"\b(?:staff|editors?|editorial|admin|newsroom|desk|team|reporters?|correspondents?|news|agency|press|wire)\b", re.I
)
_OUTLET = r"(?:[Tt]he\s+)?(?:[A-Z][\w&.-]{0,30}\s+){0,3}(?:Times|Post|Journal|News|Herald|Gazette|Tribune|Guardian|Chronicle|Observer|Courier|Telegraph)"
_WIRE_NAMES = "|".join(f"{wire.name}|{wire.codes}" for wire in WIRE_SERVICES)
_CITES_OUTLET = re.compile(
    rf"\b(?:[Aa]ccording\s+to|[Ff]irst\s+reported\s+by|[Rr]eported\s+by|[Cc]iting|told)\s+(?:{_OUTLET}|(?:[Tt]he\s+)?(?:{_WIRE_NAMES}))\b"
    rf"|(?<![\w.&-])(?:{_OUTLET}|{_WIRE_NAMES})\s+(?:first\s+)?reported\b"
)


def describe_document(document: StoredDocument) -> dict[str, Any]:
    return {
        **document.metadata,
        "final_url": document.final_url,
        "requested_url": document.requested_url,
        "title": document.title,
        "site_name": document.site_name,
        "authors": list(document.authors),
    }


def _addresses(details: Mapping[str, Any]) -> list[str]:
    names = ("final_url", "canonical_url", "requested_url", "unverified_user_supplied_url", "source_url", "url")
    return list(dict.fromkeys(value for name in names if isinstance(value := details.get(name), str) and value))


def _on_host(address: str, hosts: Iterable[str]) -> bool:
    host = url_host(address)
    return host is not None and any(host == item or host.endswith(f".{item}") for item in hosts)


def _authors(details: Mapping[str, Any]) -> list[str]:
    listed = details.get("authors") or []
    single = details.get("author")
    return [item for item in [*listed, single] if isinstance(item, str) and item.strip()]


def _signal_parts(signal: DependencySignal | Mapping[str, Any]) -> tuple[str, str]:
    if isinstance(signal, DependencySignal):
        return signal.signal_kind, signal.matched_text
    return str(signal.get("signal_kind", "")), str(signal.get("matched_text", ""))


def _own_signals(details: Mapping[str, Any], text: str) -> list[tuple[str, str]]:
    if not text.strip():
        return []
    addresses = _addresses(details)
    label = details.get("source_label")
    site = details.get("site_name")
    document = CoverageDocument(
        document_id="pending",
        text=text,
        site_name=site if isinstance(site, str) else None,
        source_label=label if isinstance(label, str) else None,
        authors=tuple(_authors(details)),
        final_url=addresses[0] if addresses else None,
        other_urls=tuple(addresses[1:]),
    )
    return [(item.signal_kind, item.matched_text) for item in detect_origins(document)]


def _is_primary(details: Mapping[str, Any], addresses: list[str], text: str) -> bool:
    if details.get("content_kind") == "transcript":
        return True
    if any((_on_host(item, _RECORD_HOSTS) or _FILING_ADDRESS.match(item)) and not _RELEASE_PATH.search(item) for item in addresses):
        return True
    heading = text[:HEADING_CHARS]
    return bool(
        (_COURT_CAPTION.search(heading) and _COURT_DETAIL.search(heading))
        or (_FILING_TITLE.search(heading) and _FILING_FORM.search(heading))
        or _STATUTE.search(heading)
    )


def _is_official(addresses: list[str], text: str, signals: list[tuple[str, str]]) -> bool:
    if any(_on_host(item, _RELEASE_HOSTS) or _RELEASE_PATH.search(item) for item in addresses):
        return True
    if any(_GOVERNMENT_HOST.search(url_host(item) or "") for item in addresses):
        return True
    credited = any(kind == "press_release_origin" and not shown.startswith("http") for kind, shown in signals)
    return credited or bool(_RELEASE_TEXT.search(text[:HEADING_CHARS]))


def _has_named_byline(details: Mapping[str, Any], text: str) -> bool:
    byline = _BYLINE.search(text[:HEADING_CHARS])
    names = [*_authors(details), *([byline["name"]] if byline else [])]
    return any(len(name.split()) >= 2 and not _NO_PERSON.search(name) for name in names)


def _classify(details: Mapping[str, Any], text: str, signals: list[tuple[str, str]]) -> SourceProximity:
    addresses = _addresses(details)
    kinds = {kind for kind, _ in signals}
    if details.get("content_kind") == "social_post" or any(_on_host(item, _SOCIAL_HOSTS) for item in addresses):
        return SourceProximity.SOCIAL_POST
    from_picture = details.get("provenance") == PROVENANCE_LABEL
    if not from_picture and _is_primary(details, addresses, text):
        return SourceProximity.PRIMARY_DOCUMENT
    if "wire_credit" in kinds:
        return SourceProximity.WIRE_COPY
    if not from_picture and _is_official(addresses, text, signals):
        return SourceProximity.OFFICIAL_STATEMENT
    dependent = {"syndication_notice", "single_social_origin", "citation_link", "circular_reference", "press_release_origin"}
    if kinds & dependent or _CITES_OUTLET.search(text):
        return SourceProximity.SECONDHAND
    if not from_picture and _has_named_byline(details, text):
        return SourceProximity.DIRECT_REPORTING
    return SourceProximity.UNKNOWN


def classify_source_proximity(
    doc_metadata: Mapping[str, Any] | StoredDocument,
    text_excerpt: str,
    dependency_signals: Iterable[DependencySignal | Mapping[str, Any]] = (),
) -> tuple[SourceProximity, int]:
    details = describe_document(doc_metadata) if isinstance(doc_metadata, StoredDocument) else doc_metadata
    signals = [*map(_signal_parts, dependency_signals), *_own_signals(details, text_excerpt)]
    proximity = _classify(details, text_excerpt, signals)
    return proximity, HOP_DISTANCE[proximity]
