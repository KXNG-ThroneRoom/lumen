'use client';

import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { listChallenges, submitChallenge } from './api';
import { ErrorCallout } from './ErrorCallout';
import { formatTime, humanize } from './format';
import type { ChallengeList, ChallengeSubmission, ChallengeTarget, InspectError } from './types';
import styles from './inspect.module.css';

const MAX_QUOTE = 300;
const MAX_WORDS = 1000;

export function ChallengePanel({
  documentId,
  targets,
  selected,
  open,
  onToggle,
  onSelect,
  onRecordChanged,
}: {
  documentId: string;
  targets: ChallengeTarget[];
  selected: ChallengeTarget | null;
  open: boolean;
  onToggle: (open: boolean) => void;
  onSelect: (target: ChallengeTarget) => void;
  onRecordChanged: () => void;
}) {
  const [list, setList] = useState<ChallengeList | null>(null);
  const [error, setError] = useState<InspectError | null>(null);
  const [problem, setProblem] = useState('');
  const [evidence, setEvidence] = useState('');
  const [correction, setCorrection] = useState('');
  const [severity, setSeverity] = useState<ChallengeSubmission['severity']>('medium');
  const [role, setRole] = useState<ChallengeSubmission['submitted_by_label']>('public_submitter');
  const [reproducible, setReproducible] = useState(false);
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const panel = useRef<HTMLDetailsElement | null>(null);
  const target = selected ?? targets[0] ?? null;
  const options = target && !targets.some((item) => item.id === target.id) ? [target, ...targets] : targets;

  const reload = useCallback(
    async (signal?: AbortSignal) => {
      const result = await listChallenges(documentId, signal);
      if (signal?.aborted) return;
      if (result.ok) setList(result.data);
      else setError(result.error);
    },
    [documentId],
  );

  useEffect(() => {
    const abort = new AbortController();
    void reload(abort.signal);
    return () => abort.abort();
  }, [reload]);

  useEffect(() => {
    if (!selected) return;
    setSent(false);
    panel.current?.scrollIntoView({ block: 'start' });
    panel.current?.querySelector('textarea')?.focus({ preventScroll: true });
  }, [selected]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!target || sending) return;
    if (!problem.trim() || !evidence.trim() || !correction.trim()) {
      setError({ tone: 'middle', title: 'Three answers are needed', message: 'Fill in all three text boxes.' });
      return;
    }
    setSending(true);
    setError(null);
    setSent(false);
    const result = await submitChallenge({
      subject_document_id: documentId,
      target_kind: target.kind,
      target_id: target.id,
      quoted_text: target.quotedText.slice(0, MAX_QUOTE),
      failure_mode: problem,
      evidence_submitted: evidence,
      rule_version_referenced: target.ruleVersion,
      proposed_correction: correction,
      severity,
      reproducible,
      submitted_by_label: role,
    });
    setSending(false);
    if (!result.ok) {
      setError(result.error);
      return;
    }
    setProblem('');
    setEvidence('');
    setCorrection('');
    setSent(true);
    await reload();
    onRecordChanged();
  }

  return (
    <details
      ref={panel}
      className={styles.textDetails}
      open={open}
      onToggle={(event) => onToggle(event.currentTarget.open)}
    >
      <summary className={styles.summaryButton}>Challenges{list ? ` (${list.total})` : ''}</summary>
      <div className={styles.panelBody}>
        <p className={styles.muted}>
          Think Lumen got something wrong? Say what and why. A challenge is added to the record; it does not change a result.
        </p>

        {list && list.challenges.length > 0 ? (
          <ul className={styles.claimList}>
            {list.challenges.map(({ challenge, effective_status: status, resolutions }) => (
              <li key={challenge.challenge_id} className={styles.claim}>
                <p className={styles.kindRow}>
                  <span className={styles.kindLabel}>{humanize(status)}</span>
                  <span className={styles.kindLabel}>{humanize(challenge.target_kind)}</span>
                </p>
                <blockquote className={styles.quote}>
                  <p>“{challenge.quoted_text}”</p>
                </blockquote>
                <p>{challenge.failure_mode}</p>
                <p className={styles.claimMeta}>
                  <span className={styles.metaLabel}>Evidence given:</span> {challenge.evidence_submitted}
                </p>
                <p className={styles.claimMeta}>
                  <span className={styles.metaLabel}>Suggested correction:</span> {challenge.proposed_correction}
                </p>
                <p className={styles.claimMeta}>
                  {humanize(challenge.submitted_by_label)} (not verified), {formatTime(challenge.created_at)}
                </p>
                {resolutions.map((item) => (
                  <p key={item.resolution_id} className={styles.claimMeta}>
                    <span className={styles.metaLabel}>{humanize(item.status)}:</span> {item.reason} ({item.resolver_label},{' '}
                    {formatTime(item.resolved_at)})
                  </p>
                ))}
              </li>
            ))}
          </ul>
        ) : null}

        {target ? (
          <form className={styles.challengeForm} onSubmit={(event) => void handleSubmit(event)} noValidate>
            <div className={styles.field}>
              <label htmlFor="challenge-target" className={styles.label}>
                What you are challenging
              </label>
              <select
                id="challenge-target"
                className={styles.input}
                value={target.id}
                onChange={(event) => {
                  const next = options.find((item) => item.id === event.target.value);
                  if (next) onSelect(next);
                }}
                disabled={sending}
              >
                {options.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
              </select>
              <p className={styles.hint}>“{target.quotedText.slice(0, MAX_QUOTE)}”</p>
            </div>
            <div className={styles.field}>
              <label htmlFor="challenge-problem" className={styles.label}>
                What is wrong
              </label>
              <textarea
                id="challenge-problem"
                className={`${styles.input} ${styles.textarea}`}
                rows={3}
                maxLength={MAX_WORDS}
                value={problem}
                onChange={(event) => setProblem(event.target.value)}
                disabled={sending}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="challenge-evidence" className={styles.label}>
                Your evidence
              </label>
              <textarea
                id="challenge-evidence"
                className={`${styles.input} ${styles.textarea}`}
                rows={3}
                maxLength={MAX_WORDS}
                value={evidence}
                onChange={(event) => setEvidence(event.target.value)}
                disabled={sending}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="challenge-correction" className={styles.label}>
                What it should say instead
              </label>
              <textarea
                id="challenge-correction"
                className={`${styles.input} ${styles.textarea}`}
                rows={3}
                maxLength={MAX_WORDS}
                value={correction}
                onChange={(event) => setCorrection(event.target.value)}
                disabled={sending}
              />
            </div>
            <div className={styles.field}>
              <label htmlFor="challenge-severity" className={styles.label}>
                How serious it is
              </label>
              <select
                id="challenge-severity"
                className={styles.input}
                value={severity}
                onChange={(event) => setSeverity(event.target.value as ChallengeSubmission['severity'])}
                disabled={sending}
              >
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
                <option value="blocking">Blocking</option>
              </select>
            </div>
            <div className={styles.field}>
              <label htmlFor="challenge-role" className={styles.label}>
                You are
              </label>
              <select
                id="challenge-role"
                className={styles.input}
                value={role}
                onChange={(event) => setRole(event.target.value as ChallengeSubmission['submitted_by_label'])}
                disabled={sending}
              >
                <option value="public_submitter">A reader</option>
                <option value="publisher_right_of_reply">The publisher, replying</option>
                <option value="auditor">An auditor</option>
              </select>
            </div>
            <div className={styles.optionRow}>
              <input
                id="challenge-repeat"
                type="checkbox"
                className={styles.checkbox}
                checked={reproducible}
                onChange={(event) => setReproducible(event.target.checked)}
                disabled={sending}
              />
              <label htmlFor="challenge-repeat" className={styles.optionLabel}>
                Someone else can repeat what I found
              </label>
            </div>
            <p className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
              <span className={styles.badgeLabel}>Permanent</span> An entry cannot be edited or removed, and anyone who can open
              this Lumen can read it. Leave out private details.
            </p>
            <button type="submit" className={`${styles.button} ${styles.secondaryButton}`} disabled={sending}>
              {sending ? 'Recording…' : 'Add to the record'}
            </button>
          </form>
        ) : null}

        <div aria-live="polite" className={styles.liveArea}>
          {error ? <ErrorCallout error={error} /> : null}
          {sent ? (
            <p className={styles.badge}>
              <span className={styles.badgeLabel}>Recorded</span> Your challenge is in the list above.
            </p>
          ) : null}
        </div>

        {list ? (
          <ul className={styles.limits} aria-label="Limits of challenges">
            {list.limitations.map((limit) => (
              <li key={limit}>{limit}</li>
            ))}
          </ul>
        ) : null}
      </div>
    </details>
  );
}
