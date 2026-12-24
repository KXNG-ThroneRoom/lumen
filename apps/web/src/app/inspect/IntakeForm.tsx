'use client';

import { useEffect, useRef, useState, type FormEvent } from 'react';
import { looksLikeHttpUrl } from './api';
import { formatBytes } from './format';
import type { ContentKind, IngestMode, Submission } from './types';
import styles from './inspect.module.css';

const MODES: Array<{ id: IngestMode; label: string }> = [
  { id: 'url', label: 'Article link' },
  { id: 'text', label: 'Paste text' },
  { id: 'screenshot', label: 'Screenshot' },
];

const TEXT_KINDS: Array<{ id: ContentKind; label: string }> = [
  { id: 'article_text', label: 'News article' },
  { id: 'social_post', label: 'Social post' },
  { id: 'transcript', label: 'Transcript' },
  { id: 'excerpt', label: 'Part of something longer' },
];

const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp'];
const MAX_IMAGE_BYTES = 7 * 1024 * 1024;
const MAX_TEXT_CHARS = 200_000;

type AttachedImage = { name: string; type: string; size: number; dataUrl: string };

function readImage(file: File): Promise<AttachedImage> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, type: file.type, size: file.size, dataUrl: String(reader.result) });
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function optional(value: string): string | undefined {
  return value.trim() || undefined;
}

