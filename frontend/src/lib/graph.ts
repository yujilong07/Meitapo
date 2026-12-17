// The lines and dots of a history graph. The core says which lane each commit and line is in
// (meitapo/history.py); here it becomes pixels: one row a commit, one column a lane.

import type { GitHistory } from "./types";

export const ROW = 34;
export const LANE = 16;
const LEFT = 12;
const COLORS = ["--accent", "--purple", "--orange", "--green", "--red", "--secondary"];

export const laneColor = (lane: number) => `var(${COLORS[lane % COLORS.length]})`;
export const x = (lane: number) => LEFT + lane * LANE;
export const y = (row: number) => row * ROW + ROW / 2;
export const graphWidth = (lanes: number) => (lanes ? x(lanes - 1) + LEFT : 0);

export interface Line {
  d: string;
  color: string;
}

/** A smooth step from one lane to another between two heights. */
const bend = (x1: number, y1: number, x2: number, y2: number) => `C ${x1} ${(y1 + y2) / 2}, ${x2} ${(y1 + y2) / 2}, ${x2} ${y2}`;

/** The lines of the graph; `top` rows stand above the first commit (the uncommitted changes' row). */
export function lines(history: GitHistory, top: number): Line[] {
  const rows = history.commits.length + top;
  return history.edges.map((edge) => {
    const child = edge.child + top;
    const from = x(history.commits[edge.child].lane);
    const via = x(edge.lane);
    const color = laneColor(edge.lane);
    if (edge.parent === null) {
      // goes on below what is listed
      const down = from === via ? "" : bend(from, y(child), via, y(child + 1));
      return { d: `M ${from} ${y(child)} ${down} L ${via} ${rows * ROW}`, color };
    }
    const parent = edge.parent + top;
    const to = x(history.commits[edge.parent].lane);
    if (parent === child + 1) return { d: `M ${from} ${y(child)} ${bend(from, y(child), to, y(parent))}`, color };
    let d = `M ${from} ${y(child)} `;
    if (from !== via) d += `${bend(from, y(child), via, y(child + 1))} `;
    if (via === to) d += `L ${to} ${y(parent)}`;
    else d += `L ${via} ${y(parent - 1)} ${bend(via, y(parent - 1), to, y(parent))}`;
    return { d, color };
  });
}
