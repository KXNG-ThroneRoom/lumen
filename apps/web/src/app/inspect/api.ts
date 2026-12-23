import type {
  AuditVerification,
  ClaimsError,
  DocumentEventsResponse,
  LedgerEvent,
  ExtractionRun,
  IngestErrorDetail,
  InspectError,
  StoredClaimsResponse,
  UrlIngestResponse,
  ValidationIssue,
} from './types';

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

export type InspectResult = { ok: true; data: UrlIngestResponse } | { ok: false; error: InspectError };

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

function isDetailObject(value: unknown): value is IngestErrorDetail {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as IngestErrorDetail).message === 'string' &&
    typeof (value as IngestErrorDetail).code === 'string'
  );
}

function fromDetail(detail: IngestErrorDetail): InspectError {
  const upstream = detail.upstream_status;
  const siteFault = detail.code === 'http_error' && typeof upstream === 'number' && upstream >= 500;
  const expected = EXPECTED_REFUSALS.has(detail.code) && !siteFault;
  return {
    tone: expected ? 'middle' : 'bad',
    title: expected ? 'Lumen could not read this page' : 'Something went wrong while reading this page',
    message: detail.message,
    nextStep: detail.next_step,
  };
}

function fromValidation(issues: ValidationIssue[]): InspectError {
  const first = issues.find((issue) => typeof issue.msg === 'string');
  return {
    tone: 'middle',
    title: 'Lumen could not use that address',
    message: first?.msg ? `The address was not accepted: ${first.msg}.` : 'The address was not accepted.',
    nextStep: 'Check the link and paste the full address, starting with https://.',
  };
}

export async function inspectUrl(url: string, signal?: AbortSignal): Promise<InspectResult> {
  let response: Response;
  try {
    response = await fetch('/api/ingest/url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify({ url }),
      signal,
    });
  } catch {
    return { ok: false, error: serviceDown() };
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    // The dev proxy answers with a plain error page when the API is not listening.
    if (response.status >= 500) return { ok: false, error: serviceDown() };
    return {
      ok: false,
      error: {
        tone: 'bad',
        title: 'Unexpected reply',
        message: `The Lumen service sent a reply this page could not read (status ${response.status}).`,
        nextStep: 'Check the terminal where the Lumen service is running for errors, then try again.',
      },
    };
  }

  if (response.ok) {
    return { ok: true, data: body as UrlIngestResponse };
  }

  const detail = (body as { detail?: unknown } | null)?.detail;
  if (isDetailObject(detail)) return { ok: false, error: fromDetail(detail) };
  if (Array.isArray(detail)) return { ok: false, error: fromValidation(detail as ValidationIssue[]) };
  if (typeof detail === 'string') {
    return { ok: false, error: { tone: 'bad', title: 'Something went wrong', message: detail } };
  }
  return {
    ok: false,
    error: {
      tone: 'bad',
      title: 'Something went wrong',
      message: `The Lumen service returned an error (status ${response.status}).`,
      nextStep: 'Check the terminal where the Lumen service is running for details.',
    },
  };
}

// ---------------------------------------------------------------------------
// Claims

type RawReply =
  | { kind: 'network' }
  | { kind: 'aborted' }
  | { kind: 'nonjson'; status: number }
  | { kind: 'json'; status: number; ok: boolean; body: unknown };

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

function detailOf(body: unknown): { code?: string; message?: string } | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  return typeof detail === 'object' && detail !== null && !Array.isArray(detail)
    ? (detail as { code?: string; message?: string })
    : null;
}

const docPath = (documentId: string) => `/api/documents/${encodeURIComponent(documentId)}`;

export type ExistingClaims =
  | { kind: 'found'; run: ExtractionRun; limitations: string[] }
  | { kind: 'none' }
  | { kind: 'aborted' }
  | { kind: 'error'; error: ClaimsError };

