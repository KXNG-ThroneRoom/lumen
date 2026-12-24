'use client';

import { useEffect, useMemo, useState } from 'react';
import { getClaimsRun, getCoverage, getRecord } from './api';
import { BackgroundSection } from './BackgroundSection';
import { BriefingSection, OpenQuestions } from './BriefingSection';
import { ChallengePanel } from './ChallengePanel';
import type { RelatedDocuments } from './ClaimCard';
import { ClaimsSection } from './ClaimsSection';
import { ErrorCallout } from './ErrorCallout';
import {
  describeStep,
  formatCount,
  formatPublished,
  formatTime,
  humanize,
  metaList,
  metaNumber,
  metaText,
  sourceCount,
  webAddress,
} from './format';
import { FramingPanel } from './FramingPanel';
import { GlanceSection } from './GlanceSection';
import { ProvenancePanel } from './ProvenancePanel';
import { MissingWords, ReadWords } from './ReadWords';
import { SourcesSection } from './SourcesSection';
import { UnmentionedSection } from './UnmentionedSection';
import type {
  AnalysisState,
  AnalyzeOptions,
  AuditVerification,
  ChallengeTarget,
  CoverageReport,
  DocumentBriefing,
  ExtractionRun,
  LedgerEvent,
  Subject,
} from './types';
import styles from './inspect.module.css';

