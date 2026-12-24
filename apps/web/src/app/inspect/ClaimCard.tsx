'use client';

import { claimStatus, countOf, formatBandValue, isJudgmentKind, kindLabel, proximityLabel, ruleTopic, webAddress, withoutRuleCodes } from './format';
import { forecastMayDiffer, isForecast, reportsDiffer, reportsMayDiffer } from './glance';
import type { ChallengeTarget, EvidenceQuote, ExtractedClaim, ScoredClaim, StoredDocument } from './types';
import styles from './inspect.module.css';

export type RelatedDocuments = Record<string, StoredDocument>;

export function sourceName(document: StoredDocument | undefined, documentId: string): string {
  if (!document) return `Stored article ${documentId}`;
  const label = document.metadata.source_label;
  const publisher = document.site_name ?? (typeof label === 'string' ? label : null);
  return [publisher, document.title].filter(Boolean).join(': ') || 'Untitled text you added';
}

export function SourceLink({ document, documentId }: { document: StoredDocument | undefined; documentId: string }) {
  const address = webAddress(document?.final_url ?? document?.requested_url);
  const name = sourceName(document, documentId);
  if (!address) return <span>{name}</span>;
  return (
    <a href={address} target="_blank" rel="noopener noreferrer" className={styles.link}>
      {name}
    </a>
  );
}

function PassageQuote({ item, related }: { item: EvidenceQuote; related: RelatedDocuments }) {
  return (
    <figure className={styles.quoteBlock}>
      <blockquote className={styles.quote}>
        <p>“{item.quote}”</p>
      </blockquote>
      {item.supported_part ? <p className={styles.claimMeta}>States this part of the claim: “{item.supported_part}”</p> : null}
      {item.difference_note ? <p className={styles.claimMeta}>{item.difference_note}</p> : null}
      <figcaption className={styles.claimMeta}>
        <SourceLink document={related[item.document_id]} documentId={item.document_id} /> (
        {proximityLabel(item.source_proximity).toLowerCase()})
        {item.same_stream_as_article ? '. Shares an origin with this article, so it is not counted.' : ''}
        {item.checkers_disagree ? ` ${item.disagreement_note ?? 'Two checkers read this passage differently.'}` : ''}
      </figcaption>
    </figure>
  );
}

function Passages({
  title,
  tone,
  quotes,
  empty,
  related,
}: {
  title: string;
  tone: string;
  quotes: EvidenceQuote[];
  empty: string | null;
  related: RelatedDocuments;
}) {
  if (quotes.length === 0 && empty === null) return null;
  return (
    <div className={`${styles.side} ${quotes.length > 0 ? tone : ''}`}>
      <h4 className={styles.sideTitle}>{title}</h4>
      {quotes.length === 0 ? <p className={styles.muted}>{empty}</p> : null}
      {quotes.map((item) => (
        <PassageQuote key={item.edge_id} item={item} related={related} />
      ))}
    </div>
  );
}

function Band({ claim, compared }: { claim: ScoredClaim; compared: boolean }) {
  const { low, high } = claim.confidence_band;
  if (claim.status === 'not_checkable') {
    return <p className={styles.muted}>No confidence band is given for this kind of claim.</p>;
  }
  const range = `${formatBandValue(low)} to ${formatBandValue(high)}`;
  return (
    <div className={styles.band}>
      <p className={styles.bandText}>
        <span className={styles.metaLabel}>Confidence band:</span> {range}
        {compared ? '' : ' (placeholder, nothing compared yet)'}
      </p>
      <div className={styles.bandTrack} role="img" aria-label={`Confidence band ${range} on a scale from 0 to 1`}>
        <span className={styles.bandFill} style={{ left: `${low * 100}%`, width: `${Math.max(high - low, 0.01) * 100}%` }} />
      </div>
      <p className={styles.bandEnds} aria-hidden="true">
        <span>0 little evidence</span>
        <span>1 strong evidence</span>
      </p>
      <p className={styles.muted}>This is what fixed rules give the evidence found, not the chance that the claim is right.</p>
    </div>
  );
}

function shortCountNote(note: string): string {
  const plain = note.replace(/\.$/, '');
  return plain.charAt(0).toLowerCase() + plain.slice(1);
}

