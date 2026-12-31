import { type ReactNode, useId } from "react";
import styles from "./components.module.css";
import { DIRECTION_COLOR, type Direction } from "./direction";
import { DirectionMark } from "./direction-mark";

type Props = {
  readonly label: string;

  readonly value: ReactNode;
  readonly sub?: ReactNode;
  readonly direction?: Direction;
};

export function MetricTile({ label, value, sub, direction }: Props) {
  const id = useId();
  return (
    // biome-ignore lint/a11y/useSemanticElements: a fieldset is a form control group; this is a read-only labelled group.
    <div className={styles.tile} role="group" aria-labelledby={id}>
      <div id={id} className={styles.tileLabel}>
        {label}
      </div>
      {}
      <div
        className={styles.tileValue}
        style={direction ? { color: DIRECTION_COLOR[direction] } : undefined}
      >
        {direction ? <DirectionMark direction={direction} /> : null} {value}
      </div>
      {sub ? <div className={styles.tileSub}>{sub}</div> : null}
    </div>
  );
}
