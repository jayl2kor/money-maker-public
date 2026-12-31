export type Direction = "up" | "down" | "flat";

export const DIRECTION_COLOR: Record<Direction, string> = {
  up: "var(--value-positive)",
  down: "var(--value-negative)",
  flat: "var(--text-secondary)",
};

export const DIRECTION_GLYPH: Record<Direction, string> = { up: "▲", down: "▼", flat: "–" };
export const DIRECTION_TEXT: Record<Direction, string> = { up: "상승", down: "하락", flat: "보합" };