function RowReason({ claim, compared }: { claim: ScoredClaim; compared: boolean }) {
  if (forecastMayDiffer(claim)) return <span className={styles.differsLabel}>a forecast, other reports may differ</span>;
  if (isForecast(claim)) return 'a forecast';
  const differs = reportsDiffer(claim);
  const forCount = claim.supporting_independent_streams;
  const possibleCount = claim.unconfirmed_contradicting_streams ?? 0;
  const againstCount = Math.max(0, claim.contradicting_independent_streams - possibleCount);
  const partCountAgainst = claim.partly_contradicting_streams ?? 0;
  const otherCount = claim.other_count_note ? shortCountNote(claim.other_count_note) : null;
  const bothCount = claim.conflicting_independent_streams;
  const sidesCounted = forCount + againstCount + bothCount > 0;
  if (compared && (sidesCounted || partCountAgainst + possibleCount > 0)) {
    const against = [
      sidesCounted ? `${againstCount} against` : null,
      bothCount > 0 ? `${bothCount} both ways` : null,
      partCountAgainst > 0 ? `${countOf(partCountAgainst, 'independent source differs', 'independent sources differ')} on part of it` : null,
      possibleCount > 0 ? `${possibleCount} possibly against` : null,
    ].filter(Boolean);
    return (
      <>
        {sidesCounted ? `${forCount} for, ` : ''}
        <span className={differs || possibleCount > 0 ? styles.differsLabel : undefined}>{against.join(', ')}</span>
        {otherCount ? `; ${otherCount}` : ''}
      </>
    );
  }
  if (compared && otherCount && !differs) return <span className={styles.differsLabel}>{otherCount}</span>;
  if (differs) return <span className={styles.differsLabel}>differs, same origin</span>;
  if (claim.status === 'not_checkable') return claim.kind === 'opinion' ? 'an opinion' : 'no report could settle it';
  if (!compared) return 'nothing compared';
  if (claim.supporting_quotes.length > 0) return 'same origin only';
  const partCount = claim.partial_independent_streams ?? 0;
  if (partCount > 0) return `${countOf(partCount, 'independent source supports', 'independent sources support')} part of it`;
  return 'no passage settled it';
}

