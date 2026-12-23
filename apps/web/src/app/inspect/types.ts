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

/** The part of GET /documents/{id} this page uses. The response also carries the full text; it is never kept or shown. */
export type DocumentEventsResponse = {
  audit_events: LedgerEvent[];
};

export type ClaimsError = InspectError & {
  /** Offer a "Try again" button that starts extraction again. */
  retry: 'extract' | 'check' | null;
};
