const ET_ZONE = "America/New_York";

const etFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: ET_ZONE,
  hourCycle: "h23",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

function etParts(d: Date): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of etFormat.formatToParts(d)) out[p.type] = p.value;
  return out;
}

export function parseInstant(t: string): number | null {
  const ms = Date.parse(t);
  return Number.isNaN(ms) ? null : ms;
}

export function etHhmm(date: Date): string {
  const p = etParts(date);
  return `${p.hour}:${p.minute}`;
}

export function etDay(t: string): string | null {
  const ms = parseInstant(t);
  if (ms === null) return null;
  const p = etParts(new Date(ms));
  return `${p.year}-${p.month}-${p.day}`;
}

export function formatEt(t: string): string {
  const ms = parseInstant(t);
  if (ms === null) return t;
  const p = etParts(new Date(ms));
  return `${p.month}-${p.day} ${p.hour}:${p.minute} ET`;
}

export interface RangeOption {
  key: string;
  label: string;

  days?: number | null;

  filter?: (p: { t: string }) => boolean;
}

export const DEFAULT_RANGES: readonly RangeOption[] = [
  { key: "1w", label: "1주", days: 7 },
  { key: "1m", label: "1개월", days: 30 },
  { key: "3m", label: "3개월", days: 90 },
  { key: "all", label: "전체", days: null },
];

export function todayRange(tradingDay: string): RangeOption {
  return { key: "today", label: "오늘", filter: (p) => etDay(p.t) === tradingDay };
}

export function sinceRange(startT: string, label = "회차"): RangeOption {
  return {
    key: "since",
    label,
    filter: (p) => {
      const s = parseInstant(startT);
      const v = parseInstant(p.t);
      return s !== null && v !== null && v >= s;
    },
  };
}

export function allRange(label = "전체"): RangeOption {
  return { key: "all", label, days: null };
}
