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
  return claim.contradicting_quotes.length + claim.conflicting_quotes.length > 0;
}

export function reportsDiffer(claim: ScoredClaim): boolean {
  return !isForecast(claim) && (claim.status === 'contested' || hasDifferingPassage(claim));
}

export function forecastMayDiffer(claim: ScoredClaim): boolean {
  return isForecast(claim) && hasDifferingPassage(claim);
}

export function orderClaims(claims: ScoredClaim[]): NumberedClaim[] {
  return claims.map((claim, index) => ({ claim, number: index + 1 }));
}

export function shownFirst(ordered: NumberedClaim[], limit: number): NumberedClaim[] {
  return ordered.filter(({ claim }, index) => index < limit || reportsDiffer(claim) || forecastMayDiffer(claim));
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
    sourcesMayBeTooHigh: briefing.independence_summary.streams_may_be_too_high === true,
    compared: articles > 1,
    onlySharedOrigin: articles > 1 && independentSources === 1,
    differing: claims.filter(reportsDiffer).length,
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