export function IntakeForm({
  mode,
  onModeChange,
  busy,
  busyLabel,
  discover,
  onDiscoverChange,
  onSubmit,
}: {
  mode: IngestMode;
  onModeChange: (mode: IngestMode) => void;
  busy: boolean;
  busyLabel: string;
  discover: boolean;
  onDiscoverChange: (value: boolean) => void;
  onSubmit: (submission: Submission) => void;
}) {
  const [url, setUrl] = useState('');
  const [text, setText] = useState('');
  const [textKind, setTextKind] = useState<ContentKind>('article_text');
  const [title, setTitle] = useState('');
  const [sourceLabel, setSourceLabel] = useState('');
  const [sourceUrl, setSourceUrl] = useState('');
  const [image, setImage] = useState<AttachedImage | null>(null);
  const [imageText, setImageText] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const picks = useRef(0);

  async function attach(file: File) {
    const pick = ++picks.current;
    if (!IMAGE_TYPES.includes(file.type)) {
      setProblem('That file is not a PNG, JPEG or WebP image.');
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      setProblem('That image is larger than 7 MB. Save a smaller copy and attach that.');
      return;
    }
    try {
      const next = await readImage(file);
      if (pick !== picks.current) return;
      setImage(next);
      setImageText('');
      setProblem(null);
    } catch {
      if (pick === picks.current) setProblem('This browser could not open that image. Try attaching it again.');
    }
  }

  const attachRef = useRef(attach);
  attachRef.current = attach;

  useEffect(() => {
    if (busy) return;
    function handlePaste(event: ClipboardEvent) {
      const file = Array.from(event.clipboardData?.files ?? []).find((item) => item.type.startsWith('image/'));
      if (!file) return;
      event.preventDefault();
      onModeChange('screenshot');
      void attachRef.current(file);
    }
    window.addEventListener('paste', handlePaste);
    return () => window.removeEventListener('paste', handlePaste);
  }, [busy, onModeChange]);

  function submission(): Submission | string {
    if (mode === 'url') {
      const candidate = url.trim();
      if (!looksLikeHttpUrl(candidate)) {
        return 'That does not look like a web address. Paste the full link, starting with https://.';
      }
      return { mode, url: candidate };
    }
    if (mode === 'text') {
      if (!text.trim()) return 'Paste the text first.';
      if (text.length > MAX_TEXT_CHARS) return 'That text is longer than 200,000 characters. Paste a shorter part of it.';
      return {
        mode,
        body: {
          text,
          content_kind: textKind,
          title: optional(title),
          source_label: optional(sourceLabel),
          unverified_source_url: optional(sourceUrl),
        },
      };
    }
    if (!image) return 'Attach a screenshot first.';
    return {
      mode,
      body: {
        image_base64: image.dataUrl.slice(image.dataUrl.indexOf(',') + 1),
        declared_mime: image.type,
        ocr_text: optional(imageText),
      },
    };
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const next = submission();
    if (typeof next === 'string') {
      setProblem(next);
      return;
    }
    setProblem(null);
    onSubmit(next);
  }

  return (
    <form className={styles.intake} onSubmit={handleSubmit} noValidate aria-busy={busy}>
      <fieldset className={styles.modes} disabled={busy}>
        <legend className={styles.label}>What do you want to look into?</legend>
        <div className={styles.modeRow}>
          {MODES.map((item) => (
            <label key={item.id} className={`${styles.mode} ${mode === item.id ? styles.modeOn : ''}`}>
              <input
                type="radio"
                name="mode"
                value={item.id}
                checked={mode === item.id}
                className={styles.modeInput}
                onChange={() => {
                  setProblem(null);
                  onModeChange(item.id);
                }}
              />
              {item.label}
            </label>
          ))}
        </div>
      </fieldset>

      {mode === 'url' ? (
        <div className={styles.field}>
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
              setProblem(null);
            }}
            disabled={busy}
            aria-invalid={problem ? true : undefined}
            aria-describedby={problem ? 'url-hint intake-problem' : 'url-hint'}
          />
          <p id="url-hint" className={styles.hint}>
            A public news article. Lumen does not get around paywalls or logins.
          </p>
        </div>
      ) : null}

      {mode === 'text' ? (
        <>
          <div className={styles.field}>
            <label htmlFor="article-text" className={styles.label}>
              Text
            </label>
            <textarea
              id="article-text"
              className={`${styles.input} ${styles.textarea}`}
              rows={8}
              value={text}
              onChange={(event) => {
                setText(event.target.value);
                setProblem(null);
              }}
              disabled={busy}
              aria-invalid={problem ? true : undefined}
              aria-describedby={problem ? 'text-hint intake-problem' : 'text-hint'}
            />
            <p id="text-hint" className={styles.hint}>
              An article, a social post or any passage. Lumen cannot confirm who wrote it or whether it is complete.
            </p>
          </div>
          <details className={styles.textDetails}>
            <summary className={styles.summaryButton}>Add details (optional)</summary>
            <div className={styles.panelBody}>
              <div className={styles.field}>
                <label htmlFor="text-title" className={styles.label}>
                  Headline
                </label>
                <input
                  id="text-title"
                  className={styles.input}
                  maxLength={500}
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                  disabled={busy}
                />
                <p className={styles.hint}>Helps find related coverage, and lets Lumen compare the headline with the text.</p>
              </div>
              <div className={styles.field}>
                <label htmlFor="text-kind" className={styles.label}>
                  Kind of text
                </label>
                <select
                  id="text-kind"
                  className={styles.input}
                  value={textKind}
                  onChange={(event) => setTextKind(event.target.value as ContentKind)}
                  disabled={busy}
                >
                  {TEXT_KINDS.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </div>
              <div className={styles.field}>
                <label htmlFor="text-source" className={styles.label}>
                  Where it came from
                </label>
                <input
                  id="text-source"
                  className={styles.input}
                  maxLength={200}
                  value={sourceLabel}
                  onChange={(event) => setSourceLabel(event.target.value)}
                  disabled={busy}
                />
              </div>
              <div className={styles.field}>
                <label htmlFor="text-link" className={styles.label}>
                  Link
                </label>
                <input
                  id="text-link"
                  type="url"
                  inputMode="url"
                  autoCapitalize="none"
                  className={styles.input}
                  maxLength={2048}
                  value={sourceUrl}
                  onChange={(event) => setSourceUrl(event.target.value)}
                  disabled={busy}
                />
                <p className={styles.hint}>Kept as a note. Lumen does not open it.</p>
              </div>
            </div>
          </details>
        </>
      ) : null}

      {mode === 'screenshot' ? (
        <>
          <div className={styles.field}>
            <label htmlFor="screenshot-file" className={styles.label}>
              Screenshot
            </label>
            <input
              id="screenshot-file"
              type="file"
              accept={IMAGE_TYPES.join(',')}
              className={`${styles.input} ${styles.fileInput}`}
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void attach(file);
              }}
              disabled={busy}
              aria-invalid={problem ? true : undefined}
              aria-describedby={problem ? 'file-hint intake-problem' : 'file-hint'}
            />
            <p id="file-hint" className={styles.hint}>
              PNG, JPEG or WebP, up to 7 MB. You can also paste an image anywhere on this page. Lumen reads the words in it, and
              you can correct them afterwards.
            </p>
          </div>
          {image ? (
            <figure className={styles.preview}>
              <img src={image.dataUrl} alt="The screenshot you attached" className={styles.previewImage} />
              <figcaption className={styles.hint}>
                {image.name || 'Pasted image'}, {formatBytes(image.size)}
              </figcaption>
            </figure>
          ) : null}
          <details className={styles.textDetails}>
            <summary className={styles.summaryButton}>Type the words yourself (optional)</summary>
            <div className={`${styles.panelBody} ${styles.field}`}>
              <label htmlFor="screenshot-text" className={styles.label}>
                Words in the image
              </label>
              <textarea
                id="screenshot-text"
                className={`${styles.input} ${styles.textarea}`}
                rows={4}
                value={imageText}
                onChange={(event) => setImageText(event.target.value)}
                disabled={busy}
                aria-describedby="screenshot-text-hint"
              />
              <p id="screenshot-text-hint" className={styles.hint}>
                Leave this empty and Lumen reads the words from the image. If you fill it in, your words are used instead.
              </p>
            </div>
          </details>
        </>
      ) : null}

      <div className={styles.optionRow}>
        <input
          id="discover"
          type="checkbox"
          className={styles.checkbox}
          checked={discover}
          onChange={(event) => onDiscoverChange(event.target.checked)}
          disabled={busy}
          aria-describedby="discover-hint"
        />
        <label htmlFor="discover" className={styles.optionLabel}>
          Search for related coverage
        </label>
        <p id="discover-hint" className={`${styles.hint} ${styles.optionHint}`}>
          {discover
            ? 'Up to six words from the headline, or from a claim if there is no headline, are sent to GDELT and Google News. Lumen also reads public news feeds and matches them itself, without sending those publishers your words. If whoever runs this Lumen has added a search server, it gets up to eight short searches made from the headline and separate claims, and may pass them on to outside search engines. Lumen then opens up to 10 of the articles found. For background, the names of up to six topics from the article are sent to Wikipedia.'
            : 'No search words are sent out, to news searches or to Wikipedia. Without other articles to compare, claims stay unchecked. Coverage and background already stored for this article can still be shown.'}
        </p>
      </div>

      {problem ? (
        <p id="intake-problem" className={`${styles.inlineProblem} ${styles.toneMiddle}`} role="alert">
          <span className={styles.badgeLabel}>Check this</span> {problem}
        </p>
      ) : null}

      <button type="submit" className={styles.button} disabled={busy}>
        {busy ? busyLabel : 'Show me the evidence'}
      </button>
      <p className={styles.hint}>
        The text is also sent to the language model set up on the Lumen server, which lists the claims. That can take a
        few minutes and may cost money.
      </p>
    </form>
  );
}
