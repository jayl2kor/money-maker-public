export type Point = { x: number; y: number };
export type Domain = readonly [number, number];

const DECIMAL = /^-?\d+(\.\d+)?$/;

export function toNumber(value: string): number | null {
  if (!DECIMAL.test(value)) return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

const fmt = (n: number): string => String(Math.round(n * 100) / 100);

export function linearScale(domain: Domain, range: Domain): (v: number) => number {
  const [d0, d1] = domain;
  const [r0, r1] = range;
  if (d1 === d0) return () => (r0 + r1) / 2;
  return (v) => r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);
}

export function paddedDomain(values: readonly number[], pad = 0.05): Domain {
  if (values.length === 0) return [0, 1];
  const min = Math.min(...values);
  const max = Math.max(...values);
  if (min === max) {
    const d = Math.abs(min) * pad || 1;
    return [min - d, max + d];
  }
  const d = (max - min) * pad;
  return [min - d, max + d];
}

export function drawdownDomain(values: readonly number[], pad = 0.1): Domain {
  const min = Math.min(0, ...values);
  return min === 0 ? [-1, 0] : [min * (1 + pad), 0];
}

export function xPositions(count: number, left: number, right: number): number[] {
  if (count <= 0) return [];
  if (count === 1) return [(left + right) / 2];
  return Array.from({ length: count }, (_, i) => left + ((right - left) * i) / (count - 1));
}

export function linePath(points: readonly (Point | null)[]): string {
  let pen = false;
  const parts: string[] = [];
  for (const p of points) {
    if (p === null) {
      pen = false;
      continue;
    }
    parts.push(`${pen ? "L" : "M"}${fmt(p.x)} ${fmt(p.y)}`);
    pen = true;
  }
  return parts.join(" ");
}

function runs(points: readonly (Point | null)[]): Point[][] {
  const out: Point[][] = [];
  let cur: Point[] = [];
  for (const p of points) {
    if (p === null) {
      if (cur.length) out.push(cur);
      cur = [];
    } else cur.push(p);
  }
  if (cur.length) out.push(cur);
  return out;
}

export function areaPath(points: readonly (Point | null)[], baselineY: number): string {
  return runs(points)
    .filter((r) => r.length >= 2)
    .map((r) => {
      const first = r[0] as Point;
      const last = r[r.length - 1] as Point;
      return `${linePath(r)} L${fmt(last.x)} ${fmt(baselineY)} L${fmt(first.x)} ${fmt(baselineY)} Z`;
    })
    .join(" ");
}

export function trianglePath(cx: number, cy: number, size: number, dir: "up" | "down"): string {
  const h = size / 2;
  return dir === "up"
    ? `M${fmt(cx)} ${fmt(cy - h)} L${fmt(cx + h)} ${fmt(cy + h)} L${fmt(cx - h)} ${fmt(cy + h)} Z`
    : `M${fmt(cx)} ${fmt(cy + h)} L${fmt(cx + h)} ${fmt(cy - h)} L${fmt(cx - h)} ${fmt(cy - h)} Z`;
}

export function nearestIndex(xs: readonly number[], x: number): number {
  let best = -1;
  let bestDist = Number.POSITIVE_INFINITY;
  xs.forEach((v, i) => {
    const d = Math.abs(v - x);
    if (d < bestDist) {
      best = i;
      bestDist = d;
    }
  });
  return best;
}

export function scaleSeries(
  values: readonly (number | null)[],
  xs: readonly number[],
  yScale: (v: number) => number,
): (Point | null)[] {
  return values.map((v, i) => {
    const x = xs[i];
    return v === null || x === undefined ? null : { x, y: yScale(v) };
  });
}
