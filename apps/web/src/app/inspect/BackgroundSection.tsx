'use client';

import { countOf, formatPublished, webAddress } from './format';
import type { BackgroundContext, BackgroundTopic } from './types';
import styles from './inspect.module.css';

const KINDS: Record<BackgroundTopic['kind'], string> = {
  person: 'Person',
  organisation: 'Organisation',
  issue: 'Issue or deal',
};

function PageLink({ address, label }: { address: string; label: string }) {
  const safe = webAddress(address);
  return safe ? (
    <a href={safe} target="_blank" rel="noopener noreferrer" className={styles.link}>
      {label}
    </a>
  ) : (
    label
  );
}

function Quoted({ texts }: { texts: string[] }) {
  return texts.map((text) => (
    <blockquote key={text} className={styles.quote}>
      <p>{text}</p>
    </blockquote>
  ));
}

function Extract({ label, texts }: { label: string; texts: string[] }) {
  return (
    <details>
      <summary className={styles.techSummary}>{label}</summary>
      <Quoted texts={texts} />
    </details>
  );
}

function Topic({ topic, context }: { topic: BackgroundTopic; context: BackgroundContext }) {
  return (
    <li className={styles.topic}>
      <details className={styles.claimRow}>
        <summary className={styles.claimSummary}>
          <span className={styles.claimSummaryBody}>
            <h3 className={styles.claimRowText}>{topic.title}</h3>
            <span className={styles.claimMeta}>{topic.description ?? KINDS[topic.kind]}</span>
          </span>
        </summary>
        <div className={styles.claimBody}>
          <p className={styles.metaLabel}>{KINDS[topic.kind]}</p>
          <blockquote className={styles.quote} cite={webAddress(topic.url) ?? undefined}>
            <p>{topic.summary}</p>
          </blockquote>
          <p className={styles.claimMeta}>
            <PageLink address={topic.url} label={`${context.source}: ${topic.title}`} />
            {', '}
            <PageLink address={context.license_url} label={context.license} />
            {` · page last edited ${formatPublished(topic.last_edited)}`}
          </p>
          <p className={styles.muted}>{topic.reference_note}</p>
          {topic.history.length > 0 ? <Extract label={`${topic.history_heading}, from the page`} texts={topic.history} /> : null}
          <details>
            <summary className={styles.techSummary}>{`More about ${topic.title}`}</summary>
            <Quoted texts={topic.more} />
            <p className={styles.muted}>
              {topic.shortened ? 'Shortened here. The full page has more. ' : ''}
              <PageLink address={topic.version_url} label="Open the exact version quoted" />
              {`. Matched to this article by these shared words: ${topic.matched_words.join(', ')}.`}
              {topic.instruction_like_skipped > 0
                ? ` ${countOf(topic.instruction_like_skipped, 'sentence was', 'sentences were')} left out for reading like an instruction to a language model.`
                : ''}
            </p>
          </details>
        </div>
      </details>
      {topic.reference_warning ? (
        <p className={`${styles.badge} ${styles.toneMiddle}`}>
          <span className={styles.badgeLabel}>Heads up</span> {topic.reference_warning}
        </p>
      ) : null}
    </li>
  );
}

export function BackgroundSection({ context }: { context: BackgroundContext }) {
  return (
    <section className={styles.section} aria-labelledby="background-heading">
      <h2 id="background-heading" className={styles.sectionTitle}>
        History and context
      </h2>
      <p className={styles.muted}>
        {context.summary}
        {context.topics.length > 0 ? ` ${context.caution}` : ''}
      </p>
      {context.topics.length > 0 ? (
        <>
          <ul className={styles.claimRows} aria-label="Background topics">
            {context.topics.map((topic) => (
              <Topic key={topic.url} topic={topic} context={context} />
            ))}
          </ul>
          <details className={styles.textDetails}>
            <summary className={styles.summaryButton}>
              How these were found
            </summary>
            <div className={styles.panelBody}>
              <p className={styles.muted}>
                {context.model ? `A language model (${context.model}) named topics from the article. ` : ''}
                Fixed rules compared each topic and each page with the article. The extracts are Wikipedia&apos;s own words.
              </p>
              <ul className={styles.limits} aria-label="Limits of this background">
                {context.limitations
                  .filter((limit) => limit !== context.caution)
                  .map((limit) => (
                    <li key={limit}>{limit}</li>
                  ))}
              </ul>
            </div>
          </details>
        </>
      ) : null}
      {context.sent_titles.length > 0 ? (
        <details>
          <summary className={styles.techSummary}>Words sent to Wikipedia</summary>
          <p className={styles.muted}>
            These are search words, not findings. A language model suggested them, and a topic can be listed here even if no
            page was shown for it. Nothing else from the article was sent to Wikipedia.
          </p>
          <ul className={styles.plainList} aria-label="Words sent to Wikipedia">
            {context.sent_titles.map((title) => (
              <li key={title}>{title}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
