import type { LedgerEvent, UrlIngestResponse } from './types';
import { describeStep, formatCount, formatPublished, formatTime, splitParagraphs } from './format';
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
  const { article, document, audit_events: events, audit_verification: ledger } = data;
  const title = article.title ?? document.title;
  const publisher = article.site_name ?? document.site_name;
  const authors = article.authors.length > 0 ? article.authors : document.authors;
  const published = article.published_at ?? document.published_at;
  const originalUrl = document.final_url ?? document.requested_url;
  const paragraphs = splitParagraphs(article.text);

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

      <section className={styles.section} aria-labelledby="claims-heading">
        <h2 id="claims-heading" className={styles.sectionTitle}>
          Claims
        </h2>
        <div className={styles.empty}>
          <p className={styles.emptyTitle}>Not built yet</p>
          <p>
            Lumen cannot pull claims out of an article yet. When it can, each claim the article makes will appear here,
            with the evidence for it and against it, and what is still unclear.
          </p>
          <p className={styles.muted}>Nothing in this article has been checked.</p>
        </div>
      </section>

      <section className={styles.section} aria-labelledby="text-heading">
        <h2 id="text-heading" className={styles.sectionTitle}>
          Article text
        </h2>
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>
            Show the text Lumen pulled out ({formatCount(article.word_count)} words)
          </summary>
          <div className={styles.articleText}>
            {paragraphs.map((para, index) => (
              <p key={index}>{para}</p>
            ))}
          </div>
        </details>
      </section>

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
            <span className={styles.badgeLabel}>Record intact:</span> {formatCount(ledger.event_count)} entries checked across Lumen&apos;s whole record.
            None of Lumen&apos;s recorded steps has been changed or removed since it was written. This is about Lumen&apos;s
            own record, not about the article.
          </p>
        ) : (
          <div className={`${styles.callout} ${styles.toneBad}`} role="alert">
            <p className={styles.calloutTitle}>
              <span className={styles.badgeLabel}>Warning</span> Lumen&apos;s record of its own steps failed its integrity
              check
            </p>
            <p>Some recorded steps may have been changed or lost. Treat this result with extra care.</p>
            {ledger.errors.length > 0 ? (
              <ul className={styles.plainList}>
                {ledger.errors.map((err) => (
                  <li key={err} className={styles.wrap}>
                    {err}
                  </li>
                ))}
              </ul>
            ) : null}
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
    </div>
  );
}
