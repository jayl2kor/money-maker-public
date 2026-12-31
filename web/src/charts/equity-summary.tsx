import type Decimal from "decimal.js";
import { etCalendarDate, formatDual, parseDecimal } from "../lib/format";
import styles from "./charts.module.css";
import type { MddSummary } from "./mdd";

interface SeriesPoint {
  t: string;
  equity: string;
  drawdown: string;
}

function extreme(points: readonly SeriesPoint[], sign: 1 | -1): SeriesPoint | null {
  let best: { point: SeriesPoint; value: Decimal } | null = null;
  for (const p of points) {
    const value = parseDecimal(p.equity);
    if (value === null) continue;
    if (best === null || (sign > 0 ? value.gt(best.value) : value.lt(best.value))) {
      best = { point: p, value };
    }
  }
  return best?.point ?? null;
}

export function RangeStats({
  points,
  mdd,
  basisLabel,
  formatValue,
}: {
  points: readonly SeriesPoint[];

  mdd: MddSummary | null | undefined;
  basisLabel?: string | undefined;
  formatValue: (decimal: string) => string;
}) {
  const last = points[points.length - 1];
  if (!last) return null;
  const high = extreme(points, 1);
  const low = extreme(points, -1);
  const items: [string, string][] = [
    ["평가액", formatValue(last.equity)],
    ["구간 최고", high === null ? "—" : formatValue(high.equity)],
    ["구간 최저", low === null ? "—" : formatValue(low.equity)],
  ];
  if (mdd !== undefined) {
    items.push(
      ["현재 낙폭", `${last.drawdown}%`],
      [basisLabel ? `MDD (${basisLabel} 기준)` : "MDD", mdd ? `${mdd.pct}%` : "—"],
    );
  }
  return (
    // biome-ignore lint/a11y/useSemanticElements: a read-only labelled group of values, not a form
    <div className={styles.stats} role="group" aria-label="구간 요약">
      <dl>
        {items.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

interface RangeLineProps {
  readonly points: readonly SeriesPoint[];

  readonly caption: string | null;

  readonly drop: string | null;

  readonly note: string | null;
  readonly formatValue: (decimal: string) => string;

  readonly covered: boolean;
}

export function RangeLine(props: RangeLineProps) {
  const { points, caption, drop, note, formatValue, covered } = props;
  const [high, low] = [extreme(points, 1), extreme(points, -1)];
  return (
    // biome-ignore lint/a11y/useSemanticElements: a read-only labelled group of values, not a form
    <div
      className={styles.rangeLine}
      role="group"
      aria-label="구간 요약"
      data-covered={covered ? "true" : undefined}
    >
      <span title={high ? formatDual(high.t, { date: true }) : undefined}>
        구간 최고 <b>{high ? formatValue(high.equity) : "—"}</b>
      </span>
      <span title={low ? formatDual(low.t, { date: true }) : undefined}>
        구간 최저 <b>{low ? formatValue(low.equity) : "—"}</b>
      </span>
      {drop === null ? null : <span>지금 낙폭 {drop}%</span>}
      {caption ? <span data-testid="mdd-caption">{caption}</span> : null}
      {note ? <small data-testid="thinning-note">{note}</small> : null}
    </div>
  );
}

function daysBetween(from: string, to: string): number {
  const day = (t: string) => Date.parse(`${etCalendarDate(t)}T00:00:00Z`);
  return Math.round((day(to) - day(from)) / 86_400_000);
}

export function mddCaption(
  mdd: MddSummary | null,
  points: readonly { t: string }[],
  formatTime: (t: string) => string,
  basisLabel?: string,
): string | null {
  if (mdd === null) return null;
  const basis = basisLabel ? ` (${basisLabel} 기준)` : "";
  if (mdd.trough === null) return `MDD ${mdd.pct}% · 낙폭 없음${basis}`;
  const at = (i: number | null) => {
    const p = i === null ? undefined : points[i];
    return p ? formatTime(p.t) : "—";
  };
  const [peak, last] = [mdd.peak === null ? undefined : points[mdd.peak], points.at(-1)];
  const since = peak && last ? ` · 고점 후 ${daysBetween(peak.t, last.t)}일` : "";
  const back = mdd.recovery === null ? `미회복${since}` : `회복 ${at(mdd.recovery)}`;
  return `MDD ${mdd.pct}% · 고점 ${at(mdd.peak)} → 저점 ${at(mdd.trough)} · ${back}${basis}`;
}

export function thinningNote(
  pointCount: number | undefined,
  drawn: number,
  thinned: boolean,
): string | null {
  if (pointCount === undefined || pointCount <= drawn) {
    return thinned ? "표시용으로 줄인 자료 · 구간별 최고·최저는 보존" : null;
  }
  return (
    `원본 ${pointCount.toLocaleString("ko-KR")}개 지점 중 ${drawn.toLocaleString("ko-KR")}개 표시 · ` +
    "구간별 최고·최저와 MDD 지점은 보존"
  );
}

export function Tooltip({ x, width, lines }: { x: number; width: number; lines: string[] }) {
  const left = (x / width) * 100;
  return (
    <div
      className={styles.tooltip}
      data-testid="chart-tooltip"
      data-side={left > 60 ? "left" : "right"}
      aria-hidden="true"
      style={{ left: `${left}%` }}
    >
      {lines.map((line) => (
        <div key={line}>{line}</div>
      ))}
    </div>
  );
}
