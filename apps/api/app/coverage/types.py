from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RULE_VERSION = "lumen.independence.v0.3"
MAX_EXCERPT_CHARS = 240
MAX_RECEIPT_CHARS = 120

MatchKind = Literal["exact_copy", "near_duplicate", "trimmed_reprint", "shared_narration", "shared_passage"]
SignalKind = Literal[
    "wire_credit",
    "syndication_notice",
    "shared_byline_dateline",
    "single_social_origin",
    "press_release_origin",
    "citation_link",
    "circular_reference",
    "same_publisher",
    "captured_page",
]

COVERAGE_LIMITATIONS: list[str] = [
    "Streams are counted by rules that look for copied text, credits, shared posts, shared bylines and links. A stream "
    "with no detected dependency is not proven to be independent.",
    "Shared ownership, shared funding, paraphrased copying, translation and a common unnamed source are not detected, "
    "so the real number of independent streams can be lower than the number shown.",
    "One publisher counts as one stream, and a publisher is recognized by its web address. Outlets with one owner but "
    "different addresses count separately, and so do sections on other subdomains that give a different site name.",
    "Articles grouped into one stream may still contain some original reporting of their own.",
    "Several independent streams agreeing does not make a claim true, and a single stream does not make it false.",
    "The earliest article in a stream is chosen by the dates the pages give, which are not independently checked.",
    "Social posts are recognized on X (Twitter), Truth Social, Bluesky, Threads, Mastodon, Instagram, Facebook and "
    "TikTok. Other platforms, shortened share links and screenshots of posts are not matched.",
    "Copying is measured in runs of whole words. Trimmed reprints in Chinese, Japanese, Thai and other text written "
    "without spaces between words can be missed, and names are not recognized in scripts without capital letters.",
    "Related articles are searched for in a fixed set of mostly English news feeds, weighted toward the United States "
    "and Britain, which list only recent stories and are matched on headline and summary, and in public search services "
    "that often fail. Finding few or no other articles does not mean few were published.",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OverlapReceipt(_Strict):
    source_doc_id: str
    target_doc_id: str
    shingle_jaccard: float = Field(ge=0, le=1)
    containment_ratio: float = Field(ge=0, le=1)
    shared_excerpt: str = Field(min_length=1, max_length=MAX_EXCERPT_CHARS)
    match_kind: MatchKind


class DependencySignal(_Strict):
    document_id: str
    signal_kind: SignalKind
    matched_text: str = Field(min_length=1, max_length=MAX_EXCERPT_CHARS)
    origin_label: str
    target_document_id: str | None = None


class CoverageCluster(_Strict):
    cluster_id: str
    root_document_id: str
    root_origin_label: str
    wire_services: list[str] = Field(default_factory=list)
    member_document_ids: list[str] = Field(min_length=1)
    dependency_reasons: list[str]
    overlap_receipts: list[OverlapReceipt]


class ClaimSearch(_Strict):
    claim_id: str
    query: str


class DiscoveryService(_Strict):
    name: str
    host: str
    outcome: Literal["answered", "failed"]
    sent_queries: list[str] = Field(default_factory=list)
    returned_urls: list[str]
    hidden_links: int = Field(ge=0)
    unopened_outlets: list[str] = Field(default_factory=list)


class DiscoveryRecord(_Strict):
    query: str
    queries: list[str] = Field(default_factory=list)
    claim_searches: list[ClaimSearch] = Field(default_factory=list)
    services: list[DiscoveryService]
    selected_urls: list[str]


class ReportMetadata(_Strict):
    discovery: DiscoveryRecord | None = None


class IndependenceReport(_Strict):
    report_id: str
    subject_document_id: str
    analyzed_document_ids: list[str]
    total_articles: int = Field(ge=1)
    independent_evidence_streams: int = Field(ge=1)
    streams_may_be_too_high: bool = False
    clusters: list[CoverageCluster]
    cross_stream_overlaps: list[OverlapReceipt]
    dependency_signals: list[DependencySignal]
    warnings: list[str]
    rule_version: str = RULE_VERSION
    limitations: list[str] = Field(min_length=1)
    metadata: ReportMetadata = Field(default_factory=ReportMetadata)
    created_at: datetime


class FailedUrl(_Strict):
    url: str
    code: str
    stage: str
    message: str


class CoverageRequest(_Strict):
    related_document_ids: list[str] = Field(default_factory=list, max_length=30)
    related_urls: list[str] = Field(default_factory=list, max_length=10)
    discover: bool = False
    max_candidates: int = Field(default=10, ge=1, le=10)


class CoverageResponse(IndependenceReport):
    failed_urls: list[FailedUrl] = Field(default_factory=list)


class CoverageLookup(_Strict):
    latest: IndependenceReport | None
    rules_outdated: bool = False
    report_count: int = Field(ge=0)
    limitations: list[str] = Field(min_length=1)
