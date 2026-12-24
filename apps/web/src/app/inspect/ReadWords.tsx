'use client';

import { useState } from 'react';
import type { DroppedText, TextReading } from './types';
import styles from './inspect.module.css';

const DROPPED_REASONS: Record<DroppedText['reason'], string> = {
  status_bar: 'phone status bar',
  address_bar: 'browser address, not opened',
  navigation: 'menu or button',
  interaction_counts: 'like and share counts',
  outlet_name: 'name of the outlet, unverified',
  side_column: 'text beside the story',
  unreadable_marks: 'marks that could not be read',
};

const FAILED_TITLES: Partial<Record<TextReading['status'], string>> = {
  no_text: 'Lumen found no words in this image',
  not_installed: 'Lumen cannot read images on this computer yet',
  turned_off: 'Reading words from images is turned off',
  timed_out: 'Reading this image took too long',
  failed: 'Lumen could not read this image',
};

export function MissingWords({
  reading,
  canAdd,
  onAdd,
}: {
  reading: TextReading | null;
  canAdd: boolean;
  onAdd: (text: string) => void;
}) {
  const [text, setText] = useState('');
  return (
    <div className={`${styles.callout} ${styles.toneMiddle}`} role="status">
      <p className={styles.calloutTitle}>
        <span className={styles.badgeLabel}>No claims yet</span>{' '}
        {(reading && FAILED_TITLES[reading.status]) ?? 'Lumen has the image, but not its words'}
      </p>
      <p>
        {reading?.message ?? 'No words are stored for this image.'} There are no claims to list, and nothing was compared. The
        image details below still work.
      </p>
      {canAdd ? (
        <form
          className={styles.challengeForm}
          onSubmit={(event) => {
            event.preventDefault();
            if (text.trim()) onAdd(text);
          }}
        >
          <label htmlFor="missing-text" className={styles.label}>
            You can type or paste the words instead
          </label>
          <textarea
            id="missing-text"
            className={`${styles.input} ${styles.textarea}`}
            rows={5}
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <button type="submit" className={styles.button} disabled={!text.trim()}>
            Show me the evidence
          </button>
        </form>
      ) : (
        <p className={styles.muted}>To try again, attach a sharper or larger copy above, or type the words there.</p>
      )}
    </div>
  );
}

export function ReadWords({
  reading,
  text,
  title,
  canCorrect,
  onCorrect,
}: {
  reading: TextReading;
  text: string | null;
  title: string | null;
  canCorrect: boolean;
  onCorrect: (text: string, title?: string) => void;
}) {
  const [words, setWords] = useState(text ?? '');
  const [headline, setHeadline] = useState(title ?? '');
  const unchanged = words.trim() === (text ?? '').trim();
  return (
    <section className={styles.card} aria-labelledby="read-words-title">
      <h2 id="read-words-title" className={styles.articleTitle}>
        Words Lumen read from the image
      </h2>
      <p className={`${styles.badge} ${styles.toneMiddle}`}>
        <span className={styles.badgeLabel}>May contain mistakes</span> {reading.message}
      </p>
      {reading.uncertain_words.length > 0 ? (
        <p className={styles.note}>Least sure about: {reading.uncertain_words.join(', ')}</p>
      ) : null}
      {reading.possible_gaps.length > 0 ? (
        <p className={styles.note}>A word may be missing here: {reading.possible_gaps.join('; ')}</p>
      ) : null}
      {canCorrect && text !== null ? (
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>Check or correct the words</summary>
          <form
            className={`${styles.panelBody} ${styles.challengeForm}`}
            onSubmit={(event) => {
              event.preventDefault();
              if (words.trim() && !unchanged) onCorrect(words, headline.trim() || undefined);
            }}
          >
            <div className={styles.field}>
              <label htmlFor="read-headline" className={styles.label}>
                Headline
              </label>
              <input
                id="read-headline"
                className={styles.input}
                maxLength={500}
                value={headline}
                onChange={(event) => setHeadline(event.target.value)}
              />
              <p className={styles.hint}>Used to search for related coverage.</p>
            </div>
            <div className={styles.field}>
              <label htmlFor="read-words" className={styles.label}>
                Words in the image
              </label>
              <textarea
                id="read-words"
                className={`${styles.input} ${styles.textarea}`}
                rows={10}
                value={words}
                onChange={(event) => setWords(event.target.value)}
                aria-describedby="read-words-hint"
              />
              <p id="read-words-hint" className={styles.hint}>
                Change the words to run the analysis again on your version. This version stays in the record.
              </p>
            </div>
            <button type="submit" className={styles.button} disabled={!words.trim() || unchanged}>
              Use the corrected words
            </button>
          </form>
        </details>
      ) : (
        <p className={styles.muted}>To correct the words, attach the image again above.</p>
      )}
      {reading.dropped.length > 0 ? (
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>Left out of the text ({reading.dropped.length})</summary>
          <div className={styles.panelBody}>
            <ul className={styles.plainList}>
              {reading.dropped.map((item, index) => (
                <li key={`${index}-${item.text}`} className={styles.wrap}>
                  “{item.text}” <span className={styles.claimMeta}>{DROPPED_REASONS[item.reason]}</span>
                </li>
              ))}
            </ul>
          </div>
        </details>
      ) : null}
    </section>
  );
}
