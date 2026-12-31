import Decimal from "decimal.js";
import type { Direction } from "../components/direction";

export const EMPTY = "—";

const HALF_UP = Decimal.ROUND_HALF_UP;

export type DecimalInput = string | null | undefined;

function warnDev(message: string): void {
  if (import.meta.env.DEV) console.warn(`[format] ${message}`);
}

const DECIMAL_RE = /^[+-]?\d+(\.\d+)?$/;

export function parseDecimal(value: DecimalInput): Decimal | null {
  if (value === null || value === undefined || value.trim() === "") return null;
  const text = value.trim();
  if (!DECIMAL_RE.test(text)) {
    warnDev(`not a decimal string: ${JSON.stringify(value)}`);
    return null;
  }
  return new Decimal(text);
}

function group(intPart: string): string {
  return intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

interface Rounded {
  negative: boolean;
  text: string; // unsigned, grouped
  zero: boolean;
}

function round(d: Decimal, dp: number, trim = false): Rounded {
  const r = d.toDecimalPlaces(dp, HALF_UP);
  const zero = r.isZero();
  let fixed = r.abs().toFixed(dp);
  if (trim && fixed.includes(".")) fixed = fixed.replace(/\.?0+$/, "");
  const [i = "0", f] = fixed.split(".");
  return { negative: !zero && r.isNegative(), text: f ? `${group(i)}.${f}` : group(i), zero };
}

export function directionOf(value: DecimalInput, dp = 2): Direction {
  const d = parseDecimal(value);
  if (d === null) return "flat";
  const r = d.toDecimalPlaces(dp, HALF_UP);
  if (r.isZero()) return "flat";
  return r.isPositive() ? "up" : "down";
}

export type Currency = "USD" | "KRW";

const CURRENCY: Record<Currency, { symbol: string; dp: number }> = {
  USD: { symbol: "$", dp: 2 },
  KRW: { symbol: "₩", dp: 0 },
};

export interface MoneyOptions {
  currency?: Currency;

  signed?: boolean;

  dp?: number;
}

export function formatMoney(value: DecimalInput, opts: MoneyOptions = {}): string {
  const d = parseDecimal(value);
  if (d === null) return EMPTY;
  const { symbol, dp } = CURRENCY[opts.currency ?? "USD"];
  const r = round(d, opts.dp ?? dp);
  const sign = r.negative ? "-" : opts.signed && !r.zero ? "+" : "";
  return `${sign}${symbol}${r.text}`;
}

export function formatMoneyTick(value: DecimalInput): string {
  const d = parseDecimal(value);
  if (d === null) return EMPTY;
  const r = round(d, d.decimalPlaces());
  return `${r.negative ? "-" : ""}$${r.text}`;
}

export function formatQuantity(value: DecimalInput, maxDp = 4): string {
  const d = parseDecimal(value);
  if (d === null) return EMPTY;
  const r = round(d, maxDp, true);
  return `${r.negative ? "-" : ""}${r.text}`;
}

export function formatNumber(value: DecimalInput, dp: number): string {
  const d = parseDecimal(value);
  if (d === null) return EMPTY;
  const r = round(d, dp);
  return `${r.negative ? "-" : ""}${r.text}`;
}

export interface PercentOptions {
  dp?: number;

  signed?: boolean;
}

export function formatPercent(value: DecimalInput, opts: PercentOptions = {}): string {
  const d = parseDecimal(value);
  if (d === null) return EMPTY;
  const r = round(d, opts.dp ?? 2);
  const sign = r.negative ? "-" : (opts.signed ?? true) && !r.zero ? "+" : "";
  return `${sign}${r.text}%`;
}

export interface Formatted {
  text: string;
  direction: Direction;
}

export function formatPnl(value: DecimalInput, currency: Currency = "USD"): Formatted {
  return {
    text: formatMoney(value, { currency, signed: true }),
    direction: directionOf(value, CURRENCY[currency].dp),
  };
}

export function formatPercentChange(value: DecimalInput, dp = 2): Formatted {
  return { text: formatPercent(value, { dp, signed: true }), direction: directionOf(value, dp) };
}

export const ET_ZONE = "America/New_York";
export const KST_ZONE = "Asia/Seoul";

export type TimeZoneId = typeof ET_ZONE | typeof KST_ZONE;

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatter(zone: TimeZoneId, withZoneName = false): Intl.DateTimeFormat {
  const id = `${zone}|${withZoneName}`;
  let f = formatters.get(id);
  if (!f) {
    f = new Intl.DateTimeFormat("en-US", {
      timeZone: zone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      ...(withZoneName ? { timeZoneName: "short" as const } : {}),
    });
    formatters.set(id, f);
  }
  return f;
}

function parts(date: Date, zone: TimeZoneId, withZoneName = false): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of formatter(zone, withZoneName).formatToParts(date)) out[p.type] = p.value;
  return out;
}

