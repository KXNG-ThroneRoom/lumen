'use client';

import { useState, type FormEvent } from 'react';
import { looksLikeHttpUrl, storeText } from './api';
import { SourceLink, sourceName, type RelatedDocuments } from './ClaimCard';
import { countOf, joinReason, sourceCount } from './format';
import type { AnalyzeOptions, CoverageCluster, CoverageReport, DocumentBriefing } from './types';
import styles from './inspect.module.css';

const MAX_LINKS = 10;
const NOTES_LEFT_OPEN = 2;

function CompareForm({
  documentId,
  known,
  busy,
  startOpen,
  onAnalyze,
}: {
  documentId: string;
  known: string[];
  busy: boolean;
  startOpen: boolean;
  onAnalyze: (options: AnalyzeOptions) => void;
}) {
  const [links, setLinks] = useState('');
  const [text, setText] = useState('');
  const [label, setLabel] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || saving) return;
    const urls = Array.from(new Set(links.split(/\s+/).filter(Boolean)));
    if (urls.length === 0 && !text.trim()) {
      setProblem('Add at least one link, or paste the text of another article.');
      return;
    }
    if (urls.some((item) => !looksLikeHttpUrl(item))) {
      setProblem('One of those is not a web address. Put one full link on each line.');
      return;
    }
    if (urls.length > MAX_LINKS) {
      setProblem(`Add up to ${MAX_LINKS} links at a time.`);
      return;
    }
    setProblem(null);
    const relatedDocumentIds = known.filter((item) => item !== documentId);
    if (text.trim()) {
      setSaving(true);
      const stored = await storeText({ text, content_kind: 'article_text', source_label: label.trim() || undefined });
      setSaving(false);
      if (!stored.ok) {
        setProblem(stored.error.message);
        return;
      }
      const added = stored.data.document.document_id;
      if (added === documentId) {
        setProblem('That is the same text as this article. Add a different account.');
        return;
      }
      relatedDocumentIds.push(added);
    }
    onAnalyze({ discover: false, relatedUrls: urls, relatedDocumentIds: Array.from(new Set(relatedDocumentIds)) });
  }

  return (
    <details className={styles.textDetails} open={startOpen}>
      <summary className={styles.summaryButton}>Compare with articles you choose</summary>
      <form className={styles.panelBody} onSubmit={(event) => void handleSubmit(event)} noValidate>
        <div className={styles.field}>
          <label htmlFor="compare-links" className={styles.label}>
            Links, one on each line
          </label>
          <textarea
            id="compare-links"
            className={`${styles.input} ${styles.textarea}`}
            rows={3}
            value={links}
            onChange={(event) => setLinks(event.target.value)}
            disabled={busy || saving}
          />
        </div>
        <div className={styles.field}>
          <label htmlFor="compare-text" className={styles.label}>
            Or the text of another article
          </label>
          <textarea
            id="compare-text"
            className={`${styles.input} ${styles.textarea}`}
            rows={4}
            value={text}
            onChange={(event) => setText(event.target.value)}
            disabled={busy || saving}
          />
        </div>
        <div className={styles.field}>
          <label htmlFor="compare-label" className={styles.label}>
            Where that text came from (optional)
          </label>
          <input
            id="compare-label"
            className={styles.input}
            maxLength={200}
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            disabled={busy || saving}
          />
        </div>
        {problem ? (
          <p className={`${styles.inlineProblem} ${styles.toneMiddle}`} role="alert">
            <span className={styles.badgeLabel}>Check this</span> {problem}
          </p>
        ) : null}
        <button type="submit" className={styles.button} disabled={busy || saving}>
          Compare again
        </button>
        <p className={styles.hint}>Articles already compared are kept. No new search is made.</p>
      </form>
    </details>
  );
}

