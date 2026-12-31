import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EquityDrawdownChart, type EquityPoint } from "./equity-drawdown-chart";

const DAYS = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"];
const DD = ["0", "-1.2", "-2.41", "-0.5", "0", "-0.8"];
const POINTS: EquityPoint[] = DAYS.map((d, i) => ({
  t: `${d}T21:00:00Z`,
  equity: `${48000 + i * 100}.00`,
  drawdown: DD[i] as string,
}));
const day = (t: string) => t.slice(0, 10);
const money = (s: string) => `$${s}`;
const circleTitles = (c: HTMLElement) =>
  [...c.querySelectorAll("circle > title")].map((t) => t.textContent);

describe("EquityDrawdownChart detail", () => {
  it("labels both value axes", () => {
    render(<EquityDrawdownChart points={POINTS} formatValue={money} formatTime={day} />);
    const equityAxis = screen.getByTestId("y-axis-equity");
    expect(equityAxis.children.length).toBeGreaterThanOrEqual(2);
    expect(within(equityAxis).getByText("$48200")).toBeInTheDocument();
    const ddAxis = screen.getByTestId("y-axis-drawdown");
    expect(within(ddAxis).getByText("0%")).toBeInTheDocument();
    expect(within(ddAxis).getByText("-2%")).toBeInTheDocument();
  });

  it("labels the time axis at ET day starts without crowding", () => {
    render(<EquityDrawdownChart points={POINTS} formatTime={day} />);
    const labels = [...screen.getByTestId("x-axis").children].map((c) => c.textContent);
    expect(labels[0]).toBe("12-01");
    expect(labels.length).toBeLessThanOrEqual(6);
  });

  it("shows the current value, range high and MDD in the header", () => {
    render(
      <EquityDrawdownChart
        points={POINTS}
        formatValue={money}
        formatTime={day}
        basisLabel="5분봉"
      />,
    );
    const stats = screen.getByRole("group", { name: "구간 요약" });
    expect(stats).toHaveTextContent("평가액$48500.00");
    expect(stats).toHaveTextContent("구간 최고$48500.00");
    expect(stats).toHaveTextContent("구간 최저$48000.00");
    expect(stats).toHaveTextContent("현재 낙폭-0.8%");
    expect(stats).toHaveTextContent("MDD (5분봉 기준)-2.41%");
  });

  it("marks the MDD peak, trough, band and recovery", () => {
    const { container } = render(
      <EquityDrawdownChart points={POINTS} formatValue={money} formatTime={day} />,
    );
    expect(screen.getByTestId("mdd-band")).toBeInTheDocument();
    expect(circleTitles(container)).toEqual([
      "MDD 고점 2026-12-01 · 평가액 $48000.00",
      "MDD 저점 2026-12-03 · 낙폭 -2.41%",
    ]);
    expect(screen.getByTestId("mdd-caption")).toHaveTextContent(
      "MDD -2.41% · 고점 2026-12-01 → 저점 2026-12-03 · 회복 2026-12-07",
    );
    expect(screen.getByTestId("mdd-line-label")).toHaveTextContent("MDD -2.41%");
  });

  it("prefers the server MDD and says when it has not recovered", () => {
    render(
      <EquityDrawdownChart
        points={POINTS}
        formatTime={day}
        maxDrawdown={{
          pct: "-3.1234",
          peak_t: POINTS[0]?.t ?? null,
          trough_t: POINTS[2]?.t ?? null,
          recovery_t: null,
        }}
      />,
    );
    expect(screen.getByTestId("mdd-caption")).toHaveTextContent(
      "MDD -3.1234% · 고점 2026-12-01 → 저점 2026-12-03 · 미회복",
    );
  });

  it("has no MDD marks when nothing dropped", () => {
    const flat = POINTS.map((p) => ({ ...p, drawdown: "0" }));
    const { container } = render(<EquityDrawdownChart points={flat} formatTime={day} />);
    expect(screen.queryByTestId("mdd-band")).toBeNull();
    expect(circleTitles(container)).toEqual([]);
    expect(screen.getByTestId("mdd-caption")).toHaveTextContent("MDD 0% · 낙폭 없음");
  });

  it("a drop that cannot be measured is not drawn anywhere, and its reason stands instead", () => {
    const reason = "이 기간에 입출금이 있어 낙폭을 계산하지 않았습니다.";
    const { container } = render(
      <EquityDrawdownChart points={POINTS} formatTime={day} withoutDrawdown={reason} />,
    );
    expect(screen.getByText(reason)).toBeInTheDocument();
    for (const id of ["mdd-band", "mdd-caption", "mdd-line-label"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
    expect(circleTitles(container)).toEqual([]);
    expect(container.querySelector("path[class*='ddLine']")).toBeNull();
    expect(screen.getByTestId("y-axis-drawdown")).toBeEmptyDOMElement();
    expect(container.textContent?.replace(reason, "")).not.toMatch(/낙폭 -|MDD|고점 대비/);
    expect(screen.getByTestId("readout")).toHaveTextContent("평가액 48500.00");
  });

  it("notes a thinned series", () => {
    render(<EquityDrawdownChart points={POINTS} pointCount={4032} />);
    expect(screen.getByTestId("thinning-note")).toHaveTextContent("원본 4,032개 지점 중 6개 표시");
  });

  it("shows no thinning note when every point is drawn", () => {
    render(<EquityDrawdownChart points={POINTS} pointCount={6} />);
    expect(screen.queryByTestId("thinning-note")).toBeNull();
  });

  describe("one market day", () => {
    const at = (hour: string) => `2026-12-24T${hour}:00Z`;
    const day: EquityPoint[] = [
      { t: at("10:00"), equity: "100", drawdown: "0" },
      { t: at("12:00"), equity: "90", drawdown: "-10" },
    ];
    const span = { from: at("10:00"), to: at("20:00") };
    const bands = [
      {
        label: "보유",
        segments: [
          { from: at("10:00"), to: at("15:00"), label: "현금" },
          { from: at("15:00"), to: at("20:00"), label: "SOXL 5주", tone: "held" as const },
        ],
      },
    ];
    const lineOf = (c: HTMLElement) =>
      c.querySelector("path[class*='equityLine']")?.getAttribute("d");

    it("puts points at their time, so an open day leaves its rest empty", () => {
      const { container, rerender } = render(<EquityDrawdownChart points={day} span={span} />);
      expect(lineOf(container)).toMatch(/^M0 \S+ L160 /);
      rerender(<EquityDrawdownChart points={day} />);
      expect(lineOf(container)).toMatch(/^M0 \S+ L800 /);
    });

    it("lays the bands and the given clock marks on the same axis", () => {
      render(
        <EquityDrawdownChart
          points={day}
          span={span}
          bands={bands}
          xTicks={[{ t: at("15:00"), label: "00:00" }]}
          xLabel="한국"
        />,
      );
      const stretches = within(screen.getByRole("list", { name: "보유" })).getAllByRole("listitem");
      expect(stretches.map((s) => [s.textContent, s.style.left, s.style.width])).toEqual([
        ["현금", "0%", "50%"],
        ["SOXL 5주", "50%", "50%"],
      ]);
      const axis = screen.getByTestId("x-axis");
      expect(axis).toHaveTextContent(/^00:00$/);
      expect(axis.querySelector("span")).toHaveStyle({ left: "50%" });
      expect(screen.getByText("한국")).toBeInTheDocument();
    });

    it("points after the end of the day keep their distance: the axis goes on to the last", () => {
      const late = ["20:00", "21:00", "22:00", "23:00", "24:00"].map((hour) => ({
        t: at(hour === "24:00" ? "23:59" : hour),
        equity: "95",
        drawdown: "-5",
      }));
      const { container } = render(
        <EquityDrawdownChart
          points={[...day, ...late]}
          span={span}
          bands={bands}
          xTicks={[{ t: at("20:00"), label: "05:00" }]}
          fills={[{ at: at("22:00"), side: "sell" }]}
        />,
      );
      const xs = [...(lineOf(container) ?? "").matchAll(/[ML](\S+) /g)].map((m) => Number(m[1]));
      expect(new Set(xs).size).toBe(7);
      expect(xs.at(-1)).toBe(800);
      expect(xs[2]).toBeLessThan(600);
      const held = within(screen.getByRole("list", { name: "보유" })).getByText("SOXL 5주");
      const end = Number.parseFloat(held.style.left) + Number.parseFloat(held.style.width);
      expect(end).toBeLessThan(75);
      const mark = screen.getByTestId("x-axis").querySelector("span");
      expect(Number.parseFloat(mark?.style.left ?? "")).toBeCloseTo(end, 2);
      const triangle = container.querySelector("path[class*='sell']")?.getAttribute("d") ?? "";
      expect(Number(/^M(\S+?)[ ,]/.exec(triangle)?.[1])).toBeLessThan(740);
    });

    it("draws no band without the day it belongs to", () => {
      render(<EquityDrawdownChart points={day} bands={bands} />);
      expect(screen.queryByRole("list", { name: "보유" })).toBeNull();
    });

    it("a reference that is the curve's own level does not blow up a flat day", () => {
      const flat = day.map((p) => ({ ...p, equity: "20000.17", drawdown: "0" }));
      render(<EquityDrawdownChart points={flat} span={span} reference="20000.1663" />);
      const ticks = [...screen.getByTestId("y-axis-equity").children].map((c) => c.textContent);
      expect(ticks.every((t) => /^\d+$/.test(t ?? ""))).toBe(true);
      expect(screen.getByTestId("reference-line")).toBeInTheDocument();
    });

    it("keeps the reference line inside the plot and keeps every MDD mark", () => {
      const { container } = render(
        <EquityDrawdownChart points={day} span={span} reference="200" direction="down" />,
      );
      const y = Number(
        /M0 (\S+?)H/.exec(screen.getByTestId("reference-line").getAttribute("d") ?? "")?.[1],
      );
      expect(y).toBeGreaterThan(0);
      expect(y).toBeLessThan(360);
      expect(container.querySelector("figure")).toHaveAttribute("data-direction", "down");
      expect(screen.getByTestId("mdd-band")).toBeInTheDocument();
      expect(circleTitles(container)).toHaveLength(2);
      expect(screen.getByTestId("mdd-line-label")).toHaveTextContent("MDD -10%");
    });
  });

  describe("under a value that already stands above it (compact)", () => {
    const open = () => {
      const view = render(<EquityDrawdownChart points={POINTS} formatTime={day} compact />);
      const plot = screen.getByTestId("equity-plot");
      plot.getBoundingClientRect = () => ({ left: 0, width: 800 }) as DOMRect;
      const cross = () => view.container.querySelector("line[class*='crosshair']");
      const hidden = () => screen.getByTestId("readout").className.includes("srOnly");
      return { ...view, plot, cross, hidden };
    };

    it("keeps one line: the highest, the lowest and the MDD with its times, then the legend", () => {
      const { container } = open();
      const summary = screen.getByRole("group", { name: "구간 요약" });
      expect(summary).toHaveTextContent(
        /^구간 최고 \S+구간 최저 \S+지금 낙폭 \S+%MDD -\S+% · 고점 .+ → 저점 .+$/,
      );
      expect(within(summary).getByTestId("mdd-caption")).toBeInTheDocument();
      expect(summary).not.toHaveTextContent(/평가액|현재 낙폭/);
      expect(container.textContent?.match(/MDD -/g)).toHaveLength(2); // the line and the mark
      expect(screen.getByText("아래 영역: 고점 대비 낙폭")).toBeInTheDocument();
      expect(screen.queryByTestId("thinning-note")).toBeNull();
    });

    it("tells when the highest value was, the drop now and how long the peak is ago", () => {
      const open = [
        { t: "2026-12-01T21:00:00Z", equity: "100", drawdown: "0" },
        { t: "2026-12-02T21:00:00Z", equity: "80", drawdown: "-20" },
        { t: "2026-12-11T21:00:00Z", equity: "90", drawdown: "-10" },
      ];
      render(<EquityDrawdownChart points={open} compact />);
      const summary = screen.getByRole("group", { name: "구간 요약" });
      expect(within(summary).getByText(/^구간 최고/)).toHaveAttribute(
        "title",
        "2026-12-02 06:00 KST / 2026-12-01 16:00 ET",
      );
      expect(summary).toHaveTextContent("지금 낙폭 -10%");
      expect(summary).toHaveTextContent("미회복 · 고점 후 10일");
    });

    it("without a measured drop there is no drop now either", () => {
      render(<EquityDrawdownChart points={POINTS} compact withoutDrawdown="이유" />);
      expect(screen.getByRole("group", { name: "구간 요약" })).not.toHaveTextContent("낙폭");
    });

    it("says when only the last fills are marked", () => {
      const view = render(<EquityDrawdownChart points={POINTS} compact />);
      expect(screen.queryByText(/최근 500건/)).toBeNull();
      view.rerender(<EquityDrawdownChart points={POINTS} compact fillLimit={500} />);
      expect(screen.getByText("체결 표시는 최근 500건까지")).toBeInTheDocument();
    });

    it("says in the same line that points were left out", () => {
      render(<EquityDrawdownChart points={POINTS} formatTime={day} compact pointCount={4000} />);
      const summary = screen.getByRole("group", { name: "구간 요약" });
      expect(within(summary).getByTestId("thinning-note")).toHaveTextContent(
        /^원본 4,000개 지점 중 \d+개 표시/,
      );
      expect(screen.getAllByTestId("thinning-note")).toHaveLength(1);
    });

    it("the crosshair and its line are there only while someone points at the chart", () => {
      const { plot, cross, hidden } = open();
      expect(cross()).toBeNull();
      expect(hidden()).toBe(true);
      fireEvent.pointerMove(plot, { clientX: 320 });
      expect(cross()).not.toBeNull();
      expect(hidden()).toBe(false);
      fireEvent.pointerLeave(plot);
      expect(cross()).toBeNull();
      expect(hidden()).toBe(true);
    });

    it("the keyboard brings them too, until the chart is left", () => {
      const { plot, cross, hidden } = open();
      fireEvent.keyDown(plot, { key: "ArrowLeft" });
      expect(cross()).not.toBeNull();
      expect(hidden()).toBe(false);
      expect(screen.getByRole("status", { name: "커서 안내" })).not.toBeEmptyDOMElement();
      fireEvent.blur(plot);
      expect(cross()).toBeNull();
      expect(hidden()).toBe(true);
    });

    it("elsewhere the crosshair keeps resting on the last point", () => {
      const { container } = render(<EquityDrawdownChart points={POINTS} formatTime={day} />);
      expect(container.querySelector("line[class*='crosshair']")).not.toBeNull();
      expect(screen.getByRole("group", { name: "구간 요약" })).toHaveTextContent("현재 낙폭");
    });
  });

  it("adds the fills at the cursor to the readout and the hover tooltip", () => {
    const fills = [
      { at: "2026-12-03T21:00:00Z", side: "buy" as const },
      { at: "2026-12-03T21:00:00Z", side: "buy" as const },
      { at: "2026-12-03T21:00:00Z", side: "sell" as const },
    ];
    render(<EquityDrawdownChart points={POINTS} fills={fills} formatTime={day} />);
    const plot = screen.getByTestId("equity-plot");
    plot.getBoundingClientRect = () => ({ left: 0, width: 800 }) as DOMRect;
    expect(screen.queryByTestId("chart-tooltip")).toBeNull();
    fireEvent.pointerMove(plot, { clientX: 320 });
    expect(screen.getByTestId("readout")).toHaveTextContent("2026-12-03");
    expect(screen.getByTestId("readout")).toHaveTextContent("체결 매수 2 · 매도 1");
    expect(screen.getByTestId("chart-tooltip")).toHaveTextContent("낙폭 -2.41%");
    fireEvent.pointerLeave(plot);
    expect(screen.queryByTestId("chart-tooltip")).toBeNull();
  });
});
