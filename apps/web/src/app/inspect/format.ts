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

const STEP_SENTENCES: Record<string, string> = {
  url_fetched: 'Fetched the page and saved an exact copy',
  article_extracted: 'Pulled out the article text',
  document_stored: 'Stored the record',
  document_seen_again: 'Recognized a page it had already saved',
  url_fetch_failed: 'Tried to fetch the page, but could not',
  article_extraction_failed: 'Could not pull out the article text',
  claims_extracted: 'Listed the claims the article makes, keeping only those that quote it exactly',
  claims_extraction_failed: "Tried to list the article's claims, but that step did not finish",
  schema_migration: "Upgraded Lumen's own record store",
  text_ingested: 'Saved an exact copy of the text you supplied',
  screenshot_ingested: 'Saved the image and listed what the file shows about itself',
  coverage_clustered: 'Grouped related articles, so copies of one report count once',
  evidence_checked: 'Looked for passages for and against each claim',
  evidence_check_failed: 'Tried to compare the claims with other articles, but that step did not finish',
  other_reports_compared: 'Looked for details in other reports that this article does not mention',
  other_reports_comparison_failed: 'Tried to compare this article with details in other reports, but that step did not finish',
  background_looked_up: 'Looked up background on the people and issues in Wikipedia',
  background_lookup_failed: 'Tried to look up background in Wikipedia, but that step did not finish',
  briefing_generated: 'Applied the scoring rules and put the briefing together',
  framing_analyzed: 'Looked at how the article is worded',
  framing_analysis_failed: 'Tried to look at the wording, but that step did not finish',
  challenge_submitted: 'Recorded a challenge from a reader',
  challenge_resolved: 'Added a decision to a challenge',
  model_call_recorded: 'Recorded a call to the language model',
  model_call_failed: 'A call to the language model did not produce a usable answer',
};

export function describeStep(operation: string, reason: string): string {
  return STEP_SENTENCES[operation] ?? reason;
}

export function formatCount(value: number): string {
  return value.toLocaleString();
}

const KIND_LABELS: Record<string, string> = {
  factual: 'Statement of fact',
  statistical: 'Number or statistic',
  quote: 'Someone said this',
  causal: 'Cause and effect',
  prediction: 'Prediction',
  opinion: 'Opinion',
};

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

/** Opinions and predictions are not statements about what is; they get the uncertain tone. */
export function isJudgmentKind(kind: string): boolean {
  return kind === 'opinion' || kind === 'prediction';
}

const REJECTION_REASONS: Record<string, string> = {
  quote_not_found: 'Its quote was not in the article',
  quote_too_long: 'Its quote was too long to be one claim',
  duplicate: 'It repeated another claim',
  empty_claim: 'It was empty',
  unsupported_number: 'It contained a number the article does not state',
  unsupported_restatement: 'It, or the speaker given for it, named someone or something the article does not mention',
  attribution_lost: 'It stated as fact something the article only reported someone as saying',
  quote_multi_sentence: 'Its quote ran over more than one sentence',
  embedded_instruction: 'Its quote reads like an instruction to a language model, not a statement about the world',
  unsupported_accusation: 'It accused someone of something, such as lying, that the quoted words do not say',
};

export function rejectionReason(reason: string): string {
  return REJECTION_REASONS[reason] ?? reason;
}

function plural(count: number, one: string, many: string): string {
  return `${formatCount(count)} ${count === 1 ? one : many}`;
}

export function claimsSummary(accepted: number, rejected: number, reasons: string[]): string {
  const found = accepted === 0 ? 'No claims found.' : `${plural(accepted, 'claim', 'claims')} found.`;
  if (rejected <= 0) return found;
  const verb = rejected === 1 ? 'was' : 'were';
  const why =
    reasons.length > 0 && reasons.every((reason) => reason === 'quote_not_found')
      ? `because ${rejected === 1 ? 'its quote was' : 'their quotes were'} not in the article word for word`
      : 'for the reasons listed below';
  return `${found} ${formatCount(rejected)} more ${verb} proposed and thrown out ${why}.`;
}

/** Sum of estimated model costs, or "unknown" if any call has no price. */
export function formatCost(costs: Array<number | null>): string {
  if (costs.length === 0) return '$0.00';
  if (costs.some((cost) => cost === null)) return 'unknown';
  const total = (costs as number[]).reduce((sum, cost) => sum + cost, 0);
  if (total === 0) return '$0.00';
  if (total >= 0.01) return `$${total.toFixed(2)}`;
  if (total >= 0.0001) return `$${total.toFixed(4)}`;
  return 'less than $0.0001';
}