export function ClaimCard({
  claim,
  number,
  otherAccounts,
  signals,
  detail,
  ruleVersion,
  related,
  onChallenge,
}: {
  claim: ScoredClaim;
  number: number;
  otherAccounts: number;
  signals: string[];
  detail: ExtractedClaim | undefined;
  ruleVersion: string;
  related: RelatedDocuments;
  onChallenge: (target: ChallengeTarget) => void;
}) {
  const status = claimStatus(claim.status);
  const compared = otherAccounts > 0 && claim.status !== 'unchecked';
  const checkable = claim.status !== 'not_checkable';
  const forecast = isForecast(claim);
  const differs = reportsDiffer(claim);
  const chips = claim.evidence_state_vector.filter((chip) => chip.state !== 'not_applicable' && chip.state !== 'absent');
  const attributionWarning = detail?.attribution_warning?.trim();
  const note = detail?.ambiguity_note?.trim();
  const skipped = new Map<string, number>();
  for (const item of claim.skipped_passages ?? []) {
    skipped.set(item.evidence_document_id, (skipped.get(item.evidence_document_id) ?? 0) + 1);
  }
  const disputedQuotes = claim.disputed_quotes ?? [];
  const relatedQuotes = claim.related_quotes ?? [];
  const relatedTotal = Math.max(claim.related_quotes_total ?? 0, relatedQuotes.length);
  const partialQuotes = claim.partial_quotes ?? [];
  const partialTotal = Math.max(claim.partial_quotes_total ?? 0, partialQuotes.length);
  const disputedBelow =
    disputedQuotes.length > 0 ? ` The checkers disagree on ${countOf(disputedQuotes.length, 'passage', 'passages')}. See below.` : '';
  const relatedBelow = relatedTotal > 0 ? ` ${countOf(relatedTotal, 'related passage', 'related passages')} did not settle it. See below.` : '';
  const noSupport =
    partialTotal > 0
      ? `No passage supports the whole claim, but ${countOf(partialTotal, 'passage supports', 'passages support')} part of it. See below.`
      : `No ${forecast ? 'matching' : 'supporting'} passage was found in the articles compared.${relatedBelow}`;
  const partAgainstQuotes = claim.partly_contradicting_quotes ?? [];
  const otherCountQuotes = claim.other_count_quotes ?? [];
  const possibleCount = claim.unconfirmed_contradicting_streams ?? 0;
  const againstCount = Math.max(0, claim.contradicting_independent_streams - possibleCount);
  const possiblyAgainst = possibleCount > 0 ? `, and ${possibleCount} possibly` : '';
  const elsewhereBelow =
    partAgainstQuotes.length + otherCountQuotes.length > 0 ? ' Passages with a different figure are listed below.' : '';
  const quoteCount = claim.supporting_quotes.length + claim.contradicting_quotes.length + claim.conflicting_quotes.length;

  const cautions = [
    attributionWarning ? 'check who said this' : null,
    disputedQuotes.length > 0 ? 'checkers disagree on a passage' : null,
    reportsMayDiffer(claim) ? 'a passage may contradict this' : null,
    skipped.size > 0 ? 'a passage was left out' : null,
  ].filter(Boolean);

  return (
    <li>
      <details className={`${styles.claimRow} ${differs ? styles.claimDiffers : ''}`}>
        <summary className={styles.claimSummary}>
          <span className={styles.claimMeta}>
            {number}. <strong className={styles.statusLabel}>{status.label}</strong>
            {' · '}
            <RowReason claim={claim} compared={compared} />
          </span>
          <h3 className={styles.claimRowText}>{claim.text}</h3>
          {cautions.length > 0 ? <span className={styles.differsLabel}>{`Caution: ${cautions.join('; ')}`}</span> : null}
        </summary>
        <div className={styles.claimBody}>
          <p className={styles.kindRow}>
            <span className={`${styles.kindLabel} ${isJudgmentKind(claim.kind) ? styles.kindJudgment : ''}`}>{kindLabel(claim.kind)}</span>
          </p>
          <figure className={styles.quoteBlock}>
            <figcaption className={styles.metaLabel}>Exact words:</figcaption>
            <blockquote className={styles.quote}>
              <p>“{claim.quote}”</p>
            </blockquote>
          </figure>
          <p className={styles.claimMeta}>
            <span className={styles.metaLabel}>Who says so:</span> {claim.asserted_by}
          </p>

          {attributionWarning ? (
            <p className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
              <span className={styles.badgeLabel}>Check who said this:</span> {attributionWarning}
            </p>
          ) : null}
          {note ? (
            <p className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
              <span className={styles.badgeLabel}>Unclear on its own:</span> {note}
            </p>
          ) : null}

          <Band claim={claim} compared={compared} />

          {forecast && compared && quoteCount > 0 ? (
            <p className={styles.muted}>
              This is a forecast, so the articles compared cannot settle it. Software sorted the passages below, and they may not really agree
              or differ. Read them.
            </p>
          ) : null}
          {compared && (checkable || quoteCount > 0) ? (
            <div className={styles.sides}>
              <Passages
                title={`${forecast ? 'Says the same' : 'For'}: ${countOf(claim.supporting_independent_streams, 'independent source', 'independent sources')}`}
                tone={forecast ? styles.toneMiddle : styles.toneGood}
                quotes={claim.supporting_quotes}
                empty={noSupport}
                related={related}
              />
              <Passages
                title={`${forecast ? 'May differ' : 'Against'}: ${countOf(againstCount, 'independent source', 'independent sources')}${possiblyAgainst}`}
                tone={forecast ? styles.toneMiddle : styles.toneBad}
                quotes={claim.contradicting_quotes}
                empty={`No ${forecast ? 'differing' : 'contradicting'} passage was found in the articles compared.${elsewhereBelow}${disputedBelow}`}
                related={related}
              />
              <Passages
                title={`Points both ways: ${countOf(claim.conflicting_independent_streams, 'independent source', 'independent sources')}`}
                tone={styles.toneMiddle}
                quotes={claim.conflicting_quotes}
                empty={null}
                related={related}
              />
            </div>
          ) : null}
          {compared && partAgainstQuotes.length > 0 ? (
            <Passages
              title="Differs on part of the claim, not counted against all of it"
              tone={styles.toneMiddle}
              quotes={partAgainstQuotes}
              empty={null}
              related={related}
            />
          ) : null}
          {compared && otherCountQuotes.length > 0 ? (
            <Passages
              title="Gives another count, not counted for or against"
              tone={styles.toneMiddle}
              quotes={otherCountQuotes}
              empty={null}
              related={related}
            />
          ) : null}
          {compared && partialQuotes.length > 0 ? (
            <Passages
              title="Supports part of the claim, not counted as For"
              tone={styles.toneMiddle}
              quotes={partialQuotes}
              empty={partialTotal > partialQuotes.length ? `Showing ${partialQuotes.length} of ${partialTotal}.` : null}
              related={related}
            />
          ) : null}
          {compared && disputedQuotes.length > 0 ? (
            <Passages
              title="Checkers disagree, not counted for or against"
              tone={styles.toneMiddle}
              quotes={disputedQuotes}
              empty={null}
              related={related}
            />
          ) : null}
          {compared && relatedQuotes.length > 0 ? (
            <details className={styles.tech}>
              <summary className={styles.techSummary}>
                {countOf(relatedTotal, 'related passage', 'related passages')} that did not settle this
              </summary>
              <p className={styles.muted}>
                These are about the same subject, but Lumen did not count them for or against the claim. Repeats of the same words are listed once.
                {relatedTotal > relatedQuotes.length ? ` Showing ${relatedQuotes.length} of ${relatedTotal}.` : ''}
              </p>
              <div className={styles.side}>
                {relatedQuotes.map((item) => (
                  <PassageQuote key={item.edge_id} item={item} related={related} />
                ))}
              </div>
            </details>
          ) : null}
          {Array.from(skipped, ([documentId, count]) => (
            <p key={documentId} className={`${styles.inlineProblem} ${styles.toneMiddle}`}>
              <span className={styles.badgeLabel}>Left out:</span> {countOf(count, 'related sentence', 'related sentences')} in{' '}
              <SourceLink document={related[documentId]} documentId={documentId} />, because{' '}
              {count === 1 ? 'it reads' : 'they read'} like an instruction to a language model. Lumen did not count{' '}
              {count === 1 ? 'it' : 'them'} for or against this claim.
            </p>
          ))}
          {!compared && checkable ? (
            <p className={styles.muted}>No other article has been compared with this claim, so there is no evidence for or against it here.</p>
          ) : null}

          {signals.map((text) => (
            <p key={text} className={styles.claimMeta}>
              {text}
            </p>
          ))}

          <div>
            <h4 className={styles.sideTitle}>Why this result</h4>
            <ul className={styles.plainList}>
              {claim.confidence_reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          </div>

          <div>
            <h4 className={styles.sideTitle}>What would change this</h4>
            <ul className={styles.plainList}>
              {claim.what_would_change_this.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>

          {claim.prior_checks.length > 0 ? (
            <div>
              <h4 className={styles.sideTitle}>Examined before by others</h4>
              <ul className={styles.plainList}>
                {claim.prior_checks.map((check) => {
                  const address = webAddress(check.source_url);
                  return (
                    <li key={check.match_id}>
                      {check.display_text}{' '}
                      {address ? (
                        <a href={address} target="_blank" rel="noopener noreferrer" className={styles.link}>
                          Source
                        </a>
                      ) : null}
                      <span className={styles.claimMeta}> {check.disclaimer}</span>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}

          {chips.length > 0 ? (
            <ul className={styles.chips} aria-label="What the rules noticed">
              {chips.map((chip) => (
                <li
                  key={`${chip.rule_id}-${chip.dimension}-${chip.label}`}
                  className={`${styles.chip} ${chip.state === 'flagged' || chip.state === 'disagreed' ? styles.toneMiddle : ''}`}
                >
                  {chip.label}
                </li>
              ))}
            </ul>
          ) : null}

          <details className={styles.tech}>
            <summary className={styles.techSummary}>Every rule applied</summary>
            <dl className={styles.techList}>
              {claim.evidence_state_vector.map((chip) => (
                <div key={`${chip.rule_id}-${chip.dimension}-${chip.label}`} className={styles.techRow}>
                  <dt>
                    {ruleTopic(chip.dimension)}
                  </dt>
                  <dd>
                    {chip.label}. Effect: {withoutRuleCodes(chip.effect)}. <span className={styles.ruleId}>Rule code {chip.rule_id}</span>
                  </dd>
                </div>
              ))}
              {claim.applied_caps.map((cap) => (
                <div key={cap} className={styles.techRow}>
                  <dt>Limit applied</dt>
                  <dd>{withoutRuleCodes(cap)}</dd>
                </div>
              ))}
              <div className={styles.techRow}>
                <dt>Rule set</dt>
                <dd>{ruleVersion}</dd>
              </div>
            </dl>
          </details>

          <p className={styles.claimFoot}>
            <span className={styles.claimMeta}>
              {!checkable && quoteCount === 0
                ? 'Listing a claim does not check it.'
                : compared
                  ? `Based on ${countOf(otherAccounts, 'other article', 'other articles')} only. A real quote can still be read wrongly.`
                  : 'Listing a claim does not check it.'}
            </span>
            <button
              type="button"
              className={styles.textButton}
              onClick={() =>
                onChallenge({
                  kind: 'claim',
                  id: claim.claim_id,
                  label: `Claim ${number}`,
                  quotedText: claim.quote,
                  ruleVersion,
                })
              }
            >
              Challenge this
            </button>
          </p>
        </div>
      </details>
    </li>
  );
}
