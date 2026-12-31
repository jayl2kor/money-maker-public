import styles from "./components.module.css";
import { DIRECTION_GLYPH, DIRECTION_TEXT, type Direction } from "./direction";

export function DirectionMark({ direction }: { readonly direction: Direction }) {
  return (
    <>
      <span aria-hidden="true">{DIRECTION_GLYPH[direction]}</span>
      <span className={styles.srOnly}>{DIRECTION_TEXT[direction]}</span>
    </>
  );
}
