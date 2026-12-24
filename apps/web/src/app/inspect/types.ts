// Response shapes for the local Lumen API (apps/api).
// Mirrors UrlIngestResponse in apps/api/app/ingest.py and the models it uses.

export type ExtractedArticle = {
  title: string | null;
  authors: string[];
  published_at: string | null;
  site_name: string | null;
  language: string | null;
  canonical_url: string | null;
  text: string;
  text_sha256: string;
  word_count: number;
  extractor: string;
  extractor_version: string;
  metadata_sources: Record<string, string>;
  warnings: string[];
};

export type StoredDocument = {
  document_id: string;
  input_method: 'url' | 'manual_text';
  requested_url: string | null;
  final_url: string | null;
  raw_sha256: string;
  raw_content_type: string | null;
  text_sha256: string | null;
  title: string | null;
  site_name: string | null;
  authors: string[];
  published_at: string | null;
  fetched_at: string;
  metadata: Record<string, unknown>;
};

export type LedgerEvent = {
  seq: number;
  event_id: string;
  timestamp: string;
  subject_id: string | null;
  actor_type: string;
  actor_id: string;
  operation: string;
  reason: string;
  input_hash: string;
  output_hash: string;
  rule_version: string;
  model_version: string;
  prompt_hash: string;
  code_version: string;
  metadata: Record<string, unknown>;
  previous_event_hash: string;
  event_hash: string;
};

export type AuditVerification = {
  valid: boolean;
  event_count: number;
  errors: string[];
  genesis_event_hash: string | null;
  latest_event_hash: string | null;
};

export type UrlIngestResponse = {
  schema_version: string;
  mode: string;
  already_stored: boolean;
  document: StoredDocument;
  article: ExtractedArticle;
  audit_events: LedgerEvent[];
  audit_verification: AuditVerification;
  limitations: string[];
  limitations_ref: string;
};

/** `detail` of an HTTP 422/502 from POST /ingest/url when ingestion fails. */
export type IngestErrorDetail = {
  code: string;
  stage: string;
  message: string;
  upstream_status: number | null;
  next_step: string;
};

/** One entry of FastAPI's own request validation error list. */
export type ValidationIssue = {
  loc?: Array<string | number>;
  msg?: string;
  type?: string;
};

export type InspectError = {
  tone: 'middle' | 'bad';
  title: string;
  message: string;
  nextStep?: string;
  command?: string;
};
// Claim extraction (apps/api/app/claims/types.py, apps/api/app/llm/types.py).

export type ClaimKind = 'factual' | 'statistical' | 'quote' | 'causal' | 'prediction' | 'opinion';

export type ExtractedClaim = {
  claim_id: string;
  text: string;
  quote: string;
  quote_start: number;
  quote_end: number;
  paragraph_index: number;
  kind: ClaimKind | string;
  /** Set by code: the article attributes this claim to someone other than itself. Absent on older runs. */
  attributed?: boolean;
  asserted_by: string;
  checkable: boolean;
  ambiguity_note: string | null;
  status?: string;
  status_reason?: string | null;
  attribution_warning?: string | null;
  verifiability?:
    | 'checkable'
    | 'checkable_with_missing_context'
    | 'not_checkable_opinion'
    | 'not_checkable_future'
    | 'not_checkable_unfalsifiable';
  anonymous_attribution?: boolean;
  missing_denominator?: boolean;
  decontextualized_context?: string | null;
};

export type RejectedClaim = {
  text: string;
  quote: string;
  reason: string;
};

export type ExtractionStats = {
  paragraphs: number;
  words: number;
  proposed: number;
  accepted: number;
  rejected: number;
};

export type LLMUsage = {
  input_tokens: number;
  output_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
};

export type LLMCallRecord = {
  call_id: string;
  cache_key: string;
  provider: string;
  requested_model: string;
  served_model: string;
  prompt_id: string;
  prompt_version: string;
  prompt_sha256: string;
  input_sha256: string;
  schema_sha256: string;
  params: Record<string, unknown>;
  output_sha256: string;
  stop_reason: string | null;
  usage: LLMUsage;
  cost_usd: number | null;
  latency_ms: number;
  replayed: boolean;
  created_at: string;
};

