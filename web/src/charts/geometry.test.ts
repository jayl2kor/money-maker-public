import { describe, expect, it } from "vitest";
import {
  areaPath,
  drawdownDomain,
  linearScale,
  linePath,
  nearestIndex,
  paddedDomain,
  scaleSeries,
  toNumber,
  trianglePath,
  xPositions,
} from "./geometry";

describe("toNumber", () => {
  it("parses decimals and rejects junk", () => {
    expect(toNumber("48212.40")).toBe(48212.4);
    expect(toNumber("-0.0241")).toBe(-0.0241);
    expect(toNumber("")).toBeNull();
    expect(toNumber("abc")).toBeNull();
    expect(toNumber("Infinity")).toBeNull();
    expect(toNumber("1e3")).toBeNull();
    expect(toNumber("0x10")).toBeNull();
    expect(toNumber(" 5")).toBeNull();
    expect(toNumber("1.")).toBeNull();
  });
});

describe("linearScale", () => {
  it("maps domain to range (inverted y)", () => {
    const y = linearScale([0, 10], [100, 0]);
    expect(y(0)).toBe(100);
    expect(y(10)).toBe(0);
    expect(y(5)).toBe(50);
  });
  it("maps a flat domain to the midpoint", () => {
    expect(linearScale([3, 3], [0, 100])(3)).toBe(50);
  });
});

describe("paddedDomain", () => {
  it("pads the span", () => {
    expect(paddedDomain([100, 200], 0.1)).toEqual([90, 210]);
  });
  it("handles empty, one-point and flat series", () => {
    expect(paddedDomain([])).toEqual([0, 1]);
    expect(paddedDomain([100])).toEqual([95, 105]);
    expect(paddedDomain([0, 0])).toEqual([-1, 1]);
  });
});

describe("drawdownDomain", () => {
  it("reaches below the worst negative value and ends at 0", () => {
    const [lo, hi] = drawdownDomain([-1, -2.5, 0]);
    expect(hi).toBe(0);
    expect(lo).toBeCloseTo(-2.75);
  });
  it("falls back to [-1, 0] when there is no drawdown", () => {
    expect(drawdownDomain([])).toEqual([-1, 0]);
    expect(drawdownDomain([0, 0])).toEqual([-1, 0]);
  });
});

describe("xPositions", () => {
  it("spaces points evenly", () => {
    expect(xPositions(3, 0, 100)).toEqual([0, 50, 100]);
  });
  it("handles empty and single", () => {
    expect(xPositions(0, 0, 100)).toEqual([]);
    expect(xPositions(1, 0, 100)).toEqual([50]);
  });
});

describe("paths", () => {
  const a = { x: 0, y: 10 };
  const b = { x: 10, y: 20.126 };
  it("builds a line path with rounding", () => {
    expect(linePath([a, b])).toBe("M0 10 L10 20.13");
    expect(linePath([])).toBe("");
  });
  it("builds a closed area, empty for fewer than two points", () => {
    expect(areaPath([a, b], 50)).toBe("M0 10 L10 20.13 L10 50 L0 50 Z");
    expect(areaPath([a], 50)).toBe("");
    expect(areaPath([], 50)).toBe("");
  });
  it("breaks lines and areas at invalid points", () => {
    const c = { x: 20, y: 5 };
    const d = { x: 30, y: 6 };
    expect(linePath([a, b, null, c, d])).toBe("M0 10 L10 20.13 M20 5 L30 6");
    expect(linePath([null, null])).toBe("");
    expect(areaPath([a, null, c, d], 50)).toBe("M20 5 L30 6 L30 50 L20 50 Z");
  });
  it("builds triangles", () => {
    expect(trianglePath(10, 10, 8, "up")).toBe("M10 6 L14 14 L6 14 Z");
    expect(trianglePath(10, 10, 8, "down")).toBe("M10 14 L14 6 L6 6 Z");
  });
});

describe("nearestIndex / scaleSeries", () => {
  it("finds the nearest x", () => {
    expect(nearestIndex([0, 50, 100], 70)).toBe(1);
    expect(nearestIndex([], 5)).toBe(-1);
  });
  it("keeps null values aligned", () => {
    expect(scaleSeries([1, null, 3], [0, 5, 10], (v) => v * 2)).toEqual([
      { x: 0, y: 2 },
      null,
      { x: 10, y: 6 },
    ]);
  });
});
