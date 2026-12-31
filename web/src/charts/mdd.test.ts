import { describe, expect, it } from "vitest";
import { summarizeMdd } from "./mdd";

const at = (i: number) => `2026-12-${String(i + 1).padStart(2, "0")}T21:00:00Z`;
const series = (dd: string[]) => dd.map((d, i) => ({ t: at(i), drawdown: d }));

describe("summarizeMdd from the points", () => {
  it("finds the peak before, the trough and the recovery after", () => {
    expect(summarizeMdd(series(["0", "-1", "-3", "-2", "0", "-1"]))).toEqual({
      pct: "-3",
      peak: 0,
      trough: 2,
      recovery: 4,
    });
  });

  it("compares decimals, not strings", () => {
    expect(summarizeMdd(series(["0", "-10.1", "-9.4477"]))).toMatchObject({
      pct: "-10.1",
      trough: 1,
      recovery: null,
    });
  });

  it("takes the last high before the trough and the first equal trough", () => {
    expect(summarizeMdd(series(["0", "-2", "0", "-2", "-1"]))).toEqual({
      pct: "-2",
      peak: 0,
      trough: 1,
      recovery: 2,
    });
    expect(summarizeMdd(series(["0", "-1", "0", "-4"]))).toMatchObject({ peak: 2, trough: 3 });
  });

  it("reports a flat series and refuses a lone point", () => {
    expect(summarizeMdd(series(["0", "0"]))).toEqual({
      pct: "0",
      peak: null,
      trough: null,
      recovery: null,
    });
    expect(summarizeMdd(series(["0"]))).toBeNull();
  });

  it("skips unparseable drawdowns", () => {
    expect(summarizeMdd(series(["0", "x", "-2", "0"]))).toEqual({
      pct: "-2",
      peak: 0,
      trough: 2,
      recovery: 3,
    });
  });
});

describe("summarizeMdd with the server summary", () => {
  const pts = series(["0", "-1", "-3", "-2", "-1"]);

  it("uses the server's full-resolution values and maps its times to points", () => {
    const server = { pct: "-3.5", peak_t: at(0), trough_t: at(2), recovery_t: null };
    expect(summarizeMdd(pts, server)).toEqual({ pct: "-3.5", peak: 0, trough: 2, recovery: null });
  });

  it("maps a time between points to the same-or-previous point", () => {
    const server = {
      pct: "-3",
      peak_t: "2026-12-01T22:00:00Z",
      trough_t: at(2),
      recovery_t: "2026-12-30T00:00:00Z",
    };
    expect(summarizeMdd(pts, server)).toEqual({ pct: "-3", peak: 0, trough: 2, recovery: null });
  });

  it("keeps a server summary without a drop", () => {
    const server = { pct: "0", peak_t: null, trough_t: null, recovery_t: null };
    expect(summarizeMdd(pts, server)).toEqual({
      pct: "0",
      peak: null,
      trough: null,
      recovery: null,
    });
  });
});
