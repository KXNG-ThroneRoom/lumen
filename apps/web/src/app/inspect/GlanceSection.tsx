'use client';

import type { ReactNode } from 'react';
import { claimStatus, countOf } from './format';
import { summarize, type Glance } from './glance';
import type { BackgroundContext, DocumentBriefing, UnmentionedDetails } from './types';
import styles from './inspect.module.css';

const TOPICS_NAMED = 2;

function differText(glance: Glance): string {
  const parts: string[] = [];
  if (glance.differing > 0) parts.push(countOf(glance.differing, 'claim', 'claims'));
  if (glance.possiblyDiffering > 0) parts.push(`possibly ${countOf(glance.possiblyDiffering, 'claim', 'claims')}`);
  if (glance.otherCounts > 0) parts.push(`another count that can also be true for ${countOf(glance.otherCounts, 'claim', 'claims')}`);
  if (glance.forecastsMayDiffer > 0) {
    parts.push(`possibly ${countOf(glance.forecastsMayDiffer, 'forecast', 'forecasts')}`);
  }
  if (parts.length > 0) return `${parts.join(', and ')}.`;
  if (!glance.compared) return 'Not known. No other report was compared.';
  if (glance.onlySharedOrigin) return 'Not known. Every report compared shares an origin with this one.';
  return 'None found. That does not mean they agree.';
}

function openText(glance: Glance): string {
  if (glance.openQuestions > 0) return `${countOf(glance.openQuestions, 'open question', 'open questions')}.`;
  if (glance.nothingOpen) return 'No claim is left open by the reports compared. New reports can change that.';
  const parts = glance.openByStatus.map(({ status, count }) => `${count} ${claimStatus(status).label.toLowerCase()}`);
  if (glance.notCheckable > 0) parts.push(`${glance.notCheckable} not checkable`);
  return `${parts.join(', ')}.`;
}

function addedText(found: UnmentionedDetails, glance: Glance): string {
  if (found.status !== 'compared') return 'Not compared with other reports.';
  if (glance.detailsListed === 0) return 'No extra detail was picked out from other reports.';
  const more = glance.detailsNotListed > 0 ? ` ${glance.detailsNotListed} more did not fit the list.` : '';
  return `${countOf(glance.detailsListed, 'detail', 'details')} not found here.${more}`;
}

function historyText(context: BackgroundContext): string {
  const named = context.topics.slice(0, TOPICS_NAMED).map((topic) => topic.title);
  const more = context.topics.length - named.length;
  if (named.length === 0) return 'No background is shown.';
  return `${named.join('; ')}${more > 0 ? `; and ${more} more` : ''} (${context.source}).`;
}

function Row({ target, title, children }: { target: string; title: string; children: ReactNode }) {
  return (
    <li>
      <a href={`#${target}`} className={styles.glanceLink}>
        <span className={styles.glanceTitle}>{title}</span>:{' '}
        <span className={styles.glanceText}>{children}</span>
      </a>
    </li>
  );
}

export function LimitsNote({ briefing }: { briefing: DocumentBriefing }) {
  return (
    <div role="note" className={styles.glanceNote}>
      <p>{briefing.notice}</p>
      <p>
        A confidence band is not the chance that a claim is right. Only the reports listed here were compared.
        {briefing.model_assisted ? ' A language model listed the claims and helped sort passages, and it can misread them.' : ''}
      </p>
      <details>
        <summary className={styles.techSummary}>{`All ${countOf(briefing.limitations.length, 'limit', 'limits')} of this result`}</summary>
        <ul className={styles.plainList}>
          {briefing.limitations.map((limit) => (
            <li key={limit}>{limit}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

export function Tally({ briefing }: { briefing: DocumentBriefing }) {
  const glance = summarize(briefing);
  return (
    <>
      <dl className={styles.tally}>
        <div className={styles.tallyItem}>
          <dt>{glance.claims === 1 ? 'Claim' : 'Claims'}</dt>
          <dd>{glance.claims}</dd>
        </div>
        <div className={styles.tallyItem}>
          <dt>{glance.articles === 1 ? 'Article read' : 'Articles read'}</dt>
          <dd>{glance.articles}</dd>
        </div>
        <div className={styles.tallyItem}>
          <dt>{glance.independentSources === 1 ? 'Independent source' : 'Independent sources'}</dt>
          <dd>{glance.independentSources ?? 'Not known'}</dd>
        </div>
      </dl>
      <p className={styles.muted}>
        Counts include this article. <strong className={styles.statusLabel}>Nothing here rates it as a whole.</strong>
      </p>
    </>
  );
}

export function GlanceSection({ briefing }: { briefing: DocumentBriefing }) {
  const glance = summarize(briefing);
  const found = briefing.unmentioned_details;
  const context = briefing.background;
  return (
    <section className={styles.card} aria-labelledby="glance-heading">
      <h2 id="glance-heading" className={styles.panelTitle}>
        At a glance
      </h2>
      <Tally briefing={briefing} />
      <ul className={styles.glanceList}>
        {glance.claims > 0 ? (
          <Row target="claims-heading" title="Where reports differ">
            {differText(glance)}
            {glance.checkersDisagree > 0
              ? ` Checkers disagree on a passage for ${countOf(glance.checkersDisagree, 'claim', 'claims')}.`
              : ''}
          </Row>
        ) : null}
        {found ? (
          <Row target="unmentioned-heading" title="What others add">
            {addedText(found, glance)}
          </Row>
        ) : null}
        {glance.claims > 0 ? (
          <Row target={briefing.unresolved_questions.length > 0 ? 'open-heading' : 'claims-heading'} title="Still open">
            {openText(glance)}
          </Row>
        ) : null}
        {context ? (
          <Row target="background-heading" title="History">
            {historyText(context)}
          </Row>
        ) : null}
        {glance.searchNotes > 0 ? (
          <Row target="sources-heading" title="Gaps">
            {`${countOf(glance.searchNotes, 'note', 'notes')} on the search and source count.`}
          </Row>
        ) : null}
      </ul>
      <LimitsNote briefing={briefing} />
    </section>
  );
}