const ZONED_RE = /(Z|[+-]\d{2}(:?\d{2})?)$/i;

function toDate(input: string | Date | number): Date | null {
  if (typeof input === "string" && !ZONED_RE.test(input.trim())) {
    warnDev(`timestamp without Z/offset: ${JSON.stringify(input)}`);
    return null;
  }
  const d = input instanceof Date ? input : new Date(input);
  return Number.isNaN(d.getTime()) ? null : d;
}

export interface DateTimeOptions {
  seconds?: boolean;

  date?: boolean;
}

export function formatInZone(
  input: string | Date | number,
  zone: TimeZoneId,
  opts: DateTimeOptions = {},
): string {
  const date = toDate(input);
  if (date === null) return EMPTY;
  const p = parts(date, zone);
  const time = `${p.hour}:${p.minute}${opts.seconds ? `:${p.second}` : ""}`;
  return opts.date ? `${p.year}-${p.month}-${p.day} ${time}` : time;
}

export function formatDual(input: string | Date | number, opts: DateTimeOptions = {}): string {
  if (toDate(input) === null) return EMPTY;
  return `${formatInZone(input, KST_ZONE, opts)} KST / ${formatInZone(input, ET_ZONE, opts)} ET`;
}

export function formatDayKo(day: string): string {
  const m = /^\d{4}-(\d{2})-(\d{2})$/.exec(day);
  return m ? `${Number(m[1])}월 ${Number(m[2])}일` : day;
}

const kstWeekday = new Intl.DateTimeFormat("ko-KR", { timeZone: KST_ZONE, weekday: "short" });

export function formatUpcoming(input: string | Date | number, nowMs: number): string {
  const at = toDate(input);
  if (at === null) return EMPTY;
  const day = (d: Date) => formatInZone(d, KST_ZONE, { date: true }).slice(0, 10);
  if (day(at) === day(new Date(nowMs))) return formatInZone(at, KST_ZONE);
  const days = Math.abs(at.getTime() - nowMs) / 86_400_000;
  return days < 6
    ? `${kstWeekday.format(at)} ${formatInZone(at, KST_ZONE)}`
    : formatInZone(at, KST_ZONE, { date: true });
}

export function etZoneAbbreviation(input: string | Date | number): string {
  const date = toDate(input);
  return date === null ? EMPTY : (parts(date, ET_ZONE, true).timeZoneName ?? EMPTY);
}

export function etCalendarDate(input: string | Date | number): string {
  const date = toDate(input);
  if (date === null) return EMPTY;
  const p = parts(date, ET_ZONE);
  return `${p.year}-${p.month}-${p.day}`;
}

export function formatAge(elapsedMs: number): string {
  const s = Math.max(0, Math.floor(elapsedMs / 1000));
  if (s < 60) return `${s}초 전`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}분 전`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}시간 전`;
  return `${Math.floor(h / 24)}일 전`;
}

export function formatUpdatedAgo(lastSuccessAt: number | null, nowMs: number): string | null {
  return lastSuccessAt === null ? null : `${formatAge(nowMs - lastSuccessAt)} 갱신`;
}
