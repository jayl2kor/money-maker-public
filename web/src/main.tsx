import { useState } from "react";
import { createRoot } from "react-dom/client";
import { EquityDrawdownChart, type EquityPoint } from "./charts/equity-drawdown-chart";
import type { Fill } from "./charts/fills";
import { etHhmm } from "./charts/time";
import { DataPanel } from "./components/data-panel";
import { MetricTile } from "./components/metric-tile";
import { directionOf, formatMoney, formatMoneyTick } from "./lib/format";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/viewer.css";

const labels = {
  confirmed: [
    "신호 일치",
    "개장 5분 시점에 두 신호가 일치해 장중 청산을 건너뛰고 예정된 시각에 매도했습니다.",
  ],
  unconfirmed: ["신호 불일치", "두 신호가 달라 기본 손절 기준과 장중 청산 일정을 유지했습니다."],
  decline: ["가격 급락", "신호가 일치했지만 가격이 손절 기준에 닿아 다음 분봉에 매도했습니다."],
} as const;
const reasons = { open: "신규 진입", intraday: "장중 청산", close: "예정 청산", stop: "손절" };
interface Trade extends Fill {
  quantity: number;
  price: string;
  fee: string;
  reason: keyof typeof reasons;
}
interface Result {
  key: keyof typeof labels;
  points: EquityPoint[];
  fills: Trade[];
  stop: number;
  initial: string;
  pnl: string;
  fees: string;
}

function Viewer({ rows }: { rows: Result[] }) {
  const [index, select] = useState(0);
  const data = rows[index];
  if (!data) return <p role="alert">표시할 예제가 없습니다.</p>;
  const direction = directionOf(data.pnl);
  return (
    <main>
      <header className="mast">
        <strong>Money Maker</strong>
        <span>모의 거래 전용</span>
      </header>
      <div className="heading">
        <div>
          <h1>
            X226H <span>· SOXL</span>
          </h1>
          <p>가상 시세로 재생하는 정규장 하루</p>
        </div>
        <fieldset>
          <legend>시나리오 선택</legend>
          {rows.map((row, i) => (
            <button
              key={row.key}
              type="button"
              aria-pressed={i === index}
              onClick={() => select(i)}
            >
              {labels[row.key][0]}
            </button>
          ))}
        </fieldset>
      </div>
      <p className="message" aria-live="polite">
        {labels[data.key][1]}
      </p>
      <div className="metrics">
        <MetricTile label="시작 자금" value={formatMoney(data.initial)} />
        <MetricTile label="실현 손익" value={formatMoney(data.pnl)} direction={direction} />
        <MetricTile label="총 수수료" value={formatMoney(data.fees)} />
        <MetricTile label="손절 기준" value={`${data.stop / 100}%`} />
      </div>
      <DataPanel title="평가액과 낙폭" actions={<span className="note">1분봉 · 뉴욕 시간</span>}>
        <EquityDrawdownChart
          key={data.key}
          points={data.points}
          fills={data.fills}
          ranges={[]}
          formatTime={(value) => etHhmm(new Date(value))}
          formatValue={formatMoney}
          formatAxisValue={formatMoneyTick}
          direction={direction}
          reference={data.initial}
          referenceLabel="시작 자금"
          basisLabel="1분봉"
        />
      </DataPanel>
      <DataPanel title="모의 체결 내역">
        <div className="scroll">
          <table aria-label="가상 거래 체결 내역">
            <thead>
              <tr>
                {["시각(ET)", "구분", "수량", "체결가", "수수료", "사유"].map((t) => (
                  <th scope="col" key={t}>
                    {t}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.fills.map((f) => (
                <tr key={f.at}>
                  <td>{etHhmm(new Date(f.at))}</td>
                  <td data-side={f.side}>{f.side === "buy" ? "매수" : "매도"}</td>
                  <td>{f.quantity}주</td>
                  <td>{formatMoney(f.price, { dp: 4 })}</td>
                  <td>{formatMoney(f.fee, { dp: 4 })}</td>
                  <td>{reasons[f.reason]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </DataPanel>
      <footer>시세와 신호는 예제용입니다. 실제 계좌에 연결하거나 주문을 전송하지 않습니다.</footer>
    </main>
  );
}

const host = document.getElementById("root");
if (!host) throw new Error("Missing root");
const root = createRoot(host);
root.render(<main role="status">모의 거래를 불러오는 중입니다.</main>);
fetch("/simulation.json", { credentials: "omit" })
  .then(async (response) => {
    if (!response.ok) throw new Error("Missing sample");
    const rows: Result[] = await response.json();
    if (
      !Array.isArray(rows) ||
      rows.length !== 3 ||
      rows.some(
        (r) => !Object.hasOwn(labels, r.key) || !Array.isArray(r.points) || !Array.isArray(r.fills),
      )
    )
      throw new Error("Invalid sample");
    root.render(<Viewer rows={rows} />);
  })
  .catch(() =>
    root.render(
      <main>
        <p role="alert">
          예제를 불러오지 못했습니다. 프로젝트 루트에서{" "}
          <code>uv run --frozen python -m money_maker.demo</code>를 실행한 뒤 새로고침해 주세요.
        </p>
      </main>,
    ),
  );
