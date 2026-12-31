import styles from "./charts.module.css";
import type { Point } from "./geometry";
import type { MddSummary } from "./mdd";

export interface MddGeometry {
  xs: readonly number[];
  eqPts: readonly (Point | null)[];
  ddPts: readonly (Point | null)[];

  levelY: number | null;
  top: number;
  bottom: number;
  width: number;
}

export interface MddText {
  peak: string;
  trough: string;
}

export function MddLayers({
  mdd,
  geo,
  text,
}: {
  mdd: MddSummary | null;
  geo: MddGeometry;
  text: MddText;
}) {
  if (mdd === null || mdd.trough === null) return null;
  const last = geo.xs.length - 1;
  const x0 = geo.xs[mdd.peak ?? mdd.trough] ?? 0;
  const x1 = geo.xs[mdd.recovery ?? last] ?? geo.width;
  const peak = mdd.peak === null ? null : geo.eqPts[mdd.peak];
  const trough = geo.ddPts[mdd.trough];
  return (
    <g>
      <rect
        className={styles.mddBand}
        data-testid="mdd-band"
        x={Math.min(x0, x1)}
        width={Math.max(Math.abs(x1 - x0), 2)}
        y={geo.top}
        height={geo.bottom - geo.top}
      />
      {geo.levelY !== null && (
        <path className={styles.mddLevel} d={`M0 ${geo.levelY}H${geo.width}`} />
      )}
      {peak && (
        <circle className={styles.mddPeak} cx={peak.x} cy={peak.y} r={5}>
          <title>{text.peak}</title>
        </circle>
      )}
      {trough && (
        <circle className={styles.mddTrough} cx={trough.x} cy={trough.y} r={5}>
          <title>{text.trough}</title>
        </circle>
      )}
    </g>
  );
}