export function SourcesSection({
  briefing,
  coverage,
  related,
  busy,
  discover,
  onAnalyze,
}: {
  briefing: DocumentBriefing;
  coverage: CoverageReport | null;
  related: RelatedDocuments;
  busy: boolean;
  discover: boolean;
  onAnalyze: (options: AnalyzeOptions) => void;
}) {
  const documentId = briefing.document.document_id;
  const summary = briefing.independence_summary;
  const search = coverage?.metadata.discovery ?? null;
  const known = coverage?.analyzed_document_ids ?? [];
  const alone = summary.total_articles === 1;
  const unanswered =
    search !== null && search.services.length > 0 && search.services.every((service) => service.outcome === 'failed');
  const furtherSearches = (search?.services ?? [])
    .map((service) => ({ name: service.name, queries: service.sent_queries.filter((query) => query !== search?.query) }))
    .filter((service) => service.queries.length > 0);

  const askedServices = (search?.services ?? []).filter((service) => service.sent_queries.length > 0);
  const readServices = (search?.services ?? []).filter((service) => service.sent_queries.length === 0);

  function outcomes(services: typeof askedServices): string {
    return services
      .map((service) => `${service.name} (${service.outcome === 'answered' ? 'answered' : 'failed'})`)
      .join(', ');
  }

  function searchLabel(query: string): string {
    const claimId = search?.claim_searches.find((item) => item.query === query)?.claim_id;
    if (claimId === undefined) return query.includes('site:') ? 'Wire services' : 'Headline, with short names spelled out';
    const position = briefing.scored_claims.findIndex((claim) => claim.claim_id === claimId);
    return position < 0 ? 'A claim' : `Claim ${position + 1}`;
  }

  function named(text: string): string {
    return text.replace(/\bdoc-[0-9a-f]{16}\b/g, (id) =>
      id === documentId ? 'this article' : related[id] ? `“${sourceName(related[id], id)}”` : id,
    );
  }

  function originName(cluster: CoverageCluster): string {
    const id = cluster.root_document_id;
    if (cluster.root_origin_label !== id) return cluster.root_origin_label;
    return id === documentId ? 'this article' : sourceName(related[id], id);
  }

  return (
    <section className={styles.section} aria-labelledby="sources-heading">
      <h2 id="sources-heading" className={styles.sectionTitle}>
        How many sources are independent
      </h2>
      <p className={styles.claimsSummary}>
        {summary.independent_evidence_streams === null
          ? `${countOf(summary.total_articles, 'article', 'articles')}. The number of independent sources is not known.`
          : `${countOf(summary.total_articles, 'article', 'articles')}, ${sourceCount(
              summary.independent_evidence_streams,
              summary.streams_may_be_too_high,
            )} ${summary.independent_evidence_streams === 1 ? 'independent source' : 'independent sources'}, counting this one.`}
      </p>
      {alone ? null : (
        <p className={styles.muted}>The count can be too high or too low, because links between outlets are not always visible.</p>
      )}

      {alone ? (
        <p>
          {unanswered
            ? 'No search service answered, so nothing else was compared. Other coverage may exist.'
            : search?.query
              ? 'The search found no other report on this story that could be compared, so there is no evidence for or against these claims yet. Other coverage may exist.'
              : 'Nothing else was compared, so there is no evidence for or against these claims yet.'}{' '}
          You can add other accounts yourself below.
        </p>
      ) : null}

      {coverage && !alone ? (
        <details className={styles.textDetails}>
          <summary className={styles.summaryButton}>See who reported what</summary>
          <div className={styles.panelBody}>
            <ol className={styles.claimList}>
              {coverage.clusters.map((cluster, index) => (
                <li key={cluster.cluster_id} className={styles.claim}>
                  <h3 className={styles.panelTitle}>
                    Source {index + 1}: {originName(cluster)}
                  </h3>
                  <ul className={styles.plainList}>
                    {cluster.member_document_ids.map((id) => (
                      <li key={id}>
                        <SourceLink document={id === documentId ? briefing.document : related[id]} documentId={id} />
                        {id === documentId ? ' (this article)' : ''}
                      </li>
                    ))}
                  </ul>
                  {cluster.wire_services.length > 0 ? (
                    <p className={styles.claimMeta}>Wire services credited: {cluster.wire_services.join(', ')}</p>
                  ) : null}
                  {cluster.dependency_reasons.map((reason) => (
                    <p key={reason} className={styles.claimMeta}>
                      {named(joinReason(reason))}
                    </p>
                  ))}
                </li>
              ))}
            </ol>
          </div>
        </details>
      ) : null}

      {summary.warnings.length > 0 ? (
        <details className={`${styles.textDetails} ${styles.toneMiddle}`} open={summary.warnings.length <= NOTES_LEFT_OPEN}>
          <summary className={styles.summaryButton}>
            {`Gaps: ${countOf(summary.warnings.length, 'note', 'notes')} on the search and this count`}
          </summary>
          <div className={styles.panelBody}>
            <ul className={styles.plainList}>
              {summary.warnings.map((warning) => (
                <li key={warning}>{named(warning)}</li>
              ))}
            </ul>
          </div>
        </details>
      ) : null}

      {search ? (
        <p className={styles.note}>
          {search.query
            ? `Words sent out: “${search.query}”. Sent to ${outcomes(askedServices)}. ${
                readServices.length > 0 ? `Also checked on this machine: ${outcomes(readServices)}. ` : ''
              }${
                unanswered
                  ? 'No search service answered.'
                  : `${countOf(search.selected_urls.length, 'result was', 'results were')} chosen to open.`
              }`
            : 'A search was asked for, but there were no words to search with.'}
        </p>
      ) : (
        <p className={styles.note}>No search words were sent out for this result.</p>
      )}

      {furtherSearches.map((service) => (
        <details key={service.name} className={styles.tech}>
          <summary className={styles.techSummary}>
            {countOf(service.queries.length, 'more search', 'more searches')} sent to {service.name}
          </summary>
          <ul className={styles.plainList}>
            {service.queries.map((query) => (
              <li key={query}>
                {searchLabel(query)}: “{query}”
              </li>
            ))}
          </ul>
        </details>
      ))}

      {coverage ? (
        <details className={styles.tech}>
          <summary className={styles.techSummary}>Limits of this count</summary>
          <ul className={styles.plainList}>
            {coverage.limitations.map((limit) => (
              <li key={limit}>{limit}</li>
            ))}
          </ul>
        </details>
      ) : null}

      <CompareForm documentId={documentId} known={known} busy={busy} startOpen={alone} onAnalyze={onAnalyze} />
      <button
        type="button"
        className={`${styles.button} ${styles.secondaryButton}`}
        disabled={busy}
        onClick={() => onAnalyze({ discover })}
      >
        {discover ? 'Search again and rerun' : 'Rerun without searching'}
      </button>
    </section>
  );
}