/** Quietly look for claims Lumen already extracted. Never starts a (paid) extraction. */
export async function getExistingClaims(documentId: string, signal?: AbortSignal): Promise<ExistingClaims> {
  const reply = await requestJson(`${docPath(documentId)}/claims`, { signal });
  if (reply.kind === 'aborted') return { kind: 'aborted' };
  if (reply.kind === 'network') return { kind: 'error', error: { ...serviceDown(), retry: 'check' } };
  if (reply.kind === 'nonjson') {
    return {
      kind: 'error',
      error: reply.status >= 500 ? { ...serviceDown(), retry: 'check' } : unexpectedReply(reply.status, 'check'),
    };
  }
  if (reply.ok) {
    const body = reply.body as StoredClaimsResponse;
    return { kind: 'found', run: body.latest, limitations: body.limitations?.length ? body.limitations : body.latest.limitations };
  }
  if (reply.status === 404 && detailOf(reply.body)?.code === 'not_extracted') return { kind: 'none' };
  return {
    kind: 'error',
    error: {
      tone: 'bad',
      title: 'Could not look up claims for this article',
      message: detailOf(reply.body)?.message ?? `The Lumen service returned an error (status ${reply.status}).`,
      retry: 'check',
    },
  };
}

function unexpectedReply(status: number, retry: ClaimsError['retry']): ClaimsError {
  return {
    tone: 'bad',
    title: 'Unexpected reply',
    message: `The Lumen service sent a reply this page could not read (status ${status}).`,
    nextStep: 'Check the terminal where the Lumen service is running for errors, then try again.',
    retry,
  };
}

// Waits this long or longer usually mean the local web server gave up on the API, not that the API is down.
const PROXY_GAVE_UP_MS = 25_000;

export type ExtractResult = { ok: true; run: ExtractionRun } | { ok: false; error: ClaimsError } | { ok: false; aborted: true };

/** Start model-assisted claim extraction. This calls a paid model; only run it when the reader asks. */
export async function extractClaims(documentId: string, signal?: AbortSignal): Promise<ExtractResult> {
  const started = Date.now();
  const reply = await requestJson(`${docPath(documentId)}/claims`, { method: 'POST', signal });
  if (reply.kind === 'aborted') return { ok: false, aborted: true };
  if (reply.kind === 'network') return { ok: false, error: { ...serviceDown(), retry: 'extract' } };
  if (reply.kind === 'nonjson') {
    if (reply.status >= 500 && Date.now() - started >= PROXY_GAVE_UP_MS) {
      return {
        ok: false,
        error: {
          tone: 'middle',
          title: 'Still working, or the page stopped waiting',
          message:
            'The local web server stopped waiting before Lumen finished reading the article. Lumen may still finish in the background.',
          nextStep: 'Wait a moment, then check again. A finished result is kept in Lumen’s record and shown without calling the model again.',
          retry: 'check',
        },
      };
    }
    return {
      ok: false,
      error: reply.status >= 500 ? { ...serviceDown(), retry: 'extract' } : unexpectedReply(reply.status, 'extract'),
    };
  }
  if (reply.ok) return { ok: true, run: reply.body as ExtractionRun };

  const detail = detailOf(reply.body);
  const code = detail?.code ?? '';
  const message = detail?.message ?? `The Lumen service returned an error (status ${reply.status}).`;
  if (code === 'no_credentials') {
    return { ok: false, error: { tone: 'middle', title: "Lumen's model isn't set up on this machine yet.", message, retry: null } };
  }
  if (code === 'refused') {
    return { ok: false, error: { tone: 'middle', title: 'The model declined to process this article.', message, retry: 'extract' } };
  }
  if (code === 'rate_limited' || code === 'overloaded') {
    return {
      ok: false,
      error: { tone: 'middle', title: 'The model is busy right now', message, nextStep: 'Wait a minute, then try again.', retry: 'extract' },
    };
  }
  return { ok: false, error: { tone: 'bad', title: 'Lumen could not finish listing the claims', message, retry: 'extract' } };
}

/** Fresh audit steps for one document, or null if they could not be fetched. */
export async function getDocumentEvents(documentId: string, signal?: AbortSignal): Promise<LedgerEvent[] | null> {
  const reply = await requestJson(docPath(documentId), { signal });
  if (reply.kind !== 'json' || !reply.ok) return null;
  // Keep only the audit steps; the document text in this reply is dropped here and never stored.
  const events = (reply.body as Partial<DocumentEventsResponse> | null)?.audit_events;
  return Array.isArray(events) ? events : null;
}

export async function getLedgerStatus(signal?: AbortSignal): Promise<AuditVerification | null> {
  const reply = await requestJson('/api/ledger/verify', { signal });
  return reply.kind === 'json' && reply.ok ? (reply.body as AuditVerification) : null;
}
