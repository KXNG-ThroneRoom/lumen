'use client';

import { useEffect, useRef, useState } from 'react';
import { ClaimCard, type RelatedDocuments } from './ClaimCard';
import { claimStatus, countOf } from './format';
import { LimitsNote, Tally } from './GlanceSection';
import { forecastMayDiffer, groupQuestions, orderClaims, reportsDiffer, shownFirst, type OpenQuestion } from './glance';
import type { ChallengeTarget, DocumentBriefing, ExtractionRun } from './types';
import styles from './inspect.module.css';

const CLAIMS_SHOWN = 5;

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
  const claims = briefing.scored_claims;
  const [showAll, setShowAll] = useState(false);
  const list = useRef<HTMLUListElement | null>(null);
  const toggle = useRef<HTMLButtonElement | null>(null);
  const toggled = useRef(false);
  const ordered = orderClaims(claims);
  const first = shownFirst(ordered, CLAIMS_SHOWN, briefing.document.title ?? '');
  const listed = showAll ? ordered : first;
  const firstHidden = ordered.findIndex((item) => !first.includes(item));
  const alwaysShown = ordered.some(({ claim }) => reportsDiffer(claim) || forecastMayDiffer(claim));
  const signals = new Map((briefing.coverage_matrix?.rows ?? []).map((row) => [row.claim_id, row.signals.map((item) => item.text)]));
  const details = new Map((run?.claims ?? []).map((claim) => [claim.claim_id, claim]));

  useEffect(() => {
    if (!toggled.current) return;
    toggled.current = false;
    if (showAll) list.current?.children[firstHidden]?.querySelector('summary')?.focus();
    else toggle.current?.scrollIntoView({ block: 'center' });
  }, [showAll, firstHidden]);

  return (
    <section className={styles.section} aria-labelledby="claims-heading">
      <h2 id="claims-heading" className={styles.sectionTitle}>
        Claims and evidence
      </h2>

      {inProgress ? (
        <>
          <p className={`${styles.badge} ${styles.toneMiddle}`}>
            <span className={styles.badgeLabel}>Still working</span> These are the claims so far. The evidence is not in yet.
          </p>
          <Tally briefing={briefing} />
          <LimitsNote briefing={briefing} />
        </>
      ) : null}

      {claims.length > 0 ? (
        <>
          <p className={styles.muted}>
            {`${statusCounts(briefing)}. `}
            Claims are in the article&apos;s order.
            {firstHidden >= 0 ? ' Shown first: claims that can be checked before others, then those closest to the headline.' : ''}
            {alwaysShown ? ' Those where reports differ, or may differ, always show.' : ''}{' '}
            “For” and “against” count independent sources.
          </p>
          <ul className={styles.claimRows} ref={list}>
            {listed.map(({ claim, number }) => (
              <ClaimCard
                key={claim.claim_id}
                claim={claim}
                number={number}
                otherAccounts={briefing.independence_summary.total_articles - 1}
                signals={signals.get(claim.claim_id) ?? []}
                detail={details.get(claim.claim_id)}
                ruleVersion={briefing.rule_version}
                related={related}
                onChallenge={onChallenge}
              />
            ))}
          </ul>
        </>
      ) : (
        <div className={styles.empty}>
          <p className={styles.emptyTitle}>No claims to show</p>
          <p>
            Lumen found nothing in this text that it could tie to an exact quote. Short posts, questions and opinion can
            end up here. That says nothing about whether the text is reliable.
          </p>
        </div>
      )}

      {firstHidden >= 0 ? (
        <button
          type="button"
          ref={toggle}
          className={`${styles.button} ${styles.secondaryButton}`}
          aria-expanded={showAll}
          onClick={() => {
            toggled.current = true;
            setShowAll(!showAll);
          }}
        >
          {showAll
            ? 'Show fewer claims'
            : `Show all ${countOf(claims.length, 'claim', 'claims')}`}
        </button>
      ) : null}
    </section>
  );
}

function named(numbers: number[]): string {
  return `${numbers.slice(0, -1).join(', ')} and ${numbers[numbers.length - 1]}`;
}

function Question({ question: { ask, claims } }: { question: OpenQuestion }) {
  if (claims.length === 0) return <li>{ask}</li>;
  if (claims.length === 1) return <li>{`Claim ${claims[0]}: ${ask}`}</li>;
  return (
    <li>
      <strong>{`${countOf(claims.length, 'claim', 'claims')}: `}</strong>
      {ask}
      <span className={styles.muted}>{` (Claims ${named(claims)}.)`}</span>
    </li>
  );
}

export function OpenQuestions({ questions: asked }: { questions: string[] }) {
  const questions = groupQuestions(asked);
  if (questions.length === 0) return null;
  return (
    <section className={styles.section} aria-labelledby="open-heading">
      <h2 id="open-heading" className={styles.sectionTitle}>
        Still open
      </h2>
      <details className={styles.textDetails}>
        <summary className={styles.summaryButton}>{countOf(questions.length, 'open question', 'open questions')}</summary>
        <div className={styles.panelBody}>
          <ul className={styles.plainList}>
            {questions.map((question) => (
              <Question key={question.ask} question={question} />
            ))}
          </ul>
        </div>
      </details>
    </section>
  );
}