export type ExtractionRun = {
  run_id: string;
  document_id: string;
  text_sha256: string;
  method: string;
  model: string;
  prompt_id: string;
  prompt_version: string;
  claims: ExtractedClaim[];
  rejected: RejectedClaim[];
  stats: ExtractionStats;
  llm_calls: LLMCallRecord[];
  limitations: string[];
  created_at: string;
  deterministic?: boolean;
};

/** GET /documents/{id}/claims */
export type StoredClaimsResponse = {
  latest: ExtractionRun;
  run_count: number;
  limitations: string[];
};

export type DocumentEventsResponse = {
  audit_events: LedgerEvent[];
};

export type ClaimsError = InspectError & {
  retry: 'analyze' | 'check' | null;
};

export type IngestMode = 'url' | 'text' | 'screenshot';

export type ContentKind = 'article_text' | 'social_post' | 'transcript' | 'excerpt';

export type TextSubmission = {
  text: string;
  content_kind: ContentKind;
  title?: string;
  source_label?: string;
  unverified_source_url?: string;
};

export type ScreenshotSubmission = {
  image_base64: string;
  declared_mime: string;
  ocr_text?: string;
  title?: string;
  unverified_source_url?: string;
};

export type Submission =
  | { mode: 'url'; url: string }
  | { mode: 'text'; body: TextSubmission }
  | { mode: 'screenshot'; body: ScreenshotSubmission };

export type TextIngestResponse = {
  already_stored: boolean;
  document: StoredDocument;
  provenance_notice: string;
  ignored_details: string[];
  audit_events: LedgerEvent[];
  audit_verification: AuditVerification;
  limitations: string[];
};

export type ScreenshotIngestResponse = TextIngestResponse & { provenance: ProvenanceReport; read_text: string | null };

export type Subject = {
  document: StoredDocument;
  alreadyStored: boolean;
  warnings: string[];
  ignoredDetails: string[];
  limitations: string[];
  events: LedgerEvent[];
  ledger: AuditVerification | null;
  reading: TextReading | null;
  readText: string | null;
};

export type AnalyzeOptions = {
  discover: boolean;
  relatedUrls?: string[];
  relatedDocumentIds?: string[];
};

export type ClaimStatus =
  | 'unchecked'
  | 'unknown'
  | 'other_count'
  | 'partly_supported'
  | 'unresolved'
  | 'partly_contradicted'
  | 'contradicted'
  | 'contested'
  | 'plausible'
  | 'probable'
  | 'strongly_corroborated'
  | 'not_checkable';

export type EvidenceStateChip = {
  rule_id: string;
  dimension: string;
  state: 'present' | 'absent' | 'flagged' | 'disagreed' | 'not_applicable';
  label: string;
  effect: string;
};

export type EvidenceQuote = {
  edge_id: string;
  document_id: string;
  quote: string;
  source_proximity: string;
  cluster_id: string | null;
  same_stream_as_article: boolean | null;
  checkers_disagree: boolean;
  disagreement_note: string | null;
  supported_part?: string | null;
  difference?: 'part' | 'unconfirmed' | 'other_count' | 'one_of_several' | null;
  difference_note?: string | null;
};

export type PriorCheck = {
  match_id: string;
  display_text: string;
  source_url: string | null;
  disclaimer: string;
};

