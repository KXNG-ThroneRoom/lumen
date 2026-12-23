'use client';

import { useRef, useState, type FormEvent } from 'react';
import { inspectUrl, looksLikeHttpUrl } from './api';
import { InspectResultView } from './InspectResultView';
import type { InspectError, UrlIngestResponse } from './types';
import styles from './inspect.module.css';

type Status =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'done'; data: UrlIngestResponse }
  | { kind: 'error'; error: InspectError };

export default function InspectPage() {
  const [url, setUrl] = useState('');
  const [inputHint, setInputHint] = useState<string | null>(null);
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const inFlight = useRef(false);
  const loading = status.kind === 'loading';

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current) return;
    const candidate = url.trim();
    if (!looksLikeHttpUrl(candidate)) {
      setInputHint('That does not look like a web address. Paste the full link, starting with https://.');
      return;
    }
    setInputHint(null);
    inFlight.current = true;
    setStatus({ kind: 'loading' });
    try {
      const result = await inspectUrl(candidate);
      setStatus(result.ok ? { kind: 'done', data: result.data } : { kind: 'error', error: result.error });
    } finally {
      inFlight.current = false;
    }
  }

  return (
    <main className={styles.shell}>
      <div className={styles.frame}>
        <header className={styles.header}>
          <p className={styles.topLine}>
            <a href="/" className={styles.link}>
              Lumen
            </a>
            <span>Methods over conclusions</span>
          </p>
          <h1 className={styles.title}>Inspect a news article</h1>
          <p className={styles.lede}>
            Paste a link. Lumen reads the article, keeps an exact copy, and shows you every step it took. It does not
            hand down a verdict.
          </p>
        </header>

        <form className={styles.form} onSubmit={handleSubmit} noValidate aria-busy={loading}>
          <label htmlFor="article-url" className={styles.label}>
            Article link
          </label>
          <input
            id="article-url"
            name="url"
            type="url"
            inputMode="url"
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint="go"
            placeholder="https://"
            className={styles.input}
            value={url}
            onChange={(event) => {
              setUrl(event.target.value);
              if (inputHint) setInputHint(null);
            }}
            disabled={loading}
            aria-invalid={inputHint ? true : undefined}
            aria-describedby={inputHint ? 'url-hint url-problem' : 'url-hint'}
          />
          <p id="url-hint" className={styles.hint}>
            A public news article, for example from the BBC, NPR or Deutsche Welle. Lumen does not get around paywalls or
            logins.
          </p>
          {inputHint ? (
            <p id="url-problem" className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
              <span className={styles.badgeLabel}>Check the link</span> {inputHint}
            </p>
          ) : null}
          <button type="submit" className={styles.button} disabled={loading}>
            {loading ? 'Inspecting…' : 'Inspect'}
          </button>
        </form>

        <div className={styles.status} aria-live="polite">
          {status.kind === 'loading' ? (
            <p className={styles.loading}>
              <span className={styles.pulse} aria-hidden="true" />
              Fetching the page… This can take up to half a minute.
            </p>
          ) : null}

          {status.kind === 'error' ? (
            <div
              className={`${styles.callout} ${status.error.tone === 'bad' ? styles.toneBad : styles.toneMiddle}`}
              role={status.error.tone === 'bad' ? 'alert' : undefined}
            >
              <p className={styles.calloutTitle}>
                <span className={styles.badgeLabel}>{status.error.tone === 'bad' ? 'Problem' : 'Could not read'}</span>{' '}
                {status.error.title}
              </p>
              <p>{status.error.message}</p>
              {status.error.nextStep ? <p className={styles.muted}>{status.error.nextStep}</p> : null}
              {status.error.command ? <code className={styles.command}>{status.error.command}</code> : null}
            </div>
          ) : null}

          {status.kind === 'done' ? <InspectResultView key={status.data.document.document_id} data={status.data} /> : null}
        </div>
      </div>
    </main>
  );
}
