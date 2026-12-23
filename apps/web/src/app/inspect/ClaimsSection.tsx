'use client';

import { useEffect, useRef, useState } from 'react';
import { extractClaims, getExistingClaims } from './api';
import { claimsSummary, formatCost, formatCount, isJudgmentKind, kindLabel, rejectionReason } from './format';
import type { ClaimsError, ExtractedClaim, ExtractionRun } from './types';
import styles from './inspect.module.css';

const NON_DETERMINISM =
  'A language model proposed these claims. A fresh run on the same article can differ slightly; this recorded run always replays exactly.';

const STATUS_LABELS: Record<string, string> = {
  unchecked: 'Not checked yet',
};

type ClaimsState =
  | { kind: 'checking' }
  | { kind: 'none' }
  | { kind: 'extracting' }
  | { kind: 'found'; run: ExtractionRun; limitations: string[] }
  | { kind: 'error'; error: ClaimsError };

function ClaimCard({ claim }: { claim: ExtractedClaim }) {
  const judgment = isJudgmentKind(claim.kind);
  const note = claim.ambiguity_note?.trim();
  const attributionWarning = claim.attribution_warning?.trim();
  const status = claim.status ? (STATUS_LABELS[claim.status] ?? claim.status) : STATUS_LABELS.unchecked;
  const statusReason = claim.status_reason?.trim() || 'No evidence has been looked for yet.';
  return (
    <li className={`${styles.claim} ${judgment ? styles.claimJudgment : ''}`}>
      <p className={styles.kindRow}>
        <span className={`${styles.kindLabel} ${judgment ? styles.kindJudgment : ''}`}>{kindLabel(claim.kind)}</span>
        {claim.attributed && claim.kind !== 'quote' ? (
          <span className={styles.kindLabel}>Someone said this</span>
        ) : null}
      </p>
      <p className={styles.claimText}>{claim.text}</p>
      <p className={styles.claimMeta}>
        <span className={styles.metaLabel}>Who says so:</span> {claim.asserted_by}
      </p>
      <figure className={styles.quoteBlock}>
        <figcaption className={styles.metaLabel}>From the article:</figcaption>
        <blockquote className={styles.quote}>
          <p>“{claim.quote}”</p>
        </blockquote>
      </figure>
      <p className={styles.claimStatus}>
        <span className={styles.metaLabel}>Status: {status}.</span> {statusReason}
      </p>
      {attributionWarning ? (
        <p className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
          <span className={styles.badgeLabel}>Check who said this:</span> {attributionWarning}
        </p>
      ) : null}
      {note ? (
        <p className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
          <span className={styles.badgeLabel}>Unclear from the article alone:</span> {note}
        </p>
      ) : null}
      {claim.checkable === false ? (
        <p className={styles.judgmentNote}>A matter of judgment; evidence cannot settle it.</p>
      ) : null}
    </li>
  );
}

