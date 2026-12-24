'use client';

import { useState } from 'react';
import { ClaimCard, type RelatedDocuments } from './ClaimCard';
import { claimStatus, countOf } from './format';
import type { ChallengeTarget, DocumentBriefing, ExtractionRun, ScoredClaim } from './types';
import styles from './inspect.module.css';

const LIMITS_SHOWN = 3;
const CLAIMS_ALWAYS_SHOWN = 5;
const QUESTIONS_SHOWN = 5;

function hasPassages(claim: ScoredClaim): boolean {
  const quoted = claim.supporting_quotes.length + claim.contradicting_quotes.length + claim.conflicting_quotes.length + (claim.disputed_quotes?.length ?? 0);
  return quoted + (claim.skipped_passages?.length ?? 0) + (claim.related_quotes?.length ?? 0) > 0;
}

function statusCounts(briefing: DocumentBriefing): string {
  const counts = new Map<string, number>();
  for (const claim of briefing.scored_claims) {
    const label = claimStatus(claim.status).label.toLowerCase();
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return Array.from(counts, ([label, count]) => `${count} ${label}`).join(', ');
}

export function BriefingSection({
  briefing,
  run,
  related,
  inProgress,
  onChallenge,
}: {
  briefing: DocumentBriefing;
  run: ExtractionRun | null;
  related: RelatedDocuments;
  inProgress: boolean;
  onChallenge: (target: ChallengeTarget) => void;
}) {
  const { total_articles: total, independent_evidence_streams: streams } = briefing.independence_summary;
  const claims = briefing.scored_claims;
  const [showAll, setShowAll] = useState(false);
  const folded = claims.filter((claim, index) => index >= CLAIMS_ALWAYS_SHOWN && !hasPassages(claim)).length;
  const shown = briefing.limitations.slice(0, LIMITS_SHOWN);
  const rest = briefing.limitations.slice(LIMITS_SHOWN);
  const signals = new Map((briefing.coverage_matrix?.rows ?? []).map((row) => [row.claim_id, row.signals.map((item) => item.text)]));
  const details = new Map((run?.claims ?? []).map((claim) => [claim.claim_id, claim]));

  return (
    <section className={styles.section} aria-labelledby="briefing-heading">
      <h2 id="briefing-heading" className={styles.sectionTitle}>
        Claims and evidence
      </h2>

      <dl className={styles.tally}>
        <div className={styles.tallyItem}>
          <dt>{claims.length === 1 ? 'Claim' : 'Claims'}</dt>
          <dd>{claims.length}</dd>
        </div>
        <div className={styles.tallyItem}>
          <dt>{total === 1 ? 'Article read' : 'Articles read'}</dt>
          <dd>{total}</dd>
        </div>
        <div className={styles.tallyItem}>
          <dt>{streams === 1 ? 'Independent source' : 'Independent sources'}</dt>
          <dd>{streams ?? 'Not known'}</dd>
        </div>
      </dl>
      <p className={styles.muted}>
        {claims.length > 0 ? `By claim: ${statusCounts(briefing)}. ` : ''}
        Both counts include this article. Copies of one report count as one source. A confidence band is what fixed
        rules give the evidence found, not the chance that a claim is right.
      </p>

      {inProgress ? (
        <p className={`${styles.badge} ${styles.toneMiddle}`}>
          <span className={styles.badgeLabel}>Still working</span> These are the claims so far. The evidence is not in yet.
        </p>
      ) : null}

      <div className={`${styles.callout} ${styles.calloutPlain}`} role="note">
        <p className={styles.calloutTitle}>Read this alongside the results</p>
        <p>{briefing.notice}</p>
        <ul className={styles.plainList}>
          {shown.map((limit) => (
            <li key={limit}>{limit}</li>
          ))}
        </ul>
        {rest.length > 0 ? (
          <details className={styles.tech}>
            <summary className={styles.techSummary}>{countOf(rest.length, 'more limit', 'more limits')}</summary>
            <ul className={styles.plainList}>
              {rest.map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>

      {claims.length > 0 ? (
        <ol className={styles.claimList}>
          {claims.map((claim, index) => (!showAll && index >= CLAIMS_ALWAYS_SHOWN && !hasPassages(claim) ? null : (
            <ClaimCard
              key={claim.claim_id}
              claim={claim}
              number={index + 1}
              otherAccounts={total - 1}
              signals={signals.get(claim.claim_id) ?? []}
              detail={details.get(claim.claim_id)}
              ruleVersion={briefing.rule_version}
              related={related}
              onChallenge={onChallenge}
            />
          )))}
        </ol>
      ) : (
        <div className={styles.empty}>
          <p className={styles.emptyTitle}>No claims to show</p>
          <p>
            Lumen found nothing in this text that it could tie to an exact quote. Short posts, questions and opinion can
            end up here. That says nothing about whether the text is reliable.
          </p>
        </div>
      )}

      {folded > 0 ? (
        <button
          type="button"
          className={`${styles.button} ${styles.secondaryButton}`}
          aria-expanded={showAll}
          onClick={() => setShowAll(!showAll)}
        >
          {showAll
            ? 'Show fewer claims'
            : `Show ${countOf(folded, 'more claim', 'more claims')} with no passage to show`}
        </button>
      ) : null}

      {briefing.unresolved_questions.length > 0 ? (
        <div className={styles.card}>
          <h3 className={styles.panelTitle}>Still open</h3>
          <ul className={styles.plainList}>
            {briefing.unresolved_questions.slice(0, QUESTIONS_SHOWN).map((question) => (
              <li key={question}>{question}</li>
            ))}
          </ul>
          {briefing.unresolved_questions.length > QUESTIONS_SHOWN ? (
            <details className={styles.tech}>
              <summary className={styles.techSummary}>
                {countOf(briefing.unresolved_questions.length - QUESTIONS_SHOWN, 'more question', 'more questions')}
              </summary>
              <ul className={styles.plainList}>
                {briefing.unresolved_questions.slice(QUESTIONS_SHOWN).map((question) => (
                  <li key={question}>{question}</li>
                ))}
              </ul>
            </details>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
