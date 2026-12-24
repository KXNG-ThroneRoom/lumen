import type {
  AnalyzeOptions,
  AuditVerification,
  ChallengeList,
  ChallengeSubmission,
  ClaimsError,
  CoverageReport,
  DocumentBriefing,
  ExtractionRun,
  FramingLookup,
  FramingRun,
  IngestErrorDetail,
  IngestMode,
  InspectError,
  LedgerEvent,
  ProvenanceLookup,
  ScreenshotIngestResponse,
  StoredClaimsResponse,
  StoredDocument,
  Subject,
  Submission,
  TextIngestResponse,
  TextSubmission,
  UrlIngestResponse,
  ValidationIssue,
} from './types';
import { metaList } from './format';

export const START_API_COMMAND = 'uvicorn app.main:app --app-dir apps/api --port 8000';

// Failures where the site said no, or the page is not something Lumen can read.
// These are expected outcomes, not faults, so they use the uncertain (yellow) tone.
const EXPECTED_REFUSALS = new Set([
  'robots_disallowed',
  'http_error',
  'no_main_text',
  'too_short',
  'not_html',
  'unsupported_content_type',
  'blocked_url',
  'invalid_url',
  'too_large',
  'dns_failure',
]);

// Waits this long or longer usually mean the local web server gave up on the API, not that the API is down.
const PROXY_GAVE_UP_MS = 25_000;

const SUBJECT_WORDS: Record<IngestMode, { refused: string; invalid: string; check: string }> = {
  url: {
    refused: 'Lumen could not read this page',
    invalid: 'Lumen could not use that address',
    check: 'Check the link and paste the full address, starting with https://.',
  },
  text: {
    refused: 'Lumen could not use this text',
    invalid: 'Lumen could not use this text',
    check: 'Check the text and the details you added, then try again.',
  },
  screenshot: {
    refused: 'Lumen could not use this image',
    invalid: 'Lumen could not use this image',
    check: 'Use a PNG, JPEG or WebP image up to 7 MB.',
  },
};

type RawReply =
  | { kind: 'network' }
  | { kind: 'aborted' }
  | { kind: 'nonjson'; status: number }
  | { kind: 'json'; status: number; ok: boolean; body: unknown };

export type Loaded<T> = { ok: true; data: T } | { ok: false; aborted: boolean; status: number; code: string; error: InspectError };

export function looksLikeHttpUrl(value: string): boolean {
  try {
    const parsed = new URL(value);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && parsed.hostname.includes('.');
  } catch {
    return false;
  }
}

export function serviceDown(): InspectError {
  return {
    tone: 'bad',
    title: "Lumen's local service isn't running",
    message: 'The page could not reach the Lumen service on this computer.',
    nextStep: 'Start it from the repository root, then try again:',
    command: START_API_COMMAND,
  };
}

function unexpectedReply(status: number): InspectError {
  return {
    tone: 'bad',
    title: 'Unexpected reply',
    message: `The Lumen service sent a reply this page could not read (status ${status}).`,
    nextStep: 'Check the terminal where the Lumen service is running for errors, then try again.',
  };
}

async function requestJson(path: string, init: RequestInit = {}): Promise<RawReply> {
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers: { Accept: 'application/json', ...(init.headers ?? {}) } });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') return { kind: 'aborted' };
    return { kind: 'network' };
  }
  try {
    return { kind: 'json', status: response.status, ok: response.ok, body: await response.json() };
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') return { kind: 'aborted' };
    return { kind: 'nonjson', status: response.status };
  }
}

function postJson(path: string, body: unknown, signal?: AbortSignal): Promise<RawReply> {
  return requestJson(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
}

function detailOf(body: unknown): { code?: string; message?: string } | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  return typeof detail === 'object' && detail !== null && !Array.isArray(detail)
    ? (detail as { code?: string; message?: string })
    : null;
}

function issuesOf(body: unknown): ValidationIssue[] | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  return Array.isArray(detail) ? (detail as ValidationIssue[]) : null;
}

const docPath = (documentId: string) => `/api/documents/${encodeURIComponent(documentId)}`;