function RunDetails({ run }: { run: ExtractionRun }) {
  const calls = run.llm_calls;
  const tokensIn = calls.reduce(
    (sum, call) =>
      sum + call.usage.input_tokens + call.usage.cache_read_input_tokens + call.usage.cache_creation_input_tokens,
    0,
  );
  const tokensOut = calls.reduce((sum, call) => sum + call.usage.output_tokens, 0);
  const replayedCount = calls.filter((call) => call.replayed).length;
  const servedModels = Array.from(new Set(calls.map((call) => call.served_model))).filter((m) => m !== run.model);
  let replayed = 'No model calls were made';
  if (calls.length > 0) {
    if (replayedCount === calls.length) replayed = "Yes, replayed from Lumen's own record (no new model call)";
    else if (replayedCount === 0) replayed = 'No, the model was called for this run';
    else replayed = `Partly: ${replayedCount} of ${calls.length} calls replayed from Lumen's own record`;
  }
  const rows: Array<[string, string]> = [
    ['Model', run.model],
    ...(servedModels.length > 0 ? ([['Model that actually answered', servedModels.join(', ')]] as Array<[string, string]>) : []),
    ['Instructions used', `${run.prompt_id}, version ${run.prompt_version}`],
    ['Run', run.run_id],
    ['Model calls', formatCount(calls.length)],
    ['Estimated cost (US dollars)', formatCost(calls.map((call) => call.cost_usd))],
    ['Tokens in / out', `${formatCount(tokensIn)} / ${formatCount(tokensOut)}`],
    ['Replayed', replayed],
    ['Repeatability', NON_DETERMINISM],
  ];
  return (
    <details className={styles.tech}>
      <summary className={styles.techSummary}>Technical details</summary>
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

export function ClaimsSection({ documentId, onExtracted }: { documentId: string; onExtracted: () => void }) {
  const [state, setState] = useState<ClaimsState>({ kind: 'checking' });
  const busy = useRef(false);
  const controller = useRef<AbortController | null>(null);

  // Quietly look for claims already on record. This never starts a paid extraction.
  useEffect(() => {
    const abort = new AbortController();
    controller.current = abort;
    busy.current = false;
    setState({ kind: 'checking' });
    getExistingClaims(documentId, abort.signal).then((result) => {
      if (result.kind === 'aborted') return;
      if (result.kind === 'found') setState({ kind: 'found', run: result.run, limitations: result.limitations });
      else if (result.kind === 'none') setState({ kind: 'none' });
      else setState({ kind: 'error', error: result.error });
    });
    return () => abort.abort();
  }, [documentId]);

  async function startExtraction() {
    if (busy.current) return;
    busy.current = true;
    setState({ kind: 'extracting' });
    try {
      const result = await extractClaims(documentId, controller.current?.signal);
      if ('aborted' in result) return;
      if (result.ok) {
        setState({ kind: 'found', run: result.run, limitations: result.run.limitations });
        onExtracted();
      } else {
        setState({ kind: 'error', error: result.error });
        onExtracted(); // a failed attempt is also a recorded step
      }
    } finally {
      busy.current = false;
    }
  }

  async function checkAgain() {
    if (busy.current) return;
    busy.current = true;
    setState({ kind: 'checking' });
    try {
      const result = await getExistingClaims(documentId, controller.current?.signal);
      if (result.kind === 'aborted') return;
      if (result.kind === 'found') {
        setState({ kind: 'found', run: result.run, limitations: result.limitations });
        onExtracted();
      } else if (result.kind === 'none') setState({ kind: 'none' });
      else setState({ kind: 'error', error: result.error });
    } finally {
      busy.current = false;
    }
  }

  return (
    <section className={styles.section} aria-labelledby="claims-heading">
      <h2 id="claims-heading" className={styles.sectionTitle}>
        Claims
      </h2>

      <div className={styles.claimsArea} aria-live="polite" aria-busy={state.kind === 'checking' || state.kind === 'extracting'}>
        {state.kind === 'checking' ? <p className={styles.muted}>Looking for claims Lumen already listed…</p> : null}

        {state.kind === 'none' || state.kind === 'extracting' ? (
          <div className={styles.empty}>
            <p>
              Lumen can read this article and list the claims it makes, each tied to an exact quote. This uses a paid
              language model, so it only runs when you ask.
            </p>
            <p className={styles.muted}>Listing claims does not check them.</p>
            <button
              type="button"
              className={styles.button}
              onClick={startExtraction}
              disabled={state.kind === 'extracting'}
            >
              {state.kind === 'extracting' ? 'Finding the claims…' : 'Find the claims'}
            </button>
            {state.kind === 'extracting' ? (
              <p className={styles.loading}>
                <span className={styles.pulse} aria-hidden="true" />
                Reading the article for claims… this can take up to a minute.
              </p>
            ) : null}
          </div>
        ) : null}

        {state.kind === 'error' ? (
          <div
            className={`${styles.callout} ${state.error.tone === 'bad' ? styles.toneBad : styles.toneMiddle}`}
            role={state.error.tone === 'bad' ? 'alert' : undefined}
          >
            <p className={styles.calloutTitle}>
              <span className={styles.badgeLabel}>{state.error.tone === 'bad' ? 'Problem' : 'Not done'}</span>{' '}
              {state.error.title}
            </p>
            <p>{state.error.message}</p>
            {state.error.nextStep ? <p className={styles.muted}>{state.error.nextStep}</p> : null}
            {state.error.command ? <code className={styles.command}>{state.error.command}</code> : null}
            {state.error.retry ? (
              <button
                type="button"
                className={`${styles.button} ${styles.secondaryButton}`}
                onClick={state.error.retry === 'extract' ? startExtraction : checkAgain}
              >
                {state.error.retry === 'extract' ? 'Try again' : 'Check again'}
              </button>
            ) : null}
          </div>
        ) : null}

        {state.kind === 'found' ? <ClaimsList run={state.run} limitations={state.limitations} /> : null}
      </div>
    </section>
  );
}

function ClaimsList({ run, limitations }: { run: ExtractionRun; limitations: string[] }) {
  const claims = [...run.claims].sort((a, b) => a.quote_start - b.quote_start);
  const reasons = run.rejected.map((item) => item.reason);
  return (
    <div className={styles.claimsBody}>
      <p className={styles.claimsSummary}>{claimsSummary(run.stats.accepted, run.stats.rejected, reasons)}</p>
      <p className={`${styles.badge} ${styles.toneMiddle}`}>
        <span className={styles.badgeLabel}>Not checked</span> None of these claims has been checked against evidence
        yet.
      </p>
      <p className={styles.muted}>{NON_DETERMINISM}</p>

      {run.rejected.length > 0 ? (
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>
            Show what was thrown out ({formatCount(run.rejected.length)})
          </summary>
          <ul className={styles.rejectedList}>
            {run.rejected.map((item, index) => (
              <li key={index}>
                <p className={styles.rejectedText}>{item.text || '(empty)'}</p>
                <p className={styles.muted}>{rejectionReason(item.reason)}</p>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {claims.length > 0 ? (
        <ol className={styles.claimList}>
          {claims.map((claim) => (
            <ClaimCard key={claim.claim_id} claim={claim} />
          ))}
        </ol>
      ) : null}

      <ul className={styles.limits} aria-label="Limits of this claim list">
        {limitations.map((limit) => (
          <li key={limit}>{limit}</li>
        ))}
      </ul>
      <RunDetails run={run} />
    </div>
  );
}
