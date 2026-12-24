'use client';

import { countOf, formatPublished, webAddress } from './format';
import type { UnmentionedDetail, UnmentionedDetails } from './types';
import styles from './inspect.module.css';

const DETAILS_SHOWN = 2;

function QuoteFigure({ item }: { item: UnmentionedDetail['quotes'][number] }) {
  const address = webAddress(item.url);
  return (
    <figure className={styles.quoteBlock}>
      <blockquote className={styles.quote}>
        <p>“{item.quote}”</p>
      </blockquote>
      <figcaption className={styles.claimMeta}>
        {address ? (
          <a href={address} target="_blank" rel="noopener noreferrer" className={styles.link}>
            {item.outlet}
          </a>
        ) : (
          item.outlet
        )}
        {item.wire_services.length > 0 ? `, crediting ${item.wire_services.join(', ')}` : ''}
        {item.published_at ? ` · ${formatPublished(item.published_at)}` : ''}
      </figcaption>
    </figure>
  );
}

function DetailList({ details, label }: { details: UnmentionedDetail[]; label: string }) {
  return (
    <ul className={styles.claimList} aria-label={label}>
      {details.map(({ detail_id: id, source_note: note, new_words: newWords, quotes: [lead, ...others] }) => (
        <li key={id} className={styles.claim}>
          <p className={styles.metaLabel}>{note}</p>
          {newWords && newWords !== lead.quote ? <p className={styles.claimMeta}>Not in this article: “{newWords}”</p> : null}
          <QuoteFigure item={lead} />
          {others.length > 0 ? (
            <details>
              <summary className={styles.techSummary}>
                {`Show what ${others.map((item) => item.outlet).join(' and ')} wrote`}
              </summary>
              {others.map((item) => (
                <QuoteFigure key={`${item.document_id}-${item.quote_start}`} item={item} />
              ))}
            </details>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

export function UnmentionedSection({ found }: { found: UnmentionedDetails }) {
  const first = found.details.slice(0, DETAILS_SHOWN);
  const rest = found.details.slice(DETAILS_SHOWN);
  return (
    <section className={styles.section} aria-labelledby="unmentioned-heading">
      <h2 id="unmentioned-heading" className={styles.sectionTitle}>
        In other reports, not found here
      </h2>
      <p className={styles.muted}>
        {found.summary}
        {found.details.length > 0
          ? ' An article can leave things out for space, and Lumen may miss a paraphrase, so check the article yourself.'
          : ''}
      </p>
      {first.length > 0 ? <DetailList details={first} label="Details from other reports" /> : null}
      {found.status === 'compared' ? (
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>
            {rest.length > 0
              ? `${countOf(rest.length, 'more detail', 'more details')}, and how this was compared`
              : 'How this was compared'}
          </summary>
          <div className={styles.panelBody}>
            {rest.length > 0 ? <DetailList details={rest} label="More details from other reports" /> : null}
            <p className={styles.muted}>
              {`The model was offered ${countOf(found.sentences_compared, 'sentence', 'sentences')} from ${countOf(found.reports_compared, 'other report', 'other reports')}. `}
              {found.model
                ? `A language model (${found.model}) picked the sentences and the words marked as not in this article. Code checked that those words are in the quote and that the article lacks at least one of them, and dropped picks the model marked as already stated or only a small addition. Fixed rules chose which sentences it saw and the order shown.`
                : ''}
              {found.details_not_listed > 0
                ? ` ${countOf(found.details_not_listed, 'more detail was', 'more details were')} found but not listed, to keep this short.`
                : ''}
              {found.instruction_like_skipped > 0
                ? ` ${countOf(found.instruction_like_skipped, 'sentence was', 'sentences were')} left out, from this article or the other reports, for reading like directions to a reader or a language model.`
                : ''}
            </p>
            <ul className={styles.limits} aria-label="Limits of this comparison">
              {found.limitations.map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
          </div>
        </details>
      ) : null}
    </section>
  );
}
