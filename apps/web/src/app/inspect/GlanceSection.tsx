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
  if (glance.forecastsMayDiffer > 0) {
    parts.push(`possibly ${countOf(glance.forecastsMayDiffer, 'forecast', 'forecasts')}`);
  }
  if (parts.length > 0) return `${parts.join(', and ')}.`;
  if (!glance.compared) return 'Not known. No other report was compared.';
  if (glance.onlySharedOrigin) return 'Not known. Every report compared shares an origin with this one.';
  return 'None found. That does not mean they agree.';
}

function openText(glance: Glance): string {
  const parts = glance.openByStatus.map(({ status, count }) => `${count} ${claimStatus(status).label.toLowerCase()}`);
  if (glance.notCheckable > 0) parts.push(`${glance.notCheckable} not checkable`);
  return parts.length > 0 ? `${parts.join(', ')}.` : 'No claim is left open by the reports compared. New reports can change that.';
}

function addedText(found: UnmentionedDetails): string {
  if (found.status !== 'compared') return 'Not compared with other reports.';
  const count = found.details.length + found.details_not_listed;
  if (count === 0) return 'No extra detail was picked out from other reports.';
  return `${countOf(count, 'detail', 'details')} not found here.`;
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
      <p>
        {briefing.model_assisted ? 'A language model listed the claims and helped sort passages, and it can misread them. ' : ''}
        Fixed rules made these counts. Copies of one report count as one source. Other coverage may exist.
      </p>
      <details>
        <summary className={styles.techSummary}>{`All ${countOf(briefing.limitations.length, 'limit', 'limits')} of this result`}</summary>
        <p>{briefing.notice}</p>
        <ul className={styles.plainList}>
          {briefing.limitations.map((limit) => (
            <li key={limit}>{limit}</li>
          ))}
        </ul>
      </details>
    </div>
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
            {addedText(found)}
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
