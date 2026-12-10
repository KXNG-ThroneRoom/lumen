const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

/** Human date in the reader's locale; falls back to the raw string when it cannot be parsed. */
export function formatPublished(raw: string): string {
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  if (DATE_ONLY.test(raw.trim())) {
    // A bare date means a calendar day, not midnight UTC; don't let time zones shift it.
    return parsed.toLocaleDateString(undefined, { dateStyle: 'long', timeZone: 'UTC' });
  }
  return parsed.toLocaleString(undefined, { dateStyle: 'long', timeStyle: 'short' });
}

export function formatTime(raw: string): string {
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'medium' });
}

export function splitParagraphs(text: string): string[] {
  return text
    .split(/\n\s*\n/)
    .map((para) => para.trim())
    .filter(Boolean);
}

const STEP_SENTENCES: Record<string, string> = {
  url_fetched: 'Fetched the page and saved an exact copy',
  article_extracted: 'Pulled out the article text',
  document_stored: 'Stored the record',
  document_seen_again: 'Recognized a page it had already saved',
  url_fetch_failed: 'Tried to fetch the page, but could not',
  article_extraction_failed: 'Could not pull out the article text',
};

export function describeStep(operation: string, reason: string): string {
  return STEP_SENTENCES[operation] ?? reason;
}

export function formatCount(value: number): string {
  return value.toLocaleString();
}
