import { parseInstant } from "./time";

export interface Fill {
  at: string;
  side: "buy" | "sell";

  point_t?: string;
}

export interface DrawnFill {
  side: "buy" | "sell";

  index: number;
  at: string;
}

export interface FillPlacement {
  drawn: DrawnFill[];

  outside: number;

  unparseable: number;
}

export function lastAtOrBefore(times: readonly number[], x: number): number {
  let lo = 0;
  let hi = times.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if ((times[mid] as number) <= x) {
      found = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return found;
}

export function placeFills(
  points: readonly { t: string }[],
  fills: readonly Fill[],
): FillPlacement {
  const times = points.map((p) => parseInstant(p.t) ?? Number.NaN);
  const drawn: DrawnFill[] = [];
  let outside = 0;
  let unparseable = 0;
  const last = times[times.length - 1];
  for (const f of fills) {
    if (f.point_t !== undefined) {
      const index = points.findIndex((p) => p.t === f.point_t);
      if (index < 0) outside += 1;
      else drawn.push({ side: f.side, index, at: f.at });
      continue;
    }
    const at = parseInstant(f.at);
    if (at === null) {
      unparseable += 1;
      continue;
    }
    const index = lastAtOrBefore(times, at);
    if (index < 0 || last === undefined || at > last) outside += 1;
    else drawn.push({ side: f.side, index, at: f.at });
  }
  return { drawn, outside, unparseable };
}
