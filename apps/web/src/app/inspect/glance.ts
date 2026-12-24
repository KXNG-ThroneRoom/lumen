import type { DocumentBriefing, ScoredClaim } from './types';

export type NumberedClaim = { claim: ScoredClaim; number: number };

export type Glance = {
  claims: number;
  articles: number;
  independentSources: number | null;
  compared: boolean;
  onlySharedOrigin: boolean;
  differing: number;
  forecastsMayDiffer: number;
  checkersDisagree: number;
  openByStatus: Array<{ status: string; count: number }>;
  notCheckable: number;
  searchNotes: number;
};

const OPEN_STATUSES = ['unresolved', 'unknown', 'unchecked'];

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

function claimRank(claim: ScoredClaim): number {
  if (reportsDiffer(claim)) return 0;
  if (forecastMayDiffer(claim)) return 1;
  if ((claim.disputed_quotes?.length ?? 0) + (claim.skipped_passages?.length ?? 0) > 0) return 2;
  if (claim.supporting_quotes.length > 0) return 3;
  if ((claim.related_quotes?.length ?? 0) > 0) return 4;
  return claim.status === 'not_checkable' ? 6 : 5;
}

export function orderClaims(claims: ScoredClaim[]): NumberedClaim[] {
  return claims
    .map((claim, index) => ({ claim, number: index + 1 }))
    .sort((left, right) => claimRank(left.claim) - claimRank(right.claim) || left.number - right.number);
}

export function summarize(briefing: DocumentBriefing): Glance {
  const claims = briefing.scored_claims;
  const { total_articles: articles, independent_evidence_streams: independentSources, warnings } = briefing.independence_summary;
  const openByStatus = OPEN_STATUSES.map((status) => ({
    status,
    count: claims.filter((claim) => claim.status === status).length,
  })).filter((item) => item.count > 0);
  return {
    claims: claims.length,
    articles,
    independentSources,
    compared: articles > 1,
    onlySharedOrigin: articles > 1 && independentSources === 1,
    differing: claims.filter(reportsDiffer).length,
    forecastsMayDiffer: claims.filter(forecastMayDiffer).length,
    checkersDisagree: claims.filter((claim) => (claim.disputed_quotes?.length ?? 0) > 0).length,
    openByStatus,
    notCheckable: claims.filter((claim) => claim.status === 'not_checkable').length,
    searchNotes: warnings.length,
  };
}
