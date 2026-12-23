'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { getDocumentEvents, getLedgerStatus } from './api';
import { ClaimsSection } from './ClaimsSection';
import type { AuditVerification, LedgerEvent, UrlIngestResponse } from './types';
import { describeStep, formatCount, formatPublished, formatTime } from './format';
import styles from './inspect.module.css';

function metaString(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function metaList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

function TechnicalDetails({ event }: { event: LedgerEvent }) {
  const extractorVersion = metaString(event.metadata.extractor_version);
  const extractor = metaString(event.metadata.extractor);
  const resolvedIp = metaString(event.metadata.resolved_ip);
  const redirects = metaList(event.metadata.redirect_chain);
  const rows: Array<[string, string]> = [
    ['Step number in the record', String(event.seq)],
    ['Step fingerprint', event.event_hash],
    ['Previous step fingerprint', event.previous_event_hash],
    ['Input fingerprint', event.input_hash],
    ['Output fingerprint', event.output_hash],
  ];
  if (extractor || extractorVersion) rows.push(['Extractor', [extractor, extractorVersion].filter(Boolean).join(' ')]);
  if (resolvedIp) rows.push(['Server address used', resolvedIp]);
  if (redirects.length > 0) rows.push(['Redirects followed', redirects.join(' → ')]);
  rows.push(['Software version', event.code_version]);

  return (
    <details className={styles.tech}>
      <summary className={styles.techSummary}>Technical details</summary>
      <p className={styles.techReason}>{event.reason}</p>
      <dl className={styles.techList}>
        {rows.map(([label, value]) => (
          <div key={label} className={styles.techRow}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

export function InspectResultView({ data }: { data: UrlIngestResponse }) {
  const { article, document } = data;
  const [events, setEvents] = useState<LedgerEvent[]>(data.audit_events);
  const [ledger, setLedger] = useState<AuditVerification>(data.audit_verification);
  const refreshAbort = useRef<AbortController | null>(null);

  useEffect(() => () => refreshAbort.current?.abort(), []);

  // After a claims step, pull the fresh audit steps and ledger status so the new step shows up.
  const refreshRecord = useCallback(() => {
    refreshAbort.current?.abort();
    const abort = new AbortController();
    refreshAbort.current = abort;
    void getDocumentEvents(document.document_id, abort.signal).then((fresh) => {
      if (fresh && !abort.signal.aborted) setEvents(fresh);
    });
    void getLedgerStatus(abort.signal).then((fresh) => {
      if (fresh && !abort.signal.aborted) setLedger(fresh);
    });
  }, [document.document_id]);
  const title = article.title ?? document.title;
  const publisher = article.site_name ?? document.site_name;
  const authors = article.authors.length > 0 ? article.authors : document.authors;
  const published = article.published_at ?? document.published_at;
  const originalUrl = document.final_url ?? document.requested_url;

  return (
    <div className={styles.result}>
      <article className={styles.card} aria-labelledby="article-title">
        <p className={styles.eyebrow}>Article</p>
        <h2 id="article-title" className={styles.articleTitle}>
          {title ?? 'Untitled page'}
        </h2>

        {data.already_stored ? (
          <p className={styles.badge}>
            <span className={styles.badgeLabel}>Already inspected before</span> This exact page was saved on an earlier
            visit. The steps below include that visit.
          </p>
        ) : null}

        <dl className={styles.facts}>
          <div className={styles.fact}>
            <dt>Publisher</dt>
            <dd>{publisher ?? 'Not stated on the page'}</dd>
          </div>
          <div className={styles.fact}>
            <dt>{authors.length === 1 ? 'Author' : 'Authors'}</dt>
            <dd>{authors.length > 0 ? authors.join(', ') : 'Not stated on the page'}</dd>
          </div>
          <div className={styles.fact}>
            <dt>Published</dt>
            <dd>{published ? formatPublished(published) : 'Not stated on the page'}</dd>
          </div>
          <div className={styles.fact}>
            <dt>Length</dt>
            <dd>{formatCount(article.word_count)} words</dd>
          </div>
        </dl>

        {originalUrl ? (
          <p className={styles.original}>
            <a href={originalUrl} target="_blank" rel="noopener noreferrer" className={styles.link}>
              Open the original article
            </a>
            <span className={styles.urlText}>{originalUrl}</span>
          </p>
        ) : null}

        <p className={styles.note}>
          These details come from the page itself. Lumen has not independently checked them.
        </p>

        <p className={styles.note}>
          Lumen keeps an exact copy for its own checking and shows only short quotes.{' '}
          {originalUrl ? (
            <a href={originalUrl} target="_blank" rel="noopener noreferrer" className={styles.link}>
              Read the full article at the source.
            </a>
          ) : (
            'Read the full article at the source.'
          )}
        </p>

        {article.warnings.length > 0 ? (
          <div className={`${styles.callout} ${styles.toneMiddle}`} role="note">
            <p className={styles.calloutTitle}>
              <span className={styles.badgeLabel}>Heads up</span> Lumen noticed something about this page
            </p>
            <ul className={styles.plainList}>
              {article.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </article>

      <ClaimsSection documentId={document.document_id} onExtracted={refreshRecord} />

      <section className={styles.section} aria-labelledby="steps-heading">
        <h2 id="steps-heading" className={styles.sectionTitle}>
          What Lumen did
        </h2>
        <p className={styles.muted}>Every step Lumen has recorded for this page, oldest first.</p>
        <ol className={styles.steps}>
          {events.map((event, index) => (
            <li key={event.event_id} className={styles.step}>
              <span className={styles.stepNumber} aria-hidden="true">
                {index + 1}
              </span>
              <div className={styles.stepBody}>
                <p className={styles.stepText}>{describeStep(event.operation, event.reason)}</p>
                <p className={styles.stepTime}>
                  <time dateTime={event.timestamp}>{formatTime(event.timestamp)}</time>
                </p>
                <TechnicalDetails event={event} />
              </div>
            </li>
          ))}
        </ol>

        {ledger.valid ? (
          <p className={`${styles.badge} ${styles.toneGood}`}>
            <span className={styles.badgeLabel}>Record consistent:</span> {formatCount(ledger.event_count)} entries
            checked. Each recorded step still matches the one before it. This checks Lumen&apos;s own record for internal
            consistency; it cannot detect a record that was cut short or rebuilt, and it says nothing about whether the
            article is accurate.
          </p>
        ) : (
          <div className={`${styles.callout} ${styles.toneBad}`} role="alert">
            <p className={styles.calloutTitle}>
              <span className={styles.badgeLabel}>Warning</span> Lumen&apos;s record of its own steps is not consistent
            </p>
            <p>A recorded step no longer matches the one before it. Treat this result with extra care.</p>
            {ledger.errors.length > 0 ? <p className={styles.wrap}>{ledger.errors[0]}</p> : null}
          </div>
        )}
      </section>

      <section className={styles.section} aria-labelledby="limits-heading">
        <h2 id="limits-heading" className={styles.sectionTitle}>
          Limits of this result
        </h2>
        <ul className={styles.limits}>
          {data.limitations.map((limit) => (
            <li key={limit}>{limit}</li>
          ))}
        </ul>
      </section>

      <section className={styles.section} aria-labelledby="about-heading">
        <h2 id="about-heading" className={styles.sectionTitle}>
          About Lumen
        </h2>
        <div className={styles.about}>
          <p>Lumen exposes methods, evidence, claims, uncertainty, and provenance.</p>
          <p>Lumen helps humans reason; it does not replace judgment.</p>
          <p>Unknown, unresolved, and contested are valid outcomes.</p>
          <p className={styles.muted}>An audit trail shows what Lumen did. It does not prove that any claim is true.</p>
          <p>
            <a
              href="https://github.com/KXNG-ThroneRoom/lumen/blob/main/LIMITATIONS.md"
              target="_blank"
              rel="noopener noreferrer"
              className={`${styles.link} ${styles.tapLink}`}
            >
              Read Lumen&apos;s limitations
            </a>
          </p>
        </div>
      </section>
    </div>
  );
}
