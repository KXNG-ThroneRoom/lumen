'use client';

import { useEffect, useState } from 'react';
import { getProvenance } from './api';
import { ErrorCallout } from './ErrorCallout';
import { formatBytes, formatTime, humanize, metaText } from './format';
import type { InspectError, ProvenanceLookup, StoredDocument, TextReading } from './types';
import styles from './inspect.module.css';

const ABSENCE_NOTE = 'Absence of Content Credentials is not evidence of manipulation.';

function wordsFrom(reading: TextReading): string {
  if (reading.source === 'machine_read') {
    return `Read from the image by ${humanize(reading.engine ?? 'a text reader')} ${reading.engine_version ?? ''}`.trim();
  }
  if (reading.source === 'supplied_text') return 'Typed or pasted with the image';
  if (reading.source === 'vision_model') return 'Supplied from a vision model';
  return 'No words';
}

export function ProvenancePanel({ document, isImage }: { document: StoredDocument; isImage: boolean }) {
  const [lookup, setLookup] = useState<ProvenanceLookup | null>(null);
  const [error, setError] = useState<InspectError | null>(null);

  useEffect(() => {
    if (!isImage) return;
    const abort = new AbortController();
    void getProvenance(document.document_id, abort.signal).then((result) => {
      if (abort.signal.aborted) return;
      if (result.ok) setLookup(result.data);
      else setError(result.error);
    });
    return () => abort.abort();
  }, [document.document_id, isImage]);

  const report = lookup?.latest ?? null;
  const post = report?.extracted_post ?? null;
  const reading = report?.text_reading ?? null;
  const link = metaText(document.metadata.unverified_user_supplied_url);
  const arrived =
    document.input_method === 'url' ? 'Fetched from its web address' : isImage ? 'Image you attached' : 'Text you pasted';
  const rows: Array<[string, string]> = [
    ['How it arrived', arrived],
    ['Saved', formatTime(document.fetched_at)],
  ];
  if (document.input_method === 'url' && document.final_url) rows.push(['Address read', document.final_url]);
  if (link) rows.push(['Link you gave (not opened)', link]);
  if (report) {
    rows.push(
      ['File type', report.container_format.toUpperCase() + (report.mime_mismatch ? ', which differs from the type the browser gave' : '')],
      ['Size', formatBytes(report.byte_size)],
      ['Dimensions', report.width && report.height ? `${report.width} × ${report.height} pixels` : 'Not readable'],
      ['Matches a common screen size', report.screen_geometry_match ? 'Yes' : 'No'],
      ['Camera or app details (EXIF)', report.has_exif ? (report.exif_software ?? 'Present') : 'None in the file'],
      ['Content Credentials (C2PA)', report.c2pa_present ? 'A marker was found. It was not checked.' : 'None in the file'],
      ['Looks like', humanize(report.provenance_class)],
    );
    if (report.missing_context.length > 0) {
      rows.push(['Context that is missing', report.missing_context.map((item) => humanize(item).toLowerCase()).join(', ')]);
    }
    if (reading) rows.push(['Where the words came from', wordsFrom(reading)]);
    if (reading?.outlet_shown) rows.push(['Outlet named in the image', `${reading.outlet_shown} (unverified)`]);
    if (post?.platform_guess) rows.push(['Platform (a guess)', post.platform_guess]);
    if (post?.handle_disclosure) rows.push(['Account name', post.handle_disclosure]);
    if (post?.timestamp_text) rows.push(['Date shown in the image', `${post.timestamp_text} (unverified)`]);
  }
  rows.push(['Fingerprint of the original', document.raw_sha256]);
  if (document.text_sha256) rows.push(['Fingerprint of the text', document.text_sha256]);

  return (
    <details className={styles.textDetails} open={isImage}>
      <summary className={styles.summaryButton}>{isImage ? 'About this image' : 'Where this came from'}</summary>
      <div className={styles.panelBody}>
        {error ? <ErrorCallout error={error} /> : null}
        {isImage ? (
          <p className={`${styles.badge} ${styles.toneMiddle}`}>
            <span className={styles.badgeLabel}>Keep in mind</span> {ABSENCE_NOTE} A name or handle in a picture does not show
            who posted it.
          </p>
        ) : null}
        <dl className={styles.techList}>
          {rows.map(([label, value]) => (
            <div key={label} className={styles.techRow}>
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        {report && report.signals.length > 0 ? (
          <details className={styles.tech}>
            <summary className={styles.techSummary}>Signals read from the file and the words</summary>
            <ul className={styles.plainList}>
              {report.signals.map((signal) => (
                <li key={`${signal.signal_id}-${signal.value}`}>
                  {signal.explanation} <span className={styles.claimMeta}>{signal.limitation}</span>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        {isImage && lookup ? (
          <ul className={styles.limits} aria-label="Limits of the image details">
            {lookup.limitations.map((limit) => (
              <li key={limit}>{limit}</li>
            ))}
          </ul>
        ) : null}
      </div>
    </details>
  );
}
