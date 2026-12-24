import type { ClaimStatus, DocumentBriefing, ScoredClaim } from './types';

export type NumberedClaim = { claim: ScoredClaim; number: number };

export type Glance = {
  claims: number;
  articles: number;
  independentSources: number | null;
  sourcesMayBeTooHigh: boolean;
  compared: boolean;
  onlySharedOrigin: boolean;
  differing: number;
  forecastsMayDiffer: number;
  possiblyDiffering: number;
  otherCounts: number;
  checkersDisagree: number;
  openByStatus: Array<{ status: string; count: number }>;
  notCheckable: number;
  openQuestions: number;
  detailsListed: number;
  detailsNotListed: number;
  nothingOpen: boolean;
  searchNotes: number;
};

const STATUS_GROUPS: Record<ClaimStatus, 'open' | 'supported' | 'not_checkable'> = {
  contested: 'open',
  partly_contradicted: 'open',
  other_count: 'open',
  partly_supported: 'open',
  unresolved: 'open',
  contradicted: 'open',
  unknown: 'open',
  unchecked: 'open',
  plausible: 'supported',
  probable: 'supported',
  strongly_corroborated: 'supported',
  not_checkable: 'not_checkable',
};

function countOpen(claims: ScoredClaim[]): Glance['openByStatus'] {
  const counts = new Map<string, number>(Object.keys(STATUS_GROUPS).map((status) => [status, 0]));
  for (const { status } of claims) counts.set(status, (counts.get(status) ?? 0) + 1);
  return Array.from(counts, ([status, count]) => ({ status, count })).filter(
    ({ status, count }) => count > 0 && (STATUS_GROUPS[status as ClaimStatus] ?? 'open') === 'open',
  );
}

export function isForecast(claim: ScoredClaim): boolean {
  return claim.verifiability === 'not_checkable_future';
}

function hasDifferingPassage(claim: ScoredClaim): boolean {
  const firmlyAgainst = claim.contradicting_quotes.filter((item) => item.difference !== 'unconfirmed').length;
  return firmlyAgainst + claim.conflicting_quotes.length + (claim.partly_contradicting_quotes?.length ?? 0) > 0;
}

export function reportsDiffer(claim: ScoredClaim): boolean {
  return !isForecast(claim) && (claim.status === 'contested' || hasDifferingPassage(claim));
}

export function forecastMayDiffer(claim: ScoredClaim): boolean {
  return isForecast(claim) && (hasDifferingPassage(claim) || claim.contradicting_quotes.length > 0);
}

export function reportsMayDiffer(claim: ScoredClaim): boolean {
  return !isForecast(claim) && !reportsDiffer(claim) && claim.contradicting_quotes.length > 0;
}

export function givesOtherCount(claim: ScoredClaim): boolean {
  return !isForecast(claim) && !reportsDiffer(claim) && !reportsMayDiffer(claim) && Boolean(claim.other_count_note);
}

export function alwaysShown(claim: ScoredClaim): boolean {
  return reportsDiffer(claim) || reportsMayDiffer(claim) || forecastMayDiffer(claim) || givesOtherCount(claim);
}

export function orderClaims(claims: ScoredClaim[]): NumberedClaim[] {
  return claims.map((claim, index) => ({ claim, number: index + 1 }));
}

const COMMON_WORDS = new Set(
  'the and for its with from that this than more has have are was were will after over into says said new not but who his her their how why what may can'.split(
    ' ',
  ),
);

function headlineWords(text: string): Set<string> {
  const words: string[] = text.replace(/['\u2019]s\b/g, '').match(/[\p{L}\p{N}]+/gu) ?? [];
  return new Set(
    words
      .filter((word) => (word.length >= 3 || /^\p{Lu}{2}$/u.test(word)) && !COMMON_WORDS.has(word.toLowerCase()))
      .map((word) => word.toLowerCase().slice(0, 5)),
  );
}

export function byImportance(ordered: NumberedClaim[], headline: string): NumberedClaim[] {
  const wanted = Array.from(headlineWords(headline));
  const weight = ({ claim }: NumberedClaim): number => {
    const stated = headlineWords(claim.text ?? '');
    const shared = wanted.filter((word) => stated.has(word)).length;
    const checkable = claim.status !== 'not_checkable' && !claim.verifiability?.startsWith('not_checkable');
    return (wanted.length > 0 ? shared / wanted.length : 0) + (checkable ? 2 : 0);
  };
  return [...ordered].sort((left, right) => weight(right) - weight(left) || left.number - right.number);
}

export function shownFirst(ordered: NumberedClaim[], limit: number, headline = ''): NumberedClaim[] {
  const leading = new Set(byImportance(ordered, headline).slice(0, limit));
  return ordered.filter((item) => leading.has(item) || alwaysShown(item.claim));
}

export function shortened(text: string, limit = 110): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= limit) return clean;
  const cut = clean.slice(0, limit + 1);
  const space = cut.lastIndexOf(' ');
  return `${cut.slice(0, space > limit / 2 ? space : limit).replace(/[.,;:]$/, '')}\u2026`;
}

