import { type KeyboardEvent, type PointerEvent, useId, useMemo, useState } from "react";
import type { Direction } from "../components/direction";
import { formatDual } from "../lib/format";
import { type Band, BandRow, shareOfSpan, spanUntil, type TimeSpan } from "./bands";
import styles from "./charts.module.css";
import { buildModel, DD, EQ, H, W } from "./equity-model";
import { mddCaption, RangeLine, RangeStats, Tooltip, thinningNote } from "./equity-summary";
import { type Fill, placeFills } from "./fills";
import { areaPath, linePath, nearestIndex, toNumber, trianglePath } from "./geometry";
import { type MaxDrawdownInput, summarizeMdd } from "./mdd";
import { MddLayers } from "./mdd-layers";
import { TimeAxis, ValueAxis } from "./plot-axes";
import { tickText, timeTicks } from "./ticks";
import { DEFAULT_RANGES, formatEt, parseInstant, type RangeOption } from "./time";

export interface EquityPoint {
  t: string;

  equity: string;

  drawdown: string;
}

export interface EquityDrawdownChartProps {
  points: readonly EquityPoint[];
  fills?: readonly Fill[];
  ranges?: readonly RangeOption[];
  defaultRange?: string;

  formatValue?: (decimal: string) => string;

  formatAxisValue?: (decimal: string) => string;

  formatTime?: (t: string) => string;
  title?: string;

  maxDrawdown?: MaxDrawdownInput | null | undefined;

  withoutDrawdown?: string | undefined;

  compact?: boolean | undefined;

  basisLabel?: string | undefined;

  pointCount?: number | undefined;

  fillLimit?: number | undefined;

  thinned?: boolean | undefined;

  span?: TimeSpan | undefined;

  bands?: readonly Band[] | undefined;

  xTicks?: readonly { t: string; label: string }[] | undefined;

  xLabel?: string | undefined;

  direction?: Direction | undefined;

  reference?: string | undefined;
  referenceLabel?: string | undefined;
}

const DAY_MS = 86_400_000;
const X_TICKS = 6;
const SIDE_LABEL = { buy: "매수 체결", sell: "매도 체결" } as const;

export function validSeries(points: readonly { t: string }[]): boolean {
  let prev = Number.NEGATIVE_INFINITY;
  for (const p of points) {
    const ms = parseInstant(p.t);
    if (ms === null || ms <= prev) return false;
    prev = ms;
  }
  return true;
}

function visiblePoints(points: readonly EquityPoint[], range: RangeOption | undefined) {
  if (range?.filter) return points.filter(range.filter);
  const last = points[points.length - 1];
  const end = last ? parseInstant(last.t) : null;
  const days = range?.days;
  if (days == null || end === null) return [...points];
  return points.filter((p) => (parseInstant(p.t) ?? 0) >= end - days * DAY_MS);
}

function fillText(sides: readonly ("buy" | "sell")[]): string {
  const buys = sides.filter((s) => s === "buy").length;
  const sells = sides.length - buys;
  const parts = [buys > 0 ? `매수 ${buys}` : "", sells > 0 ? `매도 ${sells}` : ""];
  return sides.length === 0 ? "" : `체결 ${parts.filter(Boolean).join(" · ")}`;
}

