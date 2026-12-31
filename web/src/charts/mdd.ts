import { parseDecimal } from "../lib/format";
import { lastAtOrBefore } from "./fills";
import { parseInstant } from "./time";

export interface MaxDrawdownInput {
  pct: string;
  peak_t: string | null;
  trough_t: string | null;
  recovery_t: string | null;
}

export interface MddSummary {
  pct: string;
  peak: number | null;
  trough: number | null;
  recovery: number | null;
}

interface DrawdownPoint {
  t: string;
  drawdown: string;
}

const FLAT = { peak: null, trough: null, recovery: null } as const;

function fromPoints(points: readonly DrawdownPoint[]): MddSummary {
  const values = points.map((p) => parseDecimal(p.drawdown));
  let trough = -1;
  values.forEach((v, i) => {
    const best = values[trough];
    if (v !== null && (best == null || v.lt(best))) trough = i;
  });
  const low = values[trough];
  if (low == null || !low.isNegative()) return { pct: "0", ...FLAT };
  const high = (i: number) => {
    const v = values[i];
    return v != null && !v.isNegative();
  };
  let peak = values.findIndex((v) => v !== null);
  for (let i = trough; i >= 0; i -= 1) {
    if (high(i)) {
      peak = i;
      break;
    }
  }
  const after = values.findIndex((_, i) => i > trough && high(i));
  return {
    pct: (points[trough] as DrawdownPoint).drawdown,
    peak,
    trough,
    recovery: after < 0 ? null : after,
  };
}

function indexOf(points: readonly DrawdownPoint[], times: readonly number[], t: string | null) {
  if (t === null) return null;
  const exact = points.findIndex((p) => p.t === t);
  if (exact >= 0) return exact;
  const ms = parseInstant(t);
  const last = times[times.length - 1];
  if (ms === null || last === undefined || ms > last) return null;
  const i = lastAtOrBefore(times, ms);
  return i < 0 ? null : i;
}

export function summarizeMdd(
  points: readonly DrawdownPoint[],
  server?: MaxDrawdownInput | null,
): MddSummary | null {
  if (server) {
    const times = points.map((p) => parseInstant(p.t) ?? Number.NaN);
    return {
      pct: server.pct,
      peak: indexOf(points, times, server.peak_t),
      trough: indexOf(points, times, server.trough_t),
      recovery: indexOf(points, times, server.recovery_t),
    };
  }
  return points.length < 2 ? null : fromPoints(points);
}
