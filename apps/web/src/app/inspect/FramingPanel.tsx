'use client';

import { useEffect, useState } from 'react';
import { getFraming, runFraming } from './api';
import { ErrorCallout } from './ErrorCallout';
import { countOf, humanize } from './format';
import type { ChallengeTarget, FramingRun, InspectError } from './types';
import styles from './inspect.module.css';

type FramingState =
  | { kind: 'loading' }
  | { kind: 'none' }
  | { kind: 'running' }
  | { kind: 'found'; run: FramingRun }
  | { kind: 'error'; error: InspectError };

export function FramingPanel({
  documentId,
  onChallenge,
  onRecordChanged,
}: {
  documentId: string;
  onChallenge: (target: ChallengeTarget) => void;
  onRecordChanged: () => void;
}) {
  const [state, setState] = useState<FramingState>({ kind: 'loading' });
  const [useModel, setUseModel] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    void getFraming(documentId, abort.signal).then((result) => {
      if (abort.signal.aborted) return;
      if (!result.ok) setState({ kind: 'error', error: result.error });
      else setState(result.data.latest ? { kind: 'found', run: result.data.latest } : { kind: 'none' });
    });
    return () => abort.abort();
  }, [documentId]);

  async function start() {
    setState({ kind: 'running' });
    const result = await runFraming(documentId, useModel);
    setState(result.ok ? { kind: 'found', run: result.data } : { kind: 'error', error: result.error });
    onRecordChanged();
  }

  const run = state.kind === 'found' ? state.run : null;
  return (
    <details className={styles.textDetails}>
      <summary className={styles.summaryButton}>Headline and wording</summary>
      <div className={styles.panelBody}>
        <p className={`${styles.badge} ${styles.toneMiddle}`}>
          <span className={styles.badgeLabel}>Analysis, not fact</span>{' '}
              This does not affect any claim&apos;s status or confidence band.
        </p>

        <div aria-live="polite" className={styles.liveArea}>
          {state.kind === 'loading' ? <p className={styles.muted}>Looking for an earlier analysis…</p> : null}
          {state.kind === 'running' ? (
            <p className={styles.loading}>
              <span className={styles.pulse} aria-hidden="true" />
              Looking at the wording…
            </p>
          ) : null}
          {state.kind === 'error' ? <ErrorCallout error={state.error} /> : null}
        </div>

        {run ? (
          <>
            <h3 className={styles.panelTitle}>Headline compared with the text</h3>
            {run.headline_gaps.length === 0 ? (
              <p className={styles.muted}>No difference was found by the fixed rules, or there was no headline to compare.</p>
            ) : (
              <ul className={styles.claimList}>
                {run.headline_gaps.map((gap) => (
                  <li key={gap.gap_id} className={styles.claim}>
                    <p className={styles.claimText}>{humanize(gap.gap_type)}</p>
                    <p className={styles.claimMeta}>
                      <span className={styles.metaLabel}>Headline:</span> “{gap.headline_span}”
                    </p>
                    <p className={styles.claimMeta}>
                      <span className={styles.metaLabel}>Text:</span>{' '}
                      {gap.body_span ? `“${gap.body_span}”` : 'no matching passage'}
                    </p>
                    <p>{gap.explanation}</p>
                    <button
                      type="button"
                      className={styles.textButton}
                      onClick={() =>
                        onChallenge({
                          kind: 'framing_detection',
                          id: gap.gap_id,
                          label: `Headline difference: ${humanize(gap.gap_type)}`,
                          quotedText: gap.headline_span,
                          ruleVersion: run.rule_version,
                        })
                      }
                    >
                      Challenge this
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <h3 className={styles.panelTitle}>{countOf(run.devices.length, 'wording note', 'wording notes')}</h3>
            <ul className={styles.claimList}>
              {run.devices.map((device) => (
                <li key={device.detection_id} className={styles.claim}>
                  <p className={styles.claimText}>{humanize(device.technique_id)}</p>
                  <blockquote className={styles.quote}>
                    <p>“{device.span_quote}”</p>
                  </blockquote>
                  <p>{device.mechanism_explanation}</p>
                  <p className={styles.claimMeta}>
                    {device.device_scope === 'attributed_device'
                      ? `In quoted speech, not the article's own wording. ${device.speaker_note ?? ''}`
                      : (device.speaker_note ?? "In the article's own wording.")}{' '}
                    {device.detection_method === 'model_assisted' ? 'Proposed by a language model.' : 'Found by a fixed rule.'}
                  </p>
                  {device.neutral_restatement?.verified ? (
                    <p className={styles.claimMeta}>
                      <span className={styles.metaLabel}>{humanize(device.neutral_restatement.label)}:</span>{' '}
                      {device.neutral_restatement.text}
                    </p>
                  ) : null}
                  <button
                    type="button"
                    className={styles.textButton}
                    onClick={() =>
                      onChallenge({
                        kind: 'framing_detection',
                        id: device.detection_id,
                        label: `Wording note: ${humanize(device.technique_id)}`,
                        quotedText: device.span_quote,
                        ruleVersion: run.rule_version,
                      })
                    }
                  >
                    Challenge this
                  </button>
                </li>
              ))}
            </ul>
            <ul className={styles.limits} aria-label="Limits of the wording analysis">
              {run.limitations.map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
          </>
        ) : null}

        {state.kind !== 'loading' && state.kind !== 'running' ? (
          <>
            <div className={styles.optionRow}>
              <input
                id="framing-model"
                type="checkbox"
                className={styles.checkbox}
                checked={useModel}
                onChange={(event) => setUseModel(event.target.checked)}
              />
              <label htmlFor="framing-model" className={styles.optionLabel}>
                Also ask the language model
              </label>
              <p className={`${styles.hint} ${styles.optionHint}`}>
                Slower, may cost money, and sends the text to the model set up on the Lumen server.
              </p>
            </div>
            <button type="button" className={`${styles.button} ${styles.secondaryButton}`} onClick={() => void start()}>
              {run ? 'Look again' : 'Look at the wording'}
            </button>
          </>
        ) : null}
      </div>
    </details>
  );
}