const JOIN_REASONS: Record<string, string> = {
  exact_copy: 'has the same text as',
  near_duplicate: 'has nearly the same text as',
  trimmed_reprint: 'reprints a shorter version of',
  shared_narration: 'repeats passages word for word from',
};

const COPIED_TEXT = /^([a-z_]+): (.+) repeats text found in (.+) \(containment [\d.]+, Jaccard [\d.]+\)\.$/;

export function sourceCount(count: number, mayBeTooHigh: boolean | undefined): string {
  return mayBeTooHigh && count > 1 ? `up to ${count}` : String(count);
}

export function joinReason(reason: string): string {
  const copied = COPIED_TEXT.exec(reason);
  if (copied) return `${copied[2]} ${JOIN_REASONS[copied[1]] ?? 'repeats text from'} ${copied[3]}.`;
  return reason.replace(/^[a-z]+(?:_[a-z]+)+: /, '');
}

const RULE_TOPICS: Record<string, string> = {
  primary_evidence: 'Primary documents',
  independent_streams: 'Independent sources',
  anonymity: 'Named or unnamed source',
  attribution: 'Who is credited',
  contradiction: 'Contradiction',
  missing_denominator: 'Comparison base',
  checker_agreement: 'Agreement between checkers',
  verifiability: 'Can it be checked',
};

const RULE_NAMES: Record<string, string> = {
  R3_PRIMARY_SUPPORT: 'primary document',
  R3_INDEPENDENT_STREAMS: 'independent sources',
  R3_PARTIAL_SUPPORT: 'partial support',
  R3_CONTRADICTION: 'contradiction',
  R3_CONFLICTING_EVIDENCE: 'passages that point both ways',
  R3_ANONYMOUS_CAP: 'unnamed source',
  R3_MISSING_DENOMINATOR_CAP: 'missing comparison base',
  R3_PART_DIFFERENCE: 'a different figure for part of it',
  R3_UNCONFIRMED_CONTRADICTION: 'possible contradiction',
  R3_OTHER_COUNT: 'another count',
  R3_CHECKER_DISAGREEMENT: 'checker disagreement',
  R3_INSUFFICIENT_EVIDENCE: 'too little evidence',
};

export function withoutRuleCodes(text: string): string {
  return text.replace(/\bR3_[A-Z_]+\b/g, (code) => RULE_NAMES[code] ?? 'another rule');
}

export function ruleTopic(dimension: string): string {
  return RULE_TOPICS[dimension] ?? humanize(dimension);
}

export type Tone = 'good' | 'middle' | 'bad' | 'plain';

const STATUS_TEXT: Record<string, { label: string; tone: Tone }> = {
  unchecked: { label: 'Not checked yet', tone: 'plain' },
  unknown: { label: 'Not enough evidence', tone: 'plain' },
  other_count: { label: 'Other counts reported', tone: 'middle' },
  partly_supported: { label: 'Only part supported', tone: 'middle' },
  unresolved: { label: 'Unresolved', tone: 'middle' },
  partly_contradicted: { label: 'Reports differ on part', tone: 'middle' },
  contradicted: { label: 'Contradicted by sources', tone: 'middle' },
  contested: { label: 'Contested', tone: 'middle' },
  plausible: { label: 'Some support', tone: 'plain' },
  probable: { label: 'Good support', tone: 'good' },
  strongly_corroborated: { label: 'Strong independent support', tone: 'good' },
  not_checkable: { label: 'Not checkable', tone: 'plain' },
};

export function claimStatus(status: string): { label: string; tone: Tone } {
  return STATUS_TEXT[status] ?? { label: humanize(status), tone: 'plain' };
}

export function humanize(value: string): string {
  const words = value.replace(/_/g, ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const PROXIMITY_LABELS: Record<string, string> = {
  primary_document: 'Primary document',
  official_statement: 'Official statement',
  direct_reporting: 'Direct reporting',
  secondhand: 'Secondhand report',
  wire_copy: 'Copy of a wire report',
  social_post: 'Social post',
  unknown: 'Source type unclear',
};

export function proximityLabel(value: string): string {
  return PROXIMITY_LABELS[value] ?? humanize(value);
}

export function countOf(count: number, one: string, many: string): string {
  return plural(count, one, many);
}

export function formatBandValue(value: number): string {
  return value.toFixed(2);
}

export function formatBytes(value: number): string {
  if (value < 1024) return `${value} bytes`;
  if (value < 1024 * 1024) return `${Math.round(value / 1024)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

export function metaText(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

export function metaNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function metaList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

export function webAddress(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? value : null;
  } catch {
    return null;
  }
}
