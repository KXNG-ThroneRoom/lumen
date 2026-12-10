import type { IngestErrorDetail, InspectError, UrlIngestResponse, ValidationIssue } from './types';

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

function serviceDown(): InspectError {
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