export type Difference = {
  claim: string;
  passage: string | null;
  documentId: string | null;
  bothWays: boolean;
  sharedOrigin: boolean;
  forecast: boolean;
  possible?: boolean;
  note?: string;
};

export function differences(claims: ScoredClaim[], headline: string, limit: number): Difference[] {
  const differing = orderClaims(claims).filter(({ claim }) => alwaysShown(claim));
  return byImportance(differing, headline)
    .slice(0, limit)
    .map(({ claim }) => {
      const firm = [...claim.contradicting_quotes.filter((item) => item.difference !== 'unconfirmed'), ...claim.conflicting_quotes];
      const part = claim.partly_contradicting_quotes ?? [];
      const found = [firm, part, claim.contradicting_quotes].find((items) => items.length > 0) ?? [];
      const passage = found.find((item) => !item.same_stream_as_article) ?? found[0];
      const figures = passage?.difference === 'part' ? passage.difference_note?.split('. ')[0].replace(/\.$/, '') : null;
      const note = [figures ? `${figures}.` : null, claim.other_count_note].filter(Boolean).join(' ');
      return {
        ...(note ? { note } : {}),
        ...(passage?.difference === 'unconfirmed' ? { possible: true } : {}),
        claim: shortened(claim.text),
        passage: passage ? shortened(passage.quote) : null,
        documentId: passage?.document_id ?? null,
        bothWays: passage ? claim.conflicting_quotes.includes(passage) : false,
        sharedOrigin: Boolean(passage?.same_stream_as_article),
        forecast: isForecast(claim),
      };
    });
}

export type OpenQuestion = { ask: string; claims: number[] };

export function groupQuestions(questions: string[]): OpenQuestion[] {
  const groups = new Map<string, OpenQuestion>();
  for (const question of questions) {
    const match = /^Claims? (\d+(?:(?:, | and )\d+)*): ([\s\S]+)$/.exec(question);
    const ask = match ? match[2] : question;
    const claims = match ? match[1].split(/, | and /).map(Number) : [];
    const known = groups.get(ask);
    if (known) known.claims.push(...claims);
    else groups.set(ask, { ask, claims });
  }
  return Array.from(groups.values());
}

export type OpenSummary = { claim: string | null; reasons: Array<{ reason: string; claims: number }> };

export function openSummary(claims: ScoredClaim[], questions: string[], headline: string, limit: number): OpenSummary {
  const open = orderClaims(claims).filter(
    ({ claim }) => !isForecast(claim) && (STATUS_GROUPS[claim.status] ?? 'open') === 'open',
  );
  const leading = byImportance(open, headline)[0];
  const reasons = groupQuestions(questions)
    .filter((group) => group.claims.length > 0)
    .sort((left, right) => right.claims.length - left.claims.length)
    .slice(0, limit)
    .map((group) => ({ reason: /^[^.?]*[.?]?/.exec(group.ask)?.[0] ?? group.ask, claims: group.claims.length }));
  return { claim: leading ? shortened(leading.claim.text) : null, reasons };
}

export function searchGaps(warnings: string[]): string[] {
  const has = (pattern: RegExp) => warnings.some((warning) => pattern.test(warning));
  const unread = warnings.filter((warning) => warning.startsWith('Could not read ')).length;
  const found: string[] = [];
  if (has(/^The search found no other report on this story/)) found.push('the search found no other report it could open');
  if (has(/ search failed: | was not used: /)) found.push('a search service did not answer');
  if (unread > 0) found.push(`${unread} ${unread === 1 ? 'page' : 'pages'} found could not be read`);
  if (has(/do not reveal the publisher/)) found.push('some search links were not opened');
  if (has(/stream count may be too high/)) found.push('the count of independent sources may be too high');
  if (has(/counted under older rules/)) found.push('the sources were counted under older rules');
  if (has(/No related coverage has been compared/)) found.push('no other report was compared');
  return found;
}

export function summarize(briefing: DocumentBriefing): Glance {
  const claims = briefing.scored_claims;
  const { total_articles: articles, independent_evidence_streams: independentSources, warnings } = briefing.independence_summary;
  const openByStatus = countOpen(claims);
  const notCheckable = claims.filter((claim) => claim.status === 'not_checkable').length;
  const openQuestions = groupQuestions(briefing.unresolved_questions).length;
  return {
    claims: claims.length,
    articles,
    independentSources,
    sourcesMayBeTooHigh: briefing.independence_summary.streams_may_be_too_high === true,
    compared: articles > 1,
    onlySharedOrigin: articles > 1 && independentSources === 1,
    differing: claims.filter(reportsDiffer).length,
    possiblyDiffering: claims.filter(reportsMayDiffer).length,
    otherCounts: claims.filter(givesOtherCount).length,
    forecastsMayDiffer: claims.filter(forecastMayDiffer).length,
    checkersDisagree: claims.filter((claim) => (claim.disputed_quotes?.length ?? 0) > 0).length,
    openByStatus,
    notCheckable,
    openQuestions,
    detailsListed: briefing.unmentioned_details?.details.length ?? 0,
    detailsNotListed: briefing.unmentioned_details?.details_not_listed ?? 0,
    nothingOpen: openByStatus.length + notCheckable + openQuestions === 0,
    searchNotes: warnings.length,
  };
}
