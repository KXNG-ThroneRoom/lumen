'use client';

import { claimsSummary, formatCost, formatCount, rejectionReason } from './format';
import type { ExtractionRun } from './types';
import styles from './inspect.module.css';

const NON_DETERMINISM =
  'A language model proposed these claims. A fresh run on the same text can differ slightly; this recorded run always replays exactly.';

function RunDetails({ run }: { run: ExtractionRun }) {
  const calls = run.llm_calls;
  const tokensIn = calls.reduce(
    (sum, call) =>
      sum + call.usage.input_tokens + call.usage.cache_read_input_tokens + call.usage.cache_creation_input_tokens,
    0,
  );
  const tokensOut = calls.reduce((sum, call) => sum + call.usage.output_tokens, 0);
  const servedModels = Array.from(new Set(calls.map((call) => call.served_model))).filter((model) => model !== run.model);
  const rows: Array<[string, string]> = [
    ['Model', run.model],
    ...(servedModels.length > 0
      ? ([['Model that actually answered', servedModels.join(', ')]] as Array<[string, string]>)
      : []),
    ['Instructions used', `${run.prompt_id}, version ${run.prompt_version}`],
    ['Run', run.run_id],
    ['Model calls', formatCount(calls.length)],
    ['Estimated cost (US dollars)', formatCost(calls.map((call) => call.cost_usd))],
    ['Tokens in / out', `${formatCount(tokensIn)} / ${formatCount(tokensOut)}`],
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

export function ClaimsSection({ run, disclosures }: { run: ExtractionRun; disclosures: string[] }) {
  const reasons = run.rejected.map((item) => item.reason);
  return (
    <details className={styles.textDetails}>
      <summary className={styles.summaryButton}>How the claims were listed</summary>
      <div className={styles.panelBody}>
        <p className={styles.claimsSummary}>{claimsSummary(run.stats.accepted, run.stats.rejected, reasons)}</p>
        {run.rejected.length > 0 ? (
          <ul className={styles.rejectedList} aria-label="What was thrown out">
            {run.rejected.map((item, index) => (
              <li key={index}>
                <p className={styles.rejectedText}>{item.text || '(empty)'}</p>
                <p className={styles.muted}>{rejectionReason(item.reason)}</p>
              </li>
            ))}
          </ul>
        ) : null}
        <ul className={styles.limits} aria-label="Which steps used a model">
          {disclosures.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
        <RunDetails run={run} />
      </div>
    </details>
  );
}
