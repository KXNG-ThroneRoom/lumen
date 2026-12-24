'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  analysisError,
  analyze,
  getBriefing,
  getLedgerStatus,
  getProvenance,
  getRecord,
  ingest,
  subjectFromRecord,
} from './api';
import { ErrorCallout } from './ErrorCallout';
import { metaText } from './format';
import { InspectResultView } from './InspectResultView';
import { IntakeForm } from './IntakeForm';
import type {
  AnalysisState,
  AnalyzeOptions,
  AuditVerification,
  IngestMode,
  InspectError,
  LedgerEvent,
  ScreenshotSubmission,
  Subject,
  Submission,
} from './types';
import styles from './inspect.module.css';

const POLL_MS = 2_500;
const GIVE_UP_MS = 20 * 60 * 1000;
const FAILED_STEPS = new Set(['claims_extraction_failed', 'evidence_check_failed']);

const LOADING_TEXT: Record<IngestMode, string> = {
  url: 'Fetching the page… This can take up to half a minute.',
  text: 'Saving the text…',
  screenshot: 'Saving the image and reading its words…',
};

function pause(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = window.setTimeout(finish, POLL_MS);
    function finish() {
      window.clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    }
    signal.addEventListener('abort', finish);
  });
}

function lastSeq(events: LedgerEvent[]): number {
  return events.reduce((highest, event) => Math.max(highest, event.seq), -1);
}

