import type { ClaimStatus, DocumentBriefing, ScoredClaim } from './types';

export type NumberedClaim = { claim: ScoredClaim; number: number };

export type Glance = {
  claims: number;
  articles: number;
  independentSources: number | null;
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

function alwaysShown(claim: ScoredClaim): boolean {
  return reportsDiffer(claim) || reportsMayDiffer(claim) || forecastMayDiffer(claim) || givesOtherCount(claim);
}

export function orderClaims(claims: ScoredClaim[]): NumberedClaim[] {
  return claims.map((claim, index) => ({ claim, number: index + 1 }));
}

export function shownFirst(ordered: NumberedClaim[], limit: number): NumberedClaim[] {
  return ordered.filter(({ claim }, index) => index < limit || alwaysShown(claim));
}

export function summarize(briefing: DocumentBriefing): Glance {
  const claims = briefing.scored_claims;
  const { total_articles: articles, independent_evidence_streams: independentSources, warnings } = briefing.independence_summary;
  const openByStatus = countOpen(claims);
  const notCheckable = claims.filter((claim) => claim.status === 'not_checkable').length;
  const openQuestions = briefing.unresolved_questions.length;
  return {
    claims: claims.length,
    articles,
    independentSources,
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
