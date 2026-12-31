import { etDay, etHhmm, parseInstant } from "./time";

const NICE = [1, 2, 2.5, 5, 10] as const;

export function niceStep(span: number, count: number): number {
  const raw = span / Math.max(count, 1);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const factor = NICE.find((n) => n * magnitude >= raw) ?? 10;
  return Number((factor * magnitude).toPrecision(12));
}

export function tickDecimals(step: number): number {
  const text = String(step);
  if (text.includes("e")) return Math.max(0, 1 - Math.floor(Math.log10(step)));
  return text.split(".")[1]?.length ?? 0;
}

export interface Ticks {
  values: number[];
  step: number;
}

export function niceTicks(min: number, max: number, count: number): Ticks {
  if (!Number.isFinite(min) || !Number.isFinite(max) || max < min) return { values: [], step: 0 };
  if (max === min) return { values: [min], step: 0 };
  const step = niceStep(max - min, count);
  if (!(step > 0) || !Number.isFinite(step)) return { values: [min, max], step: 0 };
  const decimals = tickDecimals(step);
  const values: number[] = [];
  for (let k = Math.ceil(min / step - 1e-9); k * step <= max + step * 1e-9; k += 1) {
    values.push(Number((k * step).toFixed(decimals)) + 0); // "+ 0" turns -0 into 0
  }
  return { values, step };
}

export function tickText(value: number, step: number): string {
  return step === 0 ? String(value) : value.toFixed(tickDecimals(step));
}

export interface TimeTick {
  index: number;
  label: string;
}

function thin(ticks: TimeTick[], max: number): TimeTick[] {
  const stride = Math.ceil(ticks.length / Math.max(max, 1));
  return ticks.filter((_, i) => i % stride === 0);
}

export function timeTicks(times: readonly string[], max: number): TimeTick[] {
  const days = times.map((t) => (parseInstant(t) === null ? null : etDay(t)));
  const first = days[0];
  if (first === undefined) return [];
  const oneDay = days.every((d) => d === first);
  const keyOf = (i: number): string | null => {
    const t = times[i] as string;
    const ms = parseInstant(t);
    if (ms === null) return null;
    return oneDay ? etHhmm(new Date(ms)).slice(0, 2) : (days[i] ?? null);
  };
  const ticks: TimeTick[] = [];
  let prev: string | null = null;
  for (let i = 0; i < times.length; i += 1) {
    const key = keyOf(i);
    if (key === null || key === prev) continue;
    const isStart = prev === null;
    prev = key;
    const label = oneDay ? etHhmm(new Date(parseInstant(times[i] as string) as number)) : "";
    if (oneDay && isStart && times.length > 1 && !label.endsWith(":00")) continue;
    ticks.push({ index: i, label: oneDay ? label : key.slice(5) });
  }
  return thin(ticks, max);
}