export default function InspectPage() {
  const [mode, setMode] = useState<IngestMode>('url');
  const [discover, setDiscover] = useState(true);
  const [ingesting, setIngesting] = useState(false);
  const [opening, setOpening] = useState(false);
  const [ingestError, setIngestError] = useState<InspectError | null>(null);
  const [subject, setSubject] = useState<Subject | null>(null);
  const [events, setEvents] = useState<LedgerEvent[]>([]);
  const [ledger, setLedger] = useState<AuditVerification | null>(null);
  const [analysis, setAnalysis] = useState<AnalysisState>({ kind: 'idle' });
  const [lastImage, setLastImage] = useState<ScreenshotSubmission | null>(null);
  const inFlight = useRef(false);
  const results = useRef<HTMLDivElement | null>(null);
  const controller = useRef<AbortController | null>(null);
  const running = analysis.kind === 'running';

  const refreshRecord = useCallback(async (documentId: string, signal?: AbortSignal) => {
    const [record, status] = await Promise.all([getRecord(documentId, signal), getLedgerStatus(signal)]);
    if (signal?.aborted) return;
    if (record.ok) setEvents(record.data.audit_events);
    if (status) setLedger(status);
  }, []);

  const startAnalysis = useCallback(
    async (documentId: string, options: AnalyzeOptions) => {
      controller.current?.abort();
      const abort = new AbortController();
      controller.current = abort;
      const signal = abort.signal;
      setAnalysis({ kind: 'running', options, baselineSeq: Number.MAX_SAFE_INTEGER, detached: false, partial: null });

      const before = await getRecord(documentId, signal);
      if (signal.aborted) return;
      if (!before.ok) {
        setAnalysis({ kind: 'error', error: { ...before.error, retry: 'analyze' }, partial: null });
        return;
      }
      const baseline = lastSeq(before.data.audit_events);
      setEvents(before.data.audit_events);
      setAnalysis({ kind: 'running', options, baselineSeq: baseline, detached: false, partial: null });

      let settled = false;
      const finish = async (next: AnalysisState) => {
        if (settled || signal.aborted) return;
        settled = true;
        await refreshRecord(documentId, signal);
        if (!signal.aborted) setAnalysis(next);
      };
      const fail = async (error: Extract<AnalysisState, { kind: 'error' }>['error']) => {
        const kept = await getBriefing(documentId, signal);
        await finish({ kind: 'error', error, partial: kept.ok && kept.data.scored_claims.length > 0 ? kept.data : null });
      };

      const watch = async () => {
        const started = Date.now();
        let showedClaims = false;
        while (!settled && !signal.aborted && Date.now() - started < GIVE_UP_MS) {
          await pause(signal);
          if (settled || signal.aborted) return;
          const record = await getRecord(documentId, signal);
          if (settled || signal.aborted || !record.ok) continue;
          setEvents(record.data.audit_events);
          const fresh = record.data.audit_events.filter((event) => event.seq > baseline);
          const failed = fresh.find((event) => FAILED_STEPS.has(event.operation));
          if (failed) {
            const code = metaText(failed.metadata.code) ?? '';
            await fail(analysisError(code, `${failed.reason} The recorded reason is "${code || 'not given'}".`));
            return;
          }
          if (fresh.some((event) => event.operation === 'briefing_generated')) {
            const briefing = await getBriefing(documentId, signal);
            if (briefing.ok) {
              await finish({ kind: 'done', briefing: briefing.data });
              return;
            }
          }
          if (!showedClaims && fresh.some((event) => event.operation === 'claims_extracted')) {
            const early = await getBriefing(documentId, signal);
            if (early.ok && !settled && !signal.aborted) {
              showedClaims = true;
              setAnalysis((current) => (current.kind === 'running' ? { ...current, partial: early.data } : current));
            }
          }
        }
        if (!settled && !signal.aborted) {
          await fail({
            tone: 'middle',
            title: 'This is taking much longer than expected',
            message: 'The page stopped checking. Lumen may still finish in the background.',
            nextStep: 'Reload this page later to see what was recorded.',
            retry: 'analyze',
          });
        }
      };

      void watch();
      const reply = await analyze(documentId, options, signal);
      if (reply.kind === 'done') await finish({ kind: 'done', briefing: reply.briefing });
      else if (reply.kind === 'error') await fail(reply.error);
      else if (reply.kind === 'stopped_waiting' && !settled && !signal.aborted) {
        setAnalysis((current) => (current.kind === 'running' ? { ...current, detached: true } : current));
      }
    },
    [refreshRecord],
  );

  useEffect(() => {
    const documentId = new URLSearchParams(window.location.search).get('document');
    const abort = new AbortController();
    if (documentId) {
      controller.current = abort;
      setOpening(true);
      void (async () => {
        const record = await getRecord(documentId, abort.signal);
        if (abort.signal.aborted) return;
        if (!record.ok) {
          setIngestError(record.error);
          setOpening(false);
          return;
        }
        const isImage = (record.data.document.raw_content_type ?? '').startsWith('image/');
        const [briefing, status, provenance] = await Promise.all([
          getBriefing(documentId, abort.signal),
          getLedgerStatus(abort.signal),
          isImage ? getProvenance(documentId, abort.signal) : Promise.resolve(null),
        ]);
        if (abort.signal.aborted) return;
        const opened = {
          ...subjectFromRecord(record.data),
          reading: provenance?.ok ? (provenance.data.latest?.text_reading ?? null) : null,
        };
        setSubject(opened);
        setEvents(opened.events);
        setLedger(status);
        if (briefing.ok && briefing.data.scored_claims.length > 0) setAnalysis({ kind: 'done', briefing: briefing.data });
        else if (opened.document.text_sha256 === null) setAnalysis({ kind: 'no_text' });
        setOpening(false);
      })();
    }
    return () => {
      abort.abort();
      controller.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (ingesting || opening || subject || ingestError) results.current?.scrollIntoView({ block: 'start' });
  }, [ingesting, opening, subject, ingestError]);

  async function handleSubmit(submission: Submission) {
    if (inFlight.current) return;
    inFlight.current = true;
    controller.current?.abort();
    setOpening(false);
    setIngesting(true);
    setIngestError(null);
    setSubject(null);
    setAnalysis({ kind: 'idle' });
    setLastImage(submission.mode === 'screenshot' ? submission.body : null);
    try {
      const result = await ingest(submission);
      if (!result.ok) {
        setIngestError(result.error);
        return;
      }
      const next = result.subject;
      const documentId = next.document.document_id;
      setSubject(next);
      setEvents(next.events);
      setLedger(next.ledger);
      window.history.replaceState(null, '', `?document=${encodeURIComponent(documentId)}`);
      if (next.document.text_sha256 === null) setAnalysis({ kind: 'no_text' });
      else void startAnalysis(documentId, { discover });
    } finally {
      inFlight.current = false;
      setIngesting(false);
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
          <h1 className={styles.title}>See the evidence behind a story</h1>
          <p className={styles.lede}>
            Add an article or a screenshot. Lumen lists its claims with exact quotes, looks for evidence for and against,
            and shows every step it took. It does not hand down a verdict.
          </p>
        </header>

        <IntakeForm
          mode={mode}
          onModeChange={setMode}
          busy={ingesting || running}
          busyLabel={ingesting ? 'Reading…' : 'Working…'}
          discover={discover}
          onDiscoverChange={setDiscover}
          onSubmit={(submission) => void handleSubmit(submission)}
        />

        <div className={styles.status} ref={results}>
          <div aria-live="polite" className={styles.liveArea}>
            {ingesting || opening ? (
              <p className={styles.loading}>
                <span className={styles.pulse} aria-hidden="true" />
                {ingesting ? LOADING_TEXT[mode] : 'Opening the saved record…'}
              </p>
            ) : null}

            {ingestError ? (
              <ErrorCallout error={ingestError} label="Could not read">
                {mode === 'url' && !ingestError.command ? (
                  <button
                    type="button"
                    className={`${styles.button} ${styles.secondaryButton}`}
                    onClick={() => {
                      setIngestError(null);
                      setMode('text');
                    }}
                  >
                    Paste the text instead
                  </button>
                ) : null}
              </ErrorCallout>
            ) : null}
          </div>

          {subject ? (
            <InspectResultView
              key={subject.document.document_id}
              subject={subject}
              events={events}
              ledger={ledger}
              analysis={analysis}
              discover={discover}
              canAddImageText={lastImage !== null}
              onAnalyze={(options) => void startAnalysis(subject.document.document_id, options)}
              onAddImageText={(text, title) => {
                if (lastImage) void handleSubmit({ mode: 'screenshot', body: { ...lastImage, ocr_text: text, title } });
              }}
              onRecordChanged={() => void refreshRecord(subject.document.document_id)}
            />
          ) : null}
        </div>
      </div>
    </main>
  );
}
