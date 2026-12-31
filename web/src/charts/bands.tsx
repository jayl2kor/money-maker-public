import styles from "./charts.module.css";
import { parseInstant } from "./time";

export interface BandSegment {
  readonly from: string;
  readonly to: string;
  readonly label: string;

  readonly tone?: "strong" | "held";
  readonly title?: string;
}

export interface Band {
  readonly label: string;
  readonly segments: readonly BandSegment[];
}

export interface TimeSpan {
  readonly from: string;
  readonly to: string;
}

export function spanUntil(span: TimeSpan, last: string | undefined): TimeSpan {
  const at = last === undefined ? null : parseInstant(last);
  const end = parseInstant(span.to);
  return last !== undefined && at !== null && end !== null && at > end
    ? { from: span.from, to: last }
    : span;
}

export function shareOfSpan(t: string, { from, to }: TimeSpan): number | null {
  const at = parseInstant(t);
  const start = parseInstant(from);
  const end = parseInstant(to);
  if (at === null || start === null || end === null || end <= start) return null;
  return Math.min(1, Math.max(0, (at - start) / (end - start)));
}

export function BandRow({ band, span }: { readonly band: Band; readonly span: TimeSpan }) {
  return (
    <>
      <span className={styles.bandName}>{band.label}</span>
      <ul className={styles.bandTrack} aria-label={band.label}>
        {band.segments.map((s) => {
          const left = shareOfSpan(s.from, span) ?? 0;
          const right = shareOfSpan(s.to, span) ?? 0;
          return (
            <li
              key={s.from}
              data-tone={s.tone}
              title={s.title ?? s.label}
              style={{ left: `${left * 100}%`, width: `${Math.max(0, right - left) * 100}%` }}
            >
              {s.label}
            </li>
          );
        })}
      </ul>
    </>
  );
}
