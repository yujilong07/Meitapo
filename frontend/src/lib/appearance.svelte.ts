// How the interface looks. Saved by the core in settings.json, never by the window: the
// native window runs in private mode on a new port each launch, so it has no storage of
// its own. The core serves the page with the saved appearance in a meta tag, read here
// before the first paint; changes go back to the core.

import { api } from "./api";

export type Theme = "system" | "dark" | "light";
export type Accent = "blue" | "teal" | "purple" | "pink" | "graphite";
export type Density = "normal" | "compact";
export type Language = "system" | "uk" | "en";
export type Detail = "full" | "brief";
export type DiffView = "unified" | "split";

export interface Appearance {
  theme: Theme;
  accent: Accent;
  density: Density;
  size: number; // the interface text size in px; everything scales with it
  language: Language;
  reduce_motion: boolean; // no animations; the system's own setting does the same
  detail: Detail; // the timeline: each action with its details, or one row each (opened by a click)
  sidebar_width: number; // px: the edge between the sidebar and the task list (PANES)
  list_width: number; // px: the edge between the task list and the work pane (PANES)
  diff_view: DiffView; // a diff read on the whole window: one column, or the old beside the new
}

/** The widths the edges between the panes can take, and where they start. */
export const PANES = {
  sidebar: { min: 180, max: 320, fallback: 236 },
  list: { min: 260, max: 560, fallback: 336 },
} as const;

export const ACCENTS: Accent[] = ["blue", "teal", "purple", "pink", "graphite"];
export const SIZES = [12, 13, 14, 15, 16];
export const BASE_SIZE = 13; // the size the interface is drawn for

export const DEFAULT_LOOK: Appearance = {
  theme: "system",
  accent: "blue",
  density: "normal",
  size: BASE_SIZE,
  language: "system",
  reduce_motion: false,
  detail: "full",
  sidebar_width: PANES.sidebar.fallback,
  list_width: PANES.list.fallback,
  diff_view: "unified",
};

/** A width kept as a whole number in its range; anything else is the default. */
function inRange(value: unknown, pane: { min: number; max: number; fallback: number }): number {
  return typeof value === "number" && Number.isInteger(value) && value >= pane.min && value <= pane.max ? value : pane.fallback;
}

function pick<T>(value: unknown, allowed: readonly T[], fallback: T): T {
  return allowed.includes(value as T) ? (value as T) : fallback;
}

/** The appearance the page was served with; anything missing or unknown is the default. */
function loadAppearance(): Appearance {
  let saved: Record<string, unknown> = {};
  try {
    saved = JSON.parse(document.querySelector<HTMLMetaElement>('meta[name="meitapo-appearance"]')?.content ?? "{}") ?? {};
  } catch {
    saved = {};
  }
  return {
    theme: pick(saved.theme, ["system", "dark", "light"] as const, DEFAULT_LOOK.theme),
    accent: pick(saved.accent, ACCENTS, DEFAULT_LOOK.accent),
    density: pick(saved.density, ["normal", "compact"] as const, DEFAULT_LOOK.density),
    size: pick(saved.size, SIZES, DEFAULT_LOOK.size),
    language: pick(saved.language, ["system", "uk", "en"] as const, DEFAULT_LOOK.language),
    reduce_motion: saved.reduce_motion === true,
    detail: pick(saved.detail, ["full", "brief"] as const, DEFAULT_LOOK.detail),
    sidebar_width: inRange(saved.sidebar_width, PANES.sidebar),
    list_width: inRange(saved.list_width, PANES.list),
    diff_view: pick(saved.diff_view, ["unified", "split"] as const, DEFAULT_LOOK.diff_view),
  };
}

export const look: Appearance = $state(loadAppearance());

const systemLight = window.matchMedia("(prefers-color-scheme: light)");

/** How many of the window's pixels one pixel of the interface takes: the size setting scales the whole page (CSS
 * zoom on the root). The browser gives rectangles, pointer positions and the window's width in the window's
 * pixels, while what CSS is told (left, top, widths) is in the interface's own, so divide by this what came from
 * the window before using it. */
export function uiScale(): number {
  return look.size / BASE_SIZE;
}

export function applyAppearance(): void {
  const root = document.documentElement;
  const light = look.theme === "light" || (look.theme === "system" && systemLight.matches);
  root.dataset.theme = light ? "light" : "dark";
  root.dataset.accent = look.accent;
  root.dataset.density = look.density;
  root.dataset.motion = look.reduce_motion ? "reduce" : "system";
  root.style.setProperty("--zoom", String(uiScale()));
}

// "As the system" follows the system when it switches between light and dark.
systemLight.addEventListener("change", applyAppearance);

/** A pane's width while the edge is dragged: shown at once; the core keeps it when the drag ends
 * (setLook). */
export function movePane(key: "sidebar_width" | "list_width", value: number): void {
  look[key] = value;
}

/** Change one setting: applied at once, then kept by the core for the next launch. */
export async function setLook<K extends keyof Appearance>(key: K, value: Appearance[K]): Promise<void> {
  look[key] = value;
  applyAppearance();
  await api("/settings", { method: "PATCH", body: JSON.stringify({ appearance: { ...look } }) });
}

export function savedLanguage(): Language {
  return look.language;
}
