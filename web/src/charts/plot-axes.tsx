import styles from "./charts.module.css";

export interface AxisLabel {
  at: number;
  text: string;
}

export function ValueAxis({
  labels,
  height,
  testId,
}: {
  labels: readonly AxisLabel[];
  height: number;
  testId: string;
}) {
  return (
    <div className={styles.valueAxis} data-testid={testId} aria-hidden="true">
      {labels.map((l) => (
        <span key={`${l.at}-${l.text}`} style={{ top: `${(l.at / height) * 100}%` }}>
          {l.text}
        </span>
      ))}
    </div>
  );
}

export function TimeAxis({ labels, width }: { labels: readonly AxisLabel[]; width: number }) {
  return (
    <div className={styles.timeAxis} data-testid="x-axis" aria-hidden="true">
      {labels.map((l) => (
        <span key={`${l.at}-${l.text}`} style={{ left: `${(l.at / width) * 100}%` }}>
          {l.text}
        </span>
      ))}
    </div>
  );
}
