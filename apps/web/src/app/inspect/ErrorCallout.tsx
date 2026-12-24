import type { ReactNode } from 'react';
import type { InspectError } from './types';
import styles from './inspect.module.css';

export function ErrorCallout({ error, label, children }: { error: InspectError; label?: string; children?: ReactNode }) {
  const bad = error.tone === 'bad';
  return (
    <div className={`${styles.callout} ${bad ? styles.toneBad : styles.toneMiddle}`} role={bad ? 'alert' : undefined}>
      <p className={styles.calloutTitle}>
        <span className={styles.badgeLabel}>{bad ? 'Problem' : (label ?? 'Not done')}</span> {error.title}
      </p>
      <p>{error.message}</p>
      {error.nextStep ? <p className={styles.muted}>{error.nextStep}</p> : null}
      {error.command ? <code className={styles.command}>{error.command}</code> : null}
      {children}
    </div>
  );
}