export type ScoredClaim = {
  claim_id: string;
  text: string;
  quote: string;
  quote_start: number;
  kind: string;
  verifiability?: ExtractedClaim['verifiability'];
  asserted_by: string;
  attributed: boolean;
  status: ClaimStatus;
  confidence_band: { low: number; high: number; point: number; width: number };
  evidence_state_vector: EvidenceStateChip[];
  confidence_reasons: string[];
  applied_caps: string[];
  what_would_change_this: string[];
  supporting_independent_streams: number;
  contradicting_independent_streams: number;
  conflicting_independent_streams: number;
  partial_independent_streams?: number;
  unconfirmed_contradicting_streams?: number;
  partly_contradicting_streams?: number;
  other_count_streams?: number;
  other_count_note?: string | null;
  prior_checks: PriorCheck[];
  supporting_quotes: EvidenceQuote[];
  contradicting_quotes: EvidenceQuote[];
  conflicting_quotes: EvidenceQuote[];
  disputed_quotes?: EvidenceQuote[];
  partly_contradicting_quotes?: EvidenceQuote[];
  other_count_quotes?: EvidenceQuote[];
  partial_quotes?: EvidenceQuote[];
  partial_quotes_total?: number;
  related_quotes?: EvidenceQuote[];
  related_quotes_total?: number;
  skipped_passages?: Array<{ evidence_document_id: string; passage_start: number; passage_end: number; reason: string }>;
};

export type CoverageMatrixRow = {
  claim_id: string;
  signals: Array<{ claim_id: string; kind: 'omission' | 'divergence'; text: string }>;
};

export type UnmentionedDetail = {
  detail_id: string;
  independent_sources: number;
  source_note: string;
  new_words?: string | null;
  quotes: Array<{
    document_id: string;
    outlet: string;
    url: string | null;
    published_at: string | null;
    quote: string;
    quote_start: number;
    wire_services: string[];
  }>;
};

export type UnmentionedDetails = {
  status: 'compared' | 'not_compared';
  summary: string;
  details: UnmentionedDetail[];
  details_not_listed: number;
  reports_compared: number;
  sentences_compared: number;
  instruction_like_skipped: number;
  model: string | null;
  limitations: string[];
};

export type BackgroundTopic = {
  kind: 'person' | 'organisation' | 'issue';
  title: string;
  description: string | null;
  summary: string;
  more: string[];
  history_heading: string | null;
  history: string[];
  shortened: boolean;
  url: string;
  version_url: string;
  last_edited: string;
  matched_words: string[];
  reference_note: string;
  reference_warning: string | null;
  instruction_like_skipped: number;
};

export type BackgroundContext = {
  status: 'looked_up' | 'not_looked_up';
  summary: string;
  topics: BackgroundTopic[];
  source: string;
  license: string;
  license_url: string;
  caution: string;
  sent_titles: string[];
  model: string | null;
  limitations: string[];
};

export type DocumentBriefing = {
  schema_version: string;
  briefing_id: string;
  notice: string;
  limitations: string[];
  document: StoredDocument;
  provenance_receipt: {
    input_method: 'url' | 'manual_text';
    raw_sha256: string;
    text_sha256: string | null;
    fetched_at: string;
    url: string | null;
    url_was_fetched: boolean;
    notice: string;
  };
  independence_summary: {
    report_id: string | null;
    total_articles: number;
    independent_evidence_streams: number | null;
    streams_may_be_too_high?: boolean;
    warnings: string[];
  };
  scored_claims: ScoredClaim[];
  coverage_matrix: { rows: CoverageMatrixRow[] } | null;
  unmentioned_details?: UnmentionedDetails | null;
  background?: BackgroundContext | null;
  unresolved_questions: string[];
  model_assisted: boolean;
  model_disclosures: string[];
  rule_version: string;
  audit_refs: string[];
  ledger_verified: boolean;
  created_at: string;
};

export type CoverageCluster = {
  cluster_id: string;
  root_document_id: string;
  root_origin_label: string;
  wire_services: string[];
  member_document_ids: string[];
  dependency_reasons: string[];
};

export type CoverageReport = {
  report_id: string;
  analyzed_document_ids: string[];
  total_articles: number;
  independent_evidence_streams: number;
  streams_may_be_too_high?: boolean;
  clusters: CoverageCluster[];
  warnings: string[];
  rule_version: string;
  limitations: string[];
  metadata: {
    discovery: {
      query: string;
      claim_searches: Array<{ claim_id: string; query: string }>;
      services: Array<{
        name: string;
        host: string;
        outcome: 'answered' | 'failed';
        sent_queries: string[];
        returned_urls: string[];
      }>;
      selected_urls: string[];
    } | null;
  };
};

