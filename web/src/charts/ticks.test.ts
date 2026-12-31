import { describe, expect, it } from "vitest";
import { niceStep, niceTicks, tickDecimals, timeTicks } from "./ticks";

describe("niceTicks", () => {
  it("stops on a span too small for a step instead of looping", () => {
    expect(niceTicks(0, 5e-324, 4)).toEqual({ values: [0, 5e-324], step: 0 });
  });
  it("returns round multiples of a 1/2/2.5/5 step inside the domain", () => {
    const ticks = niceTicks(27010, 27720, 4);
    expect(ticks.values).toEqual([27200, 27400, 27600]);
    expect(ticks.step).toBe(200);
  });

  it("covers a drawdown domain that ends at zero", () => {
    expect(niceTicks(-10.39, 0, 3).values).toEqual([-10, -5, 0]);
    expect(niceTicks(-1, 0, 3).values).toEqual([-1, -0.5, 0]);
  });

  it("keeps a flat or empty domain defined", () => {
    expect(niceTicks(5, 5, 4).values).toEqual([5]);
    expect(niceTicks(Number.NaN, 1, 4).values).toEqual([]);
  });

  it("picks nice steps and the decimals they need", () => {
    expect(niceStep(710, 4)).toBe(200);
    expect(niceStep(0.9, 4)).toBe(0.25);
    expect(niceStep(9, 3)).toBe(5);
    expect(tickDecimals(200)).toBe(0);
    expect(tickDecimals(0.5)).toBe(1);
    expect(tickDecimals(2.5)).toBe(1);
    expect(tickDecimals(0.25)).toBe(2);
  });
});

describe("timeTicks", () => {
  const daily = [
    "2026-12-01",
    "2026-12-02",
    "2026-12-03",
    "2026-12-04",
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
    "2026-12-10",
    "2026-12-11",
    "2026-12-14",
    "2026-12-15",
  ].map((d) => `${d}T21:00:00Z`);

  it("labels ET day starts across days, thinned to the limit", () => {
    const ticks = timeTicks(daily, 4);
    expect(ticks.length).toBeLessThanOrEqual(4);
    expect(ticks[0]).toEqual({ index: 0, label: "12-01" });
    expect(ticks.every((t, i) => i === 0 || t.index > (ticks[i - 1]?.index ?? -1))).toBe(true);
    expect(ticks.every((t) => /^\d\d-\d\d$/.test(t.label))).toBe(true);
  });

  it("labels whole ET hours within one day", () => {
    const start = Date.parse("2026-12-22T09:01:00Z");
    const minutes = Array.from({ length: 457 }, (_, i) =>
      new Date(start + i * 60_000).toISOString(),
    );
    const ticks = timeTicks(minutes, 6);
    expect(ticks.length).toBeGreaterThanOrEqual(3);
    expect(ticks.length).toBeLessThanOrEqual(6);
    expect(ticks.every((t) => /^\d\d:00$/.test(t.label))).toBe(true);
    expect(ticks[0]?.label).toBe("05:00");
    expect(minutes[ticks[0]?.index ?? -1]).toBe("2026-12-22T10:00:00.000Z");
  });

  it("returns nothing for no points and one tick for one point", () => {
    expect(timeTicks([], 4)).toEqual([]);
    expect(timeTicks(["2026-12-22T15:00:00Z"], 4)).toEqual([{ index: 0, label: "10:00" }]);
  });
});
