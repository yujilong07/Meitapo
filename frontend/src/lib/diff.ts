// A unified diff as the window draws it: lines with their numbers on both sides, coloured as the file's
// language, the words that changed marked, and paired for the side-by-side view.

import { hunks } from "./format";
import { highlightLines, languageOf } from "./highlight";
import type { GitFile } from "./types";

export interface Line {
  kind: "add" | "del" | "ctx";
  old: number | null; // its number in the file as it was
  new: number | null; // and as it is now
  text: string; // without the sign
  html: string;
}

export interface Hunk {
  header: string; // "" for lines before any header
  lines: Line[];
}

export interface Pair {
  left: Line | null; // as it was
  right: Line | null;
}

/** Diff lines the history draws unasked: more of them hold up a weak machine's window. */
export const DRAW_LINES = 3000;

export const patchLines = (file: GitFile): number => (file.patch ? file.patch.split("\n").length : 0);

/** A file none of whose diff is given has no known count of lines. */
export const counted = (file: GitFile): boolean => !file.binary && !(file.omitted && !file.additions && !file.deletions);

export const FILE_MARK: Record<GitFile["status"], string> = { added: "A", modified: "M", deleted: "D", renamed: "R" };

const HEADER = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

export function readDiff(diff: string, path = ""): Hunk[] {
  const out: Hunk[] = [];
  let before: number | null = null;
  let after: number | null = null;
  for (const raw of hunks(diff).split("\n")) {
    if (!raw || raw.startsWith("\\")) continue; // "\ No newline at end of file"
    if (raw.startsWith("@@")) {
      const found = HEADER.exec(raw);
      before = found ? Number(found[1]) : null;
      after = found ? Number(found[2]) : null;
      out.push({ header: raw, lines: [] });
      continue;
    }
    const kind = raw.startsWith("+") ? "add" : raw.startsWith("-") ? "del" : "ctx";
    if (!out.length) out.push({ header: "", lines: [] });
    out[out.length - 1].lines.push({
      kind,
      old: kind === "add" || before === null ? null : before++,
      new: kind === "del" || after === null ? null : after++,
      text: raw.slice(1),
      html: "",
    });
  }
  const language = languageOf(path);
  for (const hunk of out) {
    colour(hunk.lines.filter((line) => line.kind !== "add"), language); // as it was
    colour(hunk.lines.filter((line) => line.kind !== "del"), language); // as it is: kept lines read this way
    for (const { left, right } of paired(hunk.lines)) if (left && right && left !== right) markChanges(left, right);
  }
  return out;
}

function colour(lines: Line[], language: string | null): void {
  const html = highlightLines(lines.map((line) => line.text), language);
  lines.forEach((line, i) => (line.html = html[i]));
}

/** Rows of the side-by-side view: a kept line on both sides, removed lines beside the ones added for them. */
export function paired(lines: Line[]): Pair[] {
  const rows: Pair[] = [];
  let removed: Line[] = [];
  let added: Line[] = [];
  const flush = () => {
    for (let i = 0; i < Math.max(removed.length, added.length); i++)
      rows.push({ left: removed[i] ?? null, right: added[i] ?? null });
    removed = [];
    added = [];
  };
  for (const line of lines) {
    if (line.kind === "del") {
      if (added.length) flush();
      removed.push(line);
    } else if (line.kind === "add") added.push(line);
    else {
      flush();
      rows.push({ left: line, right: line });
    }
  }
  flush();
  return rows;
}

// -- the words that changed ------------------------------------------------------------------------

type Range = [number, number]; // characters of a line's text

function markChanges(removed: Line, added: Line): void {
  const found = differences(removed.text, added.text);
  if (!found) return;
  removed.html = mark(removed.html, found[0]);
  added.html = mark(added.html, found[1]);
}

/** Where two lines differ, word by word; null when they share too little for marks to help. */
function differences(a: string, b: string): [Range[], Range[]] | null {
  const words = (text: string) => text.match(/[\p{L}\p{N}_]+|\s+|[^\p{L}\p{N}_\s]/gu) ?? [];
  const x = words(a);
  const y = words(b);
  if (x.length * y.length > 40_000) return null;
  // the longest run of words the two keep, in order
  const kept = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--)
    for (let j = y.length - 1; j >= 0; j--)
      kept[i][j] = x[i] === y[j] ? kept[i + 1][j + 1] + 1 : Math.max(kept[i + 1][j], kept[i][j + 1]);

  const left: Range[] = [];
  const right: Range[] = [];
  const add = (ranges: Range[], from: number, to: number) => {
    const last = ranges[ranges.length - 1];
    if (last && from <= last[1]) last[1] = to;
    else ranges.push([from, to]);
  };
  let i = 0;
  let j = 0;
  let atX = 0;
  let atY = 0;
  let shared = 0;
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) {
      if (x[i].trim()) shared += x[i].length;
      atX += x[i++].length;
      atY += y[j++].length;
    } else if (j >= y.length || (i < x.length && kept[i + 1][j] >= kept[i][j + 1])) {
      add(left, atX, atX + x[i].length);
      atX += x[i++].length;
    } else {
      add(right, atY, atY + y[j].length);
      atY += y[j++].length;
    }
  }
  // half of the shorter line kept, and a fair part of the longer: else it is another line, not a change of one
  const length = (text: string) => text.replace(/\s/g, "").length;
  const one = length(a);
  const other = length(b);
  return shared >= 0.5 * Math.min(one, other) && shared >= 0.25 * Math.max(one, other) ? [left, right] : null;
}

/** <mark> around the characters in `ranges`, in highlighted HTML: a tag met inside one closes and reopens it,
 * an entity counts as the one character it stands for. */
function mark(html: string, ranges: Range[]): string {
  let out = "";
  let at = 0;
  let next = 0;
  let inside = false;
  for (const part of html.match(/<[^>]*>|&[^;]+;|[^<&]/g) ?? []) {
    if (part.startsWith("<")) {
      out += inside ? `</mark>${part}<mark>` : part;
      continue;
    }
    if (!inside && next < ranges.length && at >= ranges[next][0]) {
      out += "<mark>";
      inside = true;
    }
    out += part;
    at += 1;
    if (inside && at >= ranges[next][1]) {
      out += "</mark>";
      inside = false;
      next += 1;
    }
  }
  return inside ? `${out}</mark>` : out;
}