export type DroppedText = {
  text: string;
  reason:
    | 'status_bar'
    | 'address_bar'
    | 'navigation'
    | 'interaction_counts'
    | 'outlet_name'
    | 'side_column'
    | 'unreadable_marks';
};

export type TextReading = {
  source: 'supplied_text' | 'machine_read' | 'vision_model' | 'none';
  status: 'read' | 'not_needed' | 'not_tried' | 'no_text' | 'not_installed' | 'turned_off' | 'timed_out' | 'failed';
  message: string;
  engine: string | null;
  engine_version: string | null;
  language: string | null;
  headline_shown: string | null;
  outlet_shown: string | null;
  uncertain_words: string[];
  possible_gaps: string[];
  dropped: DroppedText[];
};

export type ProvenanceReport = {
  container_format: string;
  declared_mime: string | null;
  mime_mismatch: boolean;
  byte_size: number;
  width: number | null;
  height: number | null;
  has_exif: boolean;
  exif_software: string | null;
  c2pa_present: boolean;
  c2pa_note: string;
  screen_geometry_match: boolean;
  provenance_class: string;
  missing_context: string[];
  ocr_model_disagreement: boolean;
  extracted_post: {
    platform_guess: string | null;
    handle_disclosure: string | null;
    timestamp_text: string | null;
  } | null;
  text_reading?: TextReading | null;
  signals: Array<{ signal_id: string; value: string; explanation: string; limitation: string }>;
  limitations: string[];
};

export type ProvenanceLookup = { latest: ProvenanceReport | null; limitations: string[] };

export type FramingDevice = {
  detection_id: string;
  technique_id: string;
  family: string;
  span_quote: string;
  device_scope: 'article_device' | 'attributed_device';
  speaker_note: string | null;
  mechanism_explanation: string;
  detection_method: 'deterministic_rule' | 'model_assisted';
  neutral_restatement: { text: string; label: string; verified: boolean } | null;
};

export type HeadlineGap = {
  gap_id: string;
  gap_type: string;
  headline_span: string;
  body_span: string | null;
  explanation: string;
};

export type FramingRun = {
  run_id: string;
  rule_version: string;
  method: 'deterministic_rule' | 'model_assisted';
  model: string | null;
  headline_gaps: HeadlineGap[];
  devices: FramingDevice[];
  limitations: string[];
};

export type FramingLookup = { latest: FramingRun | null; limitations: string[] };

export type ChallengeTargetKind =
  | 'claim'
  | 'evidence_edge'
  | 'coverage_report'
  | 'framing_detection'
  | 'rule_version'
  | 'briefing';

export type ChallengeTarget = {
  kind: ChallengeTargetKind;
  id: string;
  label: string;
  quotedText: string;
  ruleVersion: string;
};

export type ChallengeSubmission = {
  subject_document_id: string;
  target_kind: ChallengeTargetKind;
  target_id: string;
  quoted_text: string;
  failure_mode: string;
  evidence_submitted: string;
  rule_version_referenced: string;
  proposed_correction: string;
  severity: 'low' | 'medium' | 'high' | 'blocking';
  reproducible: boolean;
  submitted_by_label: 'public_submitter' | 'publisher_right_of_reply' | 'auditor';
};

export type ChallengeView = {
  challenge: ChallengeSubmission & { challenge_id: string; created_at: string };
  effective_status: string;
  resolutions: Array<{ resolution_id: string; status: string; reason: string; resolver_label: string; resolved_at: string }>;
};

export type ChallengeList = { challenges: ChallengeView[]; total: number; limitations: string[] };

export type AnalysisState =
  | { kind: 'idle' }
  | { kind: 'no_text' }
  | { kind: 'running'; options: AnalyzeOptions; baselineSeq: number; detached: boolean; partial: DocumentBriefing | null }
  | { kind: 'done'; briefing: DocumentBriefing }
  | { kind: 'error'; error: ClaimsError; partial: DocumentBriefing | null };