export function EquityDrawdownChart({
  points,
  fills = [],
  ranges = DEFAULT_RANGES,
  defaultRange = "all",
  formatValue = (s) => s,
  formatAxisValue = formatValue,
  formatTime = formatEt,
  title = "평가액 · 낙폭",
  maxDrawdown,
  withoutDrawdown,
  compact = false,
  basisLabel,
  pointCount,
  fillLimit,
  thinned = false,
  span,
  bands = [],
  xTicks,
  xLabel,
  direction = "up",
  reference,
  referenceLabel = "기준",
}: EquityDrawdownChartProps) {
  const detailTime =
    formatTime === formatEt
      ? (t: string) => formatDual(t, { date: true, seconds: true })
      : formatTime;
  const readoutId = useId();
  const [rangeKey, setRangeKey] = useState(defaultRange);
  const [cursorT, setCursorT] = useState<string | null>(null);
  const [announce, setAnnounce] = useState("");
  const ok = useMemo(() => validSeries(points), [points]);
  const range = ranges.find((r) => r.key === rangeKey) ?? ranges[ranges.length - 1];
  const shown = useMemo(() => (ok ? visiblePoints(points, range) : []), [ok, points, range]);
  const whole = shown.length === points.length;
  const measured = withoutDrawdown === undefined;
  const mdd = useMemo(
    () => (measured ? summarizeMdd(shown, whole ? maxDrawdown : null) : null),
    [shown, whole, maxDrawdown, measured],
  );
  const mddLevel = mdd?.trough != null ? mdd.pct : null;
  const axis = span && spanUntil(span, shown.at(-1)?.t);
  const from = axis?.from;
  const to = axis?.to;
  const model = useMemo(() => {
    const day = from !== undefined && to !== undefined ? { from, to } : null;
    const xs = day ? shown.map((p) => (shareOfSpan(p.t, day) ?? 0) * W) : undefined;
    return buildModel(shown, mddLevel, { xs, reference, drawdown: measured });
  }, [shown, mddLevel, from, to, reference, measured]);
  const placement = useMemo(() => placeFills(shown, fills), [shown, fills]);

  if (!ok) {
    return (
      <div className={styles.empty} role="alert">
        평가액 데이터 형식이 올바르지 않습니다
      </div>
    );
  }
  if (shown.length === 0) {
    return <div className={styles.empty}>표시할 평가액 데이터가 없습니다</div>;
  }

  const last = shown.length - 1;
  const found = shown.findIndex((p) => p.t === cursorT);
  const idx = found < 0 ? last : found;
  const at = (i: number) => shown[i] as EquityPoint;
  const { drawn, outside, unparseable } = placement;
  const sidesAt = (i: number) => drawn.filter((f) => f.index === i).map((f) => f.side);
  const describe = (i: number) => {
    const p = at(i);
    const fillsHere = fillText(sidesAt(i));
    const drop = measured ? ` · 낙폭 ${p.drawdown}%` : "";
    const base = `${detailTime(p.t)} · 평가액 ${formatValue(p.equity)}${drop}`;
    return fillsHere ? `${base} · ${fillsHere}` : base;
  };
  const summary =
    `${title}: ${formatTime(at(0).t)}부터 ${formatTime(at(last).t)}까지 ${shown.length}개 지점, ` +
    `체결 ${drawn.length}건${outside > 0 ? `, 구간 밖 ${outside}건` : ""}`;

  const moveTo = (i: number, speak: boolean) => {
    const next = Math.max(0, Math.min(last, i));
    setCursorT(at(next).t);
    if (speak) setAnnounce(describe(next));
  };
  const onKeyDown = (e: KeyboardEvent<SVGSVGElement>) => {
    const keys: Record<string, number> = { ArrowLeft: idx - 1, ArrowRight: idx + 1, Home: 0 };
    const target = e.key === "End" ? last : keys[e.key];
    if (target === undefined) return;
    e.preventDefault();
    moveTo(target, true);
  };
  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    if (box.width === 0) return;
    const i = nearestIndex(model.xs, ((e.clientX - box.left) / box.width) * W);
    if (i >= 0) moveTo(i, false);
  };

  const resting = compact && cursorT === null;
  const cx = model.xs[idx] ?? 0;
  const cy = model.eqPts[idx]?.y;
  const { eqTicks, ddTicks } = model;
  const eqLabels = eqTicks.values.map((v) => ({
    at: model.yEq(v),
    text: formatAxisValue(tickText(v, eqTicks.step)),
  }));
  const ddLabels = ddTicks.values.map((v) => ({
    at: model.yDd(v),
    text: `${tickText(v, ddTicks.step)}%`,
  }));
  const grid = [...eqLabels, ...ddLabels].map((l) => `M0 ${l.at}H${W}`).join("");
  const xLabels =
    axis && xTicks
      ? xTicks.map((tick) => ({ at: (shareOfSpan(tick.t, axis) ?? 0) * W, text: tick.label }))
      : timeTicks(
          shown.map((p) => p.t),
          X_TICKS,
        ).map((tk) => ({ at: model.xs[tk.index] ?? 0, text: tk.label }));
  const referenceValue = reference === undefined ? null : toNumber(reference);
  const caption = mddCaption(mdd, shown, formatTime, basisLabel);
  const note = thinningNote(pointCount, points.length, thinned);
  const markText = {
    peak:
      mdd?.peak != null
        ? `MDD 고점 ${formatTime(at(mdd.peak).t)} · 평가액 ${formatValue(at(mdd.peak).equity)}`
        : "",
    trough:
      mdd?.trough != null
        ? `MDD 저점 ${formatTime(at(mdd.trough).t)} · 낙폭 ${at(mdd.trough).drawdown}%`
        : "",
  };
  const tipLines = [
    detailTime(at(idx).t),
    `평가액 ${formatValue(at(idx).equity)}`,
    measured ? `낙폭 ${at(idx).drawdown}%` : "",
    fillText(sidesAt(idx)),
  ].filter(Boolean);
  return (
    <figure className={styles.figure} data-direction={direction}>
      <div className={styles.toolbar} data-quiet={ranges.length === 0 ? "true" : undefined}>
        <figcaption>{title}</figcaption>
        <fieldset className={styles.range}>
          <legend className={styles.srOnly}>기간</legend>
          {ranges.map((r) => (
            <button
              key={r.key}
              type="button"
              aria-pressed={r.key === range?.key}
              onClick={() => {
                setRangeKey(r.key);
                setCursorT(null);
                setAnnounce("");
              }}
            >
              {r.label}
            </button>
          ))}
        </fieldset>
      </div>
      <div className={styles.frame}>
        <div className={styles.axisColumn}>
          <ValueAxis labels={eqLabels} height={H} testId="y-axis-equity" />
          <ValueAxis labels={ddLabels} height={H} testId="y-axis-drawdown" />
        </div>
        <div className={styles.plotWrap}>
          <svg
            className={styles.plot}
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            role="img"
            aria-label={summary}
            aria-describedby={readoutId}
            // biome-ignore lint/a11y/noNoninteractiveTabindex: the plot is a keyboard-operable crosshair
            tabIndex={0}
            onKeyDown={onKeyDown}
            onPointerMove={onPointerMove}
            onPointerLeave={() => setCursorT(null)}
            onBlur={compact ? () => setCursorT(null) : undefined}
            data-testid="equity-plot"
          >
            <path className={styles.grid} d={grid} />
            {referenceValue !== null && (
              <path
                className={styles.reference}
                data-testid="reference-line"
                d={`M0 ${model.yEq(referenceValue)}H${W}`}
              />
            )}
            <MddLayers
              mdd={mdd}
              text={markText}
              geo={{ ...model, top: EQ[0], bottom: DD[1], width: W }}
            />
            <path className={styles.equityArea} d={areaPath(model.eqPts, EQ[1])} />
            <path className={styles.equityLine} d={linePath(model.eqPts)} />
            {measured && (
              <>
                <path className={styles.baseline} d={`M0 ${model.yDd(0)}H${W}`} />
                <path className={styles.ddArea} d={areaPath(model.ddPts, model.yDd(0))} />
                <path className={styles.ddLine} d={linePath(model.ddPts)} />
              </>
            )}
            {drawn.map((f, n) => {
              const y = model.eqPts[f.index]?.y;
              if (y === undefined) return null;
              const buy = f.side === "buy";
              const both = new Set(sidesAt(f.index)).size > 1;
              const x = (model.xs[f.index] as number) + (both ? (buy ? -5 : 5) : 0);
              return (
                <path
                  // biome-ignore lint/suspicious/noArrayIndexKey: several fills can share time and side
                  key={`${f.at}-${f.side}-${n}`}
                  className={buy ? styles.buy : styles.sell}
                  d={trianglePath(x, buy ? y + 12 : y - 12, 10, buy ? "up" : "down")}
                >
                  <title>{`${SIDE_LABEL[f.side]} ${detailTime(f.at)}`}</title>
                </path>
              );
            })}
            {resting ? null : (
              <>
                <line className={styles.crosshair} x1={cx} x2={cx} y1={EQ[0]} y2={DD[1]} />
                {cy !== undefined && <circle className={styles.crossDot} cx={cx} cy={cy} r={4} />}
              </>
            )}
          </svg>
          {model.levelY !== null && mdd && (
            <span
              className={styles.mddLabel}
              data-testid="mdd-line-label"
              aria-hidden="true"
              style={{ top: `${(model.levelY / H) * 100}%` }}
            >
              {`MDD ${mdd.pct}%`}
            </span>
          )}
          {cursorT !== null && <Tooltip x={cx} width={W} lines={tipLines} />}
        </div>
        {axis && xLabel ? <span className={styles.axisName}>{xLabel}</span> : null}
        <TimeAxis labels={xLabels} width={W} />
        {axis ? bands.map((band) => <BandRow key={band.label} band={band} span={axis} />) : null}
      </div>
      <div className={compact ? styles.oneLine : undefined}>
        <div
          id={readoutId}
          className={resting ? styles.srOnly : styles.readout}
          data-testid="readout"
        >
          {describe(idx)}
        </div>
        {compact ? (
          <RangeLine
            points={shown}
            caption={caption}
            drop={measured ? at(last).drawdown : null}
            note={note}
            formatValue={formatValue}
            covered={!resting}
          />
        ) : (
          <RangeStats
            points={shown}
            mdd={measured ? mdd : undefined}
            basisLabel={basisLabel}
            formatValue={formatValue}
          />
        )}
      </div>
      {withoutDrawdown === undefined ? null : (
        <p role="note" className={styles.caption}>
          {withoutDrawdown}
        </p>
      )}
      <div className={styles.srOnly} role="status" aria-label="커서 안내">
        {announce}
      </div>
      {caption && !compact && (
        <p className={styles.caption} data-testid="mdd-caption">
          {caption}
        </p>
      )}
      <div className={styles.legend}>
        <span>
          <span className={styles.buy}>▲</span> 매수 체결
        </span>
        <span>
          <span className={styles.sell}>▼</span> 매도 체결
        </span>
        {fillLimit === undefined ? null : <span>{`체결 표시는 최근 ${fillLimit}건까지`}</span>}
        {reference !== undefined && referenceValue !== null && (
          <span>{`점선: ${referenceLabel} ${formatValue(reference)}`}</span>
        )}
        {measured && <span>아래 영역: 고점 대비 낙폭</span>}
        {mdd?.trough != null && <span>음영: MDD 구간 (고점→회복) · ○ 고점·저점</span>}
      </div>
      {note && !compact && (
        <p className={styles.caption} data-testid="thinning-note">
          {note}
        </p>
      )}
      {(model.invalid > 0 || shown.length === 1 || outside > 0 || unparseable > 0) && (
        <div className={styles.legend} role="status" aria-label="데이터 상태">
          {model.invalid > 0 && <span>{`데이터 ${model.invalid}건 무효`}</span>}
          {shown.length === 1 && <span>데이터 1건</span>}
          {outside > 0 && <span>{`구간 밖 체결 ${outside}건`}</span>}
          {unparseable > 0 && <span>{`체결 시각 오류 ${unparseable}건`}</span>}
        </div>
      )}
      {drawn.length > 0 && (
        <ul className={styles.srOnly} aria-label="체결 목록">
          {drawn.map((f, n) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: several fills can share time and side
            <li key={`${f.at}-${f.side}-${n}`}>{`${SIDE_LABEL[f.side]} ${detailTime(f.at)}`}</li>
          ))}
        </ul>
      )}
    </figure>
  );
}