function loaded<T>(reply: RawReply, title: string): Loaded<T> {
  if (reply.kind === 'aborted') return { ok: false, aborted: true, status: 0, code: 'aborted', error: serviceDown() };
  if (reply.kind === 'network') return { ok: false, aborted: false, status: 0, code: 'network', error: serviceDown() };
  if (reply.kind === 'nonjson') {
    // The dev proxy answers with a plain error page when the API is not listening.
    const error = reply.status >= 500 ? serviceDown() : unexpectedReply(reply.status);
    return { ok: false, aborted: false, status: reply.status, code: 'unreadable', error };
  }
  if (reply.ok) return { ok: true, data: reply.body as T };
  const detail = detailOf(reply.body);
  const issue = issuesOf(reply.body)?.find((item) => typeof item.msg === 'string');
  const field = issue?.loc?.filter((part) => part !== 'body').join(' ').replace(/_/g, ' ');
  const issueText = issue?.msg ? `${field ? `${field}: ` : ''}${issue.msg}.` : null;
  return {
    ok: false,
    aborted: false,
    status: reply.status,
    code: detail?.code ?? '',
    error: {
      tone: reply.status === 422 ? 'middle' : 'bad',
      title,
      message: detail?.message ?? issueText ?? `The Lumen service returned an error (status ${reply.status}).`,
    },
  };
}

function ingestFailure(detail: IngestErrorDetail, mode: IngestMode): InspectError {
  if (mode !== 'url') return { tone: 'middle', title: SUBJECT_WORDS[mode].refused, message: detail.message };
  const upstream = detail.upstream_status;
  const siteFault = detail.code === 'http_error' && typeof upstream === 'number' && upstream >= 500;
  const expected = EXPECTED_REFUSALS.has(detail.code) && !siteFault;
  return {
    tone: expected ? 'middle' : 'bad',
    title: expected ? SUBJECT_WORDS.url.refused : 'Something went wrong while reading this page',
    message: detail.message,
    nextStep:
      'Lumen does not get around paywalls or logins. If you can open the article yourself, copy its text and paste it here instead.',
  };
}

export type IngestResult = { ok: true; subject: Subject } | { ok: false; error: InspectError };

function subjectFromReply(mode: IngestMode, body: unknown): Subject {
  const reply = body as UrlIngestResponse | TextIngestResponse | ScreenshotIngestResponse;
  return {
    document: reply.document,
    alreadyStored: reply.already_stored,
    warnings: mode === 'url' ? (reply as UrlIngestResponse).article.warnings : [],
    ignoredDetails: mode === 'url' ? [] : (reply as TextIngestResponse).ignored_details,
    limitations: reply.limitations,
    reading: mode === 'screenshot' ? ((reply as ScreenshotIngestResponse).provenance.text_reading ?? null) : null,
    readText: mode === 'screenshot' ? (reply as ScreenshotIngestResponse).read_text : null,
    events: reply.audit_events,
    ledger: reply.audit_verification,
  };
}

export async function ingest(submission: Submission): Promise<IngestResult> {
  const mode = submission.mode;
  const body = submission.mode === 'url' ? { url: submission.url } : submission.body;
  const reply = await postJson(`/api/ingest/${mode}`, body);
  if (reply.kind === 'json' && reply.ok) return { ok: true, subject: subjectFromReply(mode, reply.body) };
  if (reply.kind === 'json') {
    const detail = detailOf(reply.body);
    if (detail?.code && detail.message) return { ok: false, error: ingestFailure(detail as IngestErrorDetail, mode) };
    const issue = issuesOf(reply.body)?.find((item) => typeof item.msg === 'string');
    if (issue) {
      const words = SUBJECT_WORDS[mode];
      return { ok: false, error: { tone: 'middle', title: words.invalid, message: `${issue.msg}.`, nextStep: words.check } };
    }
  }
  const failed = loaded<never>(reply, 'Something went wrong');
  return { ok: false, error: failed.ok ? serviceDown() : failed.error };
}

export async function storeText(body: TextSubmission, signal?: AbortSignal): Promise<Loaded<TextIngestResponse>> {
  return loaded(await postJson('/api/ingest/text', body, signal), SUBJECT_WORDS.text.refused);
}

export type StoredRecord = { document: StoredDocument; audit_events: LedgerEvent[] };

export async function getRecord(documentId: string, signal?: AbortSignal): Promise<Loaded<StoredRecord>> {
  return loaded(await requestJson(docPath(documentId), { signal }), 'Could not open that record');
}

export function subjectFromRecord(record: StoredRecord): Subject {
  return {
    document: record.document,
    alreadyStored: false,
    warnings: metaList(record.document.metadata.warnings),
    ignoredDetails: [],
    limitations: [],
    reading: null,
    readText: null,
    events: record.audit_events,
    ledger: null,
  };
}

export async function getLedgerStatus(signal?: AbortSignal): Promise<AuditVerification | null> {
  const reply = await requestJson('/api/ledger/verify', { signal });
  return reply.kind === 'json' && reply.ok ? (reply.body as AuditVerification) : null;
}

