import {
  drawdownDomain,
  linearScale,
  type Point,
  paddedDomain,
  scaleSeries,
  toNumber,
  xPositions,
} from "./geometry";
import { niceTicks, type Ticks } from "./ticks";

export const W = 800;
export const H = 360;
export const EQ: readonly [number, number] = [12, 252];
export const DD: readonly [number, number] = [282, 350];

export interface PlotPointInput {
  equity: string;
  drawdown: string;
}

export interface ChartModel {
  xs: number[];
  eqPts: (Point | null)[];
  ddPts: (Point | null)[];
  yEq: (v: number) => number;
  yDd: (v: number) => number;
  eqTicks: Ticks;
  ddTicks: Ticks;

  levelY: number | null;
  invalid: number;
}

const valid = (a: readonly (number | null)[]) => a.filter((v): v is number => v !== null);

interface ModelOptions {
  readonly xs?: number[] | undefined;

  readonly drawdown?: boolean;

  readonly reference?: string | undefined;
}

const SAME = 1e-5;

function withReference(values: number[], reference: string | undefined): number[] {
  const line = reference === undefined ? null : toNumber(reference);
  if (line === null) return values;
  const near = values.some((v) => Math.abs(v - line) <= Math.abs(line) * SAME);
  return near ? values : [...values, line];
}

export function buildModel(
  shown: readonly PlotPointInput[],
  mddPct: string | null,
  { xs = xPositions(shown.length, 0, W), reference, drawdown = true }: ModelOptions = {},
): ChartModel {
  const eq = shown.map((p) => toNumber(p.equity));
  const dd = shown.map((p) => {
    const v = drawdown ? toNumber(p.drawdown) : null;
    return v === null ? null : Math.min(v, 0);
  });
  const level = mddPct === null ? null : toNumber(mddPct);
  const deepest = level !== null && level < 0 ? [level] : [];
  const eqDomain = paddedDomain(withReference(valid(eq), reference));
  const ddDomain = drawdownDomain([...valid(dd), ...deepest]);
  const yEq = linearScale(eqDomain, [EQ[1], EQ[0]]);
  const yDd = linearScale(ddDomain, [DD[1], DD[0]]);
  return {
    xs,
    eqPts: scaleSeries(eq, xs, yEq),
    ddPts: scaleSeries(dd, xs, yDd),
    yEq,
    yDd,
    eqTicks: niceTicks(eqDomain[0], eqDomain[1], 4),
    ddTicks: drawdown ? niceTicks(ddDomain[0], 0, 2) : { values: [], step: 0 },
    levelY: deepest.length > 0 ? yDd(deepest[0] as number) : null,
    invalid: shown.filter((_, i) => eq[i] === null || (drawdown && dd[i] === null)).length,
  };
}