function TechnicalDetails({ event }: { event: LedgerEvent }) {
  const extractor = [metaText(event.metadata.extractor), metaText(event.metadata.extractor_version)].filter(Boolean).join(' ');
  const resolvedIp = metaText(event.metadata.resolved_ip);
  const redirects = metaList(event.metadata.redirect_chain);
  const rows: Array<[string, string]> = [
    ['Step number in the record', String(event.seq)],
    ['Step fingerprint', event.event_hash],
    ['Previous step fingerprint', event.previous_event_hash],
    ['Input fingerprint', event.input_hash],
    ['Output fingerprint', event.output_hash],
  ];
  if (extractor) rows.push(['Extractor', extractor]);
  if (resolvedIp) rows.push(['Server address used', resolvedIp]);
  if (redirects.length > 0) rows.push(['Redirects followed', redirects.join(' → ')]);
  rows.push(['Software version', event.code_version]);

  return (
    <details className={styles.tech}>
      <summary className={styles.techSummary}>Technical details</summary>
      <p className={styles.techReason}>{event.reason}</p>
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

function Progress({ analysis, events }: { analysis: Extract<AnalysisState, { kind: 'running' }>; events: LedgerEvent[] }) {
  const { options } = analysis;
  const compares = options.discover || Boolean(options.relatedUrls?.length || options.relatedDocumentIds?.length);
  const steps = [
    { operation: 'claims_extracted', label: 'List the claims and check each quote' },
    {
      operation: 'coverage_clustered',
      label: options.discover
        ? 'Search for related coverage and group copies'
        : compares
          ? 'Open the other articles and group copies'
          : 'Skip the search for related coverage',
    },
    { operation: 'evidence_checked', label: 'Look for passages for and against' },
    { operation: 'briefing_generated', label: 'Apply the scoring rules' },
  ];
  const seen = new Set(events.filter((event) => event.seq > analysis.baselineSeq).map((event) => event.operation));
  const furthest = steps.reduce((last, step, index) => (seen.has(step.operation) ? index : last), -1);
  return (
    <div className={styles.card} aria-live="polite">
      <p className={styles.loadingLine}>
        <span className={styles.pulse} aria-hidden="true" />
        Working through the article. This often takes a few minutes.
      </p>
      <ol className={styles.progress}>
        {steps.map((step, index) => {
          const state = index <= furthest ? 'Done' : index === furthest + 1 ? 'Now' : 'Next';
          return (
            <li key={step.operation} className={state === 'Next' ? styles.progressNext : undefined}>
              <span className={styles.progressState}>{state}</span> {step.label}
            </li>
          );
        })}
      </ol>
      <p className={styles.muted}>
        {analysis.detached
          ? 'The local web server stopped waiting, so this page is now following the record until Lumen finishes.'
          : 'You can leave this page open, or reload it later to pick up what was recorded.'}
      </p>
    </div>
  );
}

function challengeTargets(briefing: DocumentBriefing | null, coverage: CoverageReport | null): ChallengeTarget[] {
  if (!briefing) return [];
  const targets: ChallengeTarget[] = briefing.scored_claims.map((claim, index) => ({
    kind: 'claim',
    id: claim.claim_id,
    label: `Claim ${index + 1}`,
    quotedText: claim.quote,
    ruleVersion: briefing.rule_version,
  }));
  if (coverage) {
    targets.push({
      kind: 'coverage_report',
      id: coverage.report_id,
      label: 'The count of independent sources',
      quotedText: `${coverage.total_articles} articles, ${sourceCount(
        coverage.independent_evidence_streams,
        coverage.streams_may_be_too_high,
      )} independent sources`,
      ruleVersion: coverage.rule_version,
    });
  }
  targets.push(
    {
      kind: 'briefing',
      id: briefing.briefing_id,
      label: 'The briefing as a whole',
      quotedText: `Briefing ${briefing.briefing_id}`,
      ruleVersion: briefing.rule_version,
    },
    {
      kind: 'rule_version',
      id: briefing.rule_version,
      label: 'The scoring rules',
      quotedText: `Scoring rules ${briefing.rule_version}`,
      ruleVersion: briefing.rule_version,
    },
  );
  return targets;
}

export function InspectResultView({
  subject,
  events,
  ledger,
  analysis,
  discover,
  canAddImageText,
  onAnalyze,
  onAddImageText,
  onRecordChanged,
}: {
  subject: Subject;
  events: LedgerEvent[];
  ledger: AuditVerification | null;
  analysis: AnalysisState;
  discover: boolean;
  canAddImageText: boolean;
  onAnalyze: (options: AnalyzeOptions) => void;
  onAddImageText: (text: string, title?: string) => void;
  onRecordChanged: () => void;
}) {
  const { document } = subject;
  const documentId = document.document_id;
  const [run, setRun] = useState<ExtractionRun | null>(null);
  const [coverage, setCoverage] = useState<CoverageReport | null>(null);
  const [related, setRelated] = useState<RelatedDocuments>({});
  const [target, setTarget] = useState<ChallengeTarget | null>(null);
  const [challengesOpen, setChallengesOpen] = useState(false);

  const briefing =
    analysis.kind === 'done' ? analysis.briefing : analysis.kind === 'running' || analysis.kind === 'error' ? analysis.partial : null;
  const briefingId = briefing?.briefing_id ?? null;
  const reportId = briefing?.independence_summary.report_id ?? null;

  useEffect(() => {
    if (!briefingId || !briefing) return;
    const abort = new AbortController();
    void (async () => {
      const [claims, report] = await Promise.all([
        getClaimsRun(documentId, abort.signal),
        reportId ? getCoverage(documentId, abort.signal) : Promise.resolve(null),
      ]);
      if (abort.signal.aborted) return;
      const matching = report && report.report_id === reportId ? report : null;
      setRun(claims);
      setCoverage(matching);
      const wanted = new Set(matching?.analyzed_document_ids ?? []);
      for (const claim of briefing.scored_claims) {
        for (const item of [
          ...claim.supporting_quotes,
          ...claim.contradicting_quotes,
          ...claim.conflicting_quotes,
          ...(claim.disputed_quotes ?? []),
          ...(claim.partial_quotes ?? []),
          ...(claim.partly_contradicting_quotes ?? []),
          ...(claim.other_count_quotes ?? []),
          ...(claim.related_quotes ?? []),
        ]) {
          wanted.add(item.document_id);
        }
      }
      wanted.delete(documentId);
      const records = await Promise.all(Array.from(wanted, (id) => getRecord(id, abort.signal)));
      if (abort.signal.aborted) return;
      setRelated(Object.fromEntries(records.flatMap((item) => (item.ok ? [[item.data.document.document_id, item.data.document]] : []))));
    })();
    return () => abort.abort();
  }, [briefing, briefingId, documentId, reportId]);

  const targets = useMemo(() => challengeTargets(briefing, coverage), [briefing, coverage]);
  const isImage = (document.raw_content_type ?? '').startsWith('image/');
  const readFromImage = isImage && subject.reading?.source === 'machine_read';
  const words = metaNumber(document.metadata.word_count);
  const publisher = document.site_name ?? metaText(document.metadata.source_label);
  const originalUrl = webAddress(document.final_url ?? document.requested_url);
  const facts = [
    publisher ?? 'Publisher not stated',
    document.authors.length > 0 ? `By ${document.authors.join(', ')}` : null,
    document.published_at ? formatPublished(document.published_at) : 'Date not stated',
    words ? `${formatCount(words)} words` : null,
  ].filter(Boolean);
  const running = analysis.kind === 'running';
  const fallbackTitle = isImage ? 'Screenshot' : document.input_method === 'url' ? 'Untitled page' : 'Pasted text';

  function challenge(next: ChallengeTarget) {
    setTarget({ ...next });
    setChallengesOpen(true);
  }

  return (
    <div className={styles.result}>
      {ledger && !ledger.valid ? (
        <div className={`${styles.callout} ${styles.toneBad}`} role="alert">
          <p className={styles.calloutTitle}>
            <span className={styles.badgeLabel}>Warning</span>{' '}
            Lumen&apos;s record of its own steps is not consistent
          </p>
          <p>A recorded step no longer matches the one before it. Treat this result with extra care.</p>
          {ledger.errors.length > 0 ? <p className={styles.wrap}>{ledger.errors[0]}</p> : null}
        </div>
      ) : null}
      <article className={styles.card} aria-labelledby="article-title">
        <h2 id="article-title" className={styles.articleTitle}>
          {document.title ?? fallbackTitle}
        </h2>
        <p className={styles.muted}>{facts.join(' · ')}</p>
        <p className={styles.note}>
          {document.input_method === 'url'
            ? 'These details come from the page itself and were not checked. '
            : 'You supplied this. Lumen cannot confirm where it came from, who wrote it or whether it is complete. '}
          {readFromImage ? 'Software read the words from the image, so check quotes against it. ' : ''}
          {originalUrl ? (
            <a href={originalUrl} target="_blank" rel="noopener noreferrer" className={styles.link}>
              Open the original
            </a>
          ) : null}
        </p>
        {subject.ignoredDetails.length > 0 ? (
          <p className={styles.badge}>
            <span className={styles.badgeLabel}>First details kept</span> New values for{' '}
            {subject.ignoredDetails.map((item) => humanize(item).toLowerCase()).join(', ')} were not used, because this was saved
            earlier with other details.
          </p>
        ) : null}
        {subject.warnings.length > 0 ? (
          <div className={`${styles.callout} ${styles.toneMiddle}`} role="note">
            <p className={styles.calloutTitle}>
              <span className={styles.badgeLabel}>Heads up</span> Lumen noticed something about this page
            </p>
            <ul className={styles.plainList}>
              {subject.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </article>

      {analysis.kind === 'no_text' ? (
        <MissingWords reading={subject.reading} canAdd={canAddImageText} onAdd={onAddImageText} />
      ) : null}
      {running ? <Progress analysis={analysis} events={events} /> : null}
      {analysis.kind === 'idle' ? (
        <div className={styles.empty}>
          <p>This was saved, but it has not been analyzed yet.</p>
          <button type="button" className={styles.button} onClick={() => onAnalyze({ discover })}>
            Show me the evidence
          </button>
        </div>
      ) : null}
      {analysis.kind === 'error' ? (
        <ErrorCallout error={analysis.error}>
          {analysis.partial ? <p>What was recorded before that is shown below.</p> : null}
          {analysis.error.retry ? (
            <button
              type="button"
              className={`${styles.button} ${styles.secondaryButton}`}
              onClick={() => onAnalyze({ discover })}
            >
              Try again
            </button>
          ) : null}
        </ErrorCallout>
      ) : null}

      {briefing && !running ? <GlanceSection briefing={briefing} related={related} /> : null}
      {readFromImage && subject.reading ? (
        <ReadWords
          reading={subject.reading}
          text={subject.readText}
          title={document.title}
          canCorrect={canAddImageText}
          onCorrect={onAddImageText}
        />
      ) : null}
      {briefing ? (
        <BriefingSection briefing={briefing} run={run} related={related} inProgress={running} onChallenge={challenge} />
      ) : null}
      {briefing?.unmentioned_details && !running ? <UnmentionedSection found={briefing.unmentioned_details} /> : null}
      {briefing && !running ? <OpenQuestions questions={briefing.unresolved_questions} /> : null}
      {briefing?.background && !running ? <BackgroundSection context={briefing.background} /> : null}
      {briefing && !running ? (
        <SourcesSection
          briefing={briefing}
          coverage={coverage}
          related={related}
          busy={running}
          discover={discover}
          onAnalyze={onAnalyze}
        />
      ) : null}

      <section className={styles.section} aria-labelledby="steps-heading">
        <h2 id="steps-heading" className={styles.sectionTitle}>
          What Lumen did
        </h2>
        {ledger === null ? null : ledger.valid ? (
          <p className={styles.badge}>
            <span className={styles.badgeLabel}>Record consistent</span>{' '}
            {`${formatCount(ledger.event_count)} entries checked.`} This checks the record Lumen keeps of its own steps. It cannot detect a record that was cut short or rebuilt, and it says
            nothing about whether the article is accurate.
          </p>
        ) : (
          <p className={`${styles.badge} ${styles.toneBad}`}>
            <span className={styles.badgeLabel}>Warning</span> The record is not consistent. See the top of this result.
          </p>
        )}
        <p className={styles.muted}>
          {subject.alreadyStored ? 'Lumen already had this exact copy, so its earlier steps are listed too. ' : ''}
          Lumen keeps an exact copy of what it read and shows only short quotes.
        </p>
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>Every recorded step ({formatCount(events.length)}), oldest first</summary>
          <div className={styles.panelBody}>
            <ol className={styles.steps}>
              {events.map((event, index) => (
                <li key={event.event_id} className={styles.step}>
                  <span className={styles.stepNumber} aria-hidden="true">
                    {index + 1}
                  </span>
                  <div className={styles.stepBody}>
                    <p className={styles.stepText}>{describeStep(event.operation, event.reason)}</p>
                    <p className={styles.stepTime}>
                      <time dateTime={event.timestamp}>{formatTime(event.timestamp)}</time>
                    </p>
                    <TechnicalDetails event={event} />
                  </div>
                </li>
              ))}
            </ol>
          </div>
        </details>
        {run && briefing ? <ClaimsSection run={run} disclosures={briefing.model_disclosures} /> : null}
      </section>

      <section className={styles.section} aria-labelledby="more-heading">
        <h2 id="more-heading" className={styles.sectionTitle}>
          Look closer
        </h2>
        <ProvenancePanel document={document} isImage={isImage} />
        {document.text_sha256 && !running ? (
          <FramingPanel documentId={documentId} onChallenge={challenge} onRecordChanged={onRecordChanged} />
        ) : null}
        {!running ? (
          <ChallengePanel
            documentId={documentId}
            targets={targets}
            selected={target}
            open={challengesOpen}
            onToggle={setChallengesOpen}
            onSelect={challenge}
            onRecordChanged={onRecordChanged}
          />
        ) : null}
      </section>

      {!briefing && !isImage && subject.limitations.length > 0 ? (
        <section className={styles.section} aria-labelledby="limits-heading">
          <h2 id="limits-heading" className={styles.sectionTitle}>
            Limits of this result
          </h2>
          <ul className={styles.limits}>
            {subject.limitations.map((limit) => (
              <li key={limit}>{limit}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className={styles.section} aria-labelledby="about-heading">
        <h2 id="about-heading" className={styles.sectionTitle}>
          About Lumen
        </h2>
        <div className={styles.about}>
          <p>Lumen exposes methods, evidence, claims, uncertainty, and provenance.</p>
          <p>Lumen helps humans reason; it does not replace judgment.</p>
          <p>Unknown, unresolved, and contested are valid outcomes.</p>
          <p>
            <a
              href="https://github.com/KXNG-ThroneRoom/lumen/blob/main/LIMITATIONS.md"
              target="_blank"
              rel="noopener noreferrer"
              className={`${styles.link} ${styles.tapLink}`}
            >
              Read Lumen&apos;s limitations
            </a>
          </p>
        </div>
      </section>
    </div>
  );
}