export async function getBriefing(documentId: string, signal?: AbortSignal): Promise<Loaded<DocumentBriefing>> {
  return loaded(await requestJson(`${docPath(documentId)}/briefing`, { signal }), 'Could not open the briefing');
}

export function analysisError(code: string, message: string): ClaimsError {
  if (code === 'no_credentials' || code === 'invalid_configuration') {
    return {
      tone: 'middle',
      title: "Lumen's language model isn't set up on this machine",
      message,
      nextStep: 'Listing claims needs a model. Once one is set up on the server, run the analysis again.',
      retry: 'analyze',
    };
  }
  if (code === 'refused') return { tone: 'middle', title: 'The model declined to process this', message, retry: 'analyze' };
  if (code === 'rate_limited' || code === 'overloaded') {
    return {
      tone: 'middle',
      title: 'The model is busy right now',
      message,
      nextStep: 'Wait a minute, then try again.',
      retry: 'analyze',
    };
  }
  if (code === 'related_document_not_found') {
    return { tone: 'middle', title: 'One of the articles to compare is missing', message, retry: 'analyze' };
  }
  return { tone: 'bad', title: 'Lumen could not finish the analysis', message, retry: 'analyze' };
}

export type AnalyzeReply =
  | { kind: 'done'; briefing: DocumentBriefing }
  | { kind: 'aborted' }
  | { kind: 'stopped_waiting' }
  | { kind: 'error'; error: ClaimsError };

export async function analyze(documentId: string, options: AnalyzeOptions, signal: AbortSignal): Promise<AnalyzeReply> {
  const started = Date.now();
  const reply = await postJson(
    `${docPath(documentId)}/analyze`,
    {
      discover: options.discover,
      related_urls: options.relatedUrls ?? [],
      related_document_ids: options.relatedDocumentIds ?? [],
    },
    signal,
  );
  if (reply.kind === 'aborted') return { kind: 'aborted' };
  const waited = Date.now() - started >= PROXY_GAVE_UP_MS;
  if (waited && (reply.kind === 'network' || (reply.kind === 'nonjson' && reply.status >= 500))) {
    return { kind: 'stopped_waiting' };
  }
  const result = loaded<DocumentBriefing>(reply, 'Lumen could not finish the analysis');
  if (result.ok) return { kind: 'done', briefing: result.data };
  if (result.code && result.code !== 'network' && result.code !== 'unreadable') {
    return { kind: 'error', error: analysisError(result.code, result.error.message) };
  }
  return { kind: 'error', error: { ...result.error, retry: 'analyze' } };
}

/** Quietly look for claims Lumen already extracted. Never starts a (paid) extraction. */
export async function getClaimsRun(documentId: string, signal?: AbortSignal): Promise<ExtractionRun | null> {
  const reply = await requestJson(`${docPath(documentId)}/claims`, { signal });
  return reply.kind === 'json' && reply.ok ? (reply.body as StoredClaimsResponse).latest : null;
}

export async function getCoverage(documentId: string, signal?: AbortSignal): Promise<CoverageReport | null> {
  const reply = await requestJson(`${docPath(documentId)}/coverage`, { signal });
  return reply.kind === 'json' && reply.ok ? (reply.body as { latest: CoverageReport | null }).latest : null;
}

export async function getProvenance(documentId: string, signal?: AbortSignal): Promise<Loaded<ProvenanceLookup>> {
  return loaded(await requestJson(`${docPath(documentId)}/provenance`, { signal }), 'Could not open the image details');
}

export async function getFraming(documentId: string, signal?: AbortSignal): Promise<Loaded<FramingLookup>> {
  return loaded(await requestJson(`${docPath(documentId)}/framing`, { signal }), 'Could not open the wording analysis');
}

export async function runFraming(documentId: string, useModel: boolean, signal?: AbortSignal): Promise<Loaded<FramingRun>> {
  return loaded(
    await postJson(`${docPath(documentId)}/framing`, { deterministic_only: !useModel }, signal),
    'Lumen could not finish looking at the wording',
  );
}

export async function listChallenges(documentId: string, signal?: AbortSignal): Promise<Loaded<ChallengeList>> {
  const query = new URLSearchParams({ document_id: documentId });
  return loaded(await requestJson(`/api/challenges?${query}`, { signal }), 'Could not open the challenges');
}

export async function submitChallenge(body: ChallengeSubmission): Promise<Loaded<unknown>> {
  return loaded(await postJson('/api/challenges', body), 'The challenge was not recorded');
}
