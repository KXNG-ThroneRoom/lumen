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
