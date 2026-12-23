from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from ..audit import canonical_json
from ..claims.types import ExtractedClaim, ExtractionRun
from ..storage import Store
from .language import Reading, read
from .types import PriorFactCheckMatch

INDEX_ENV_VAR = "LUMEN_CLAIMREVIEW_INDEX"
MIN_OVERLAP = 0.5
MAX_MATCHES_PER_CLAIM = 3


class ClaimReviewError(Exception):
    pass


@dataclass(frozen=True)
class PriorCheck:
    publisher: str
    published_at: str | None
    reviewed_claim: str
    verdict: str
    source_url: str | None
    source_kind: str
    reading: Reading


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, list):
        return next((found for item in value if (found := _text(item))), None)
    return _text(value.get("name")) if isinstance(value, Mapping) else None


def _nodes(value: Any) -> Iterator[Mapping[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _nodes(item)
    elif isinstance(value, Mapping):
        kinds = value.get("@type")
        listed = kinds if isinstance(kinds, list) else [kinds]
        if "ClaimReview" in listed or "claimReviewed" in value:
            yield value
            return
        for name in ("@graph", "dataFeedElement", "item", "itemListElement"):
            if name in value:
                yield from _nodes(value[name])


def _from_jsonld(node: Mapping[str, Any]) -> PriorCheck | None:
    rating = node.get("reviewRating")
    rating = rating[0] if isinstance(rating, list) and rating else rating
    verdict = None
    if isinstance(rating, Mapping):
        verdict = _text(rating.get("alternateName")) or _text(rating.get("name"))
    claim = _text(node.get("claimReviewed"))
    publisher = _text(node.get("author")) or _text(node.get("publisher"))
    if claim is None or verdict is None or publisher is None:
        return None
    return PriorCheck(
        publisher=publisher,
        published_at=_text(node.get("datePublished")),
        reviewed_claim=claim,
        verdict=verdict,
        source_url=_text(node.get("url")),
        source_kind="claimreview_local_index",
        reading=read(claim),
    )


def load_claimreview_index(path: str | Path) -> list[dict[str, Any]]:
    try:
        content = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ClaimReviewError(f"The local fact-check index could not be read ({type(exc).__name__}).") from None
    try:
        parsed: Any = json.loads(content)
    except json.JSONDecodeError:
        try:
            parsed = [json.loads(line) for line in content.splitlines() if line.strip()]
        except json.JSONDecodeError:
            raise ClaimReviewError("The local fact-check index is not valid JSON or JSON Lines.") from None
    return [dict(node) for node in _nodes(parsed)]


def configured_claimreview_records() -> list[dict[str, Any]]:
    path = (os.environ.get(INDEX_ENV_VAR) or "").strip()
    return load_claimreview_index(Path(path).expanduser()) if path else []


def _prior_runs(store: Store, subject_document_id: str) -> list[PriorCheck]:
    latest: dict[str, dict[str, Any]] = {}
    for body in store.list_records("extraction_run"):
        latest[body["document_id"]] = body
    found = []
    for document_id, body in latest.items():
        if document_id == subject_document_id:
            continue
        run = ExtractionRun.model_validate(body)
        document = store.get_document(document_id)
        for claim in run.claims:
            found.append(
                PriorCheck(
                    publisher="Lumen",
                    published_at=run.created_at.date().isoformat(),
                    reviewed_claim=claim.text,
                    verdict=claim.status,
                    source_url=document.final_url if document else None,
                    source_kind="prior_lumen_run",
                    reading=read(claim.text),
                )
            )
    return found


def _figures(reading: Reading) -> frozenset[tuple[str, str]]:
    figures = {(item.unit, f"{item.low:.10g}:{item.high:.10g}") for item in reading.quantities}
    return frozenset(figures | {(item.unit, item.value) for item in reading.dates if item.unit == "year"})


def _nested(left: frozenset[Any], right: frozenset[Any]) -> bool:
    return not left or not right or left <= right or right <= left


def overlap_score(claim: Reading, reviewed: Reading) -> float:
    figures = _figures(claim), _figures(reviewed)
    if not _nested(claim.name_keys, reviewed.name_keys) or not _nested(*figures):
        return 0.0
    left = {*claim.keys, *(item.axis for item in claim.axes), *figures[0]}
    right = {*reviewed.keys, *(item.axis for item in reviewed.axes), *figures[1]}
    if len(claim.keys & reviewed.keys) == 0 or len(left & right) < 2:
        return 0.0
    return round(len(left & right) / len(left | right), 4)


def _match(claim: ExtractedClaim, check: PriorCheck, score: float) -> PriorFactCheckMatch:
    identity = [claim.claim_id, check.source_kind, check.publisher, check.published_at, check.reviewed_claim, check.verdict, check.source_url]
    return PriorFactCheckMatch(
        match_id="prior-" + sha256(canonical_json(identity).encode("utf-8")).hexdigest()[:12],
        claim_id=claim.claim_id,
        publisher=check.publisher,
        published_at=check.published_at,
        reviewed_claim=check.reviewed_claim,
        publisher_verdict_verbatim=check.verdict,
        source_url=check.source_url,
        overlap_score=score,
        source_kind=check.source_kind,
    )


def find_prior_checks(
    claims: Iterable[ExtractedClaim],
    *,
    records: Iterable[Mapping[str, Any]] = (),
    store: Store | None = None,
    subject_document_id: str = "",
) -> dict[str, list[PriorFactCheckMatch]]:
    checks = [found for node in _nodes(list(records)) if (found := _from_jsonld(node))]
    if store is not None:
        checks.extend(_prior_runs(store, subject_document_id))
    matches: dict[str, list[PriorFactCheckMatch]] = {}
    for claim in claims:
        reading = read(claim.text)
        found = {
            match.match_id: match
            for check in checks
            if (score := overlap_score(reading, check.reading)) >= MIN_OVERLAP
            for match in [_match(claim, check, score)]
        }
        ranked = sorted(found.values(), key=lambda item: (-item.overlap_score, item.source_kind, item.match_id))
        matches[claim.claim_id] = ranked[:MAX_MATCHES_PER_CLAIM]
    return matches
