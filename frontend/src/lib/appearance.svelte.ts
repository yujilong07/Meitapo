// How the interface looks: kept on this computer (localStorage), never sent to the core.
// Applied as attributes on <html>, which app.css turns into colours and sizes.

export type Theme = "system" | "dark" | "light";
export type Accent = "acid" | "cyan" | "magenta" | "amber" | "white";
export type Density = "normal" | "compact";
export type Language = "system" | "uk" | "en";

export interface Appearance {
  theme: Theme;
  accent: Accent;
  density: Density;
  size: number; // the interface text size in px; everything scales with it
  language: Language;
}

export const ACCENTS: Accent[] = ["acid", "cyan", "magenta", "amber", "white"];
export const SIZES = [12, 13, 14, 15];
export const BASE_SIZE = 13; // the size the interface is drawn for

const KEY = "meitapo.appearance";
export const DEFAULT_LOOK: Appearance = { theme: "system", accent: "acid", density: "normal", size: BASE_SIZE, language: "system" };

function pick<T>(value: unknown, allowed: readonly T[], fallback: T): T {
  return allowed.includes(value as T) ? (value as T) : fallback;
}

/** The saved appearance; anything missing or unknown (an older or damaged entry) is the default. */
export function loadAppearance(): Appearance {
  let saved: Record<string, unknown> = {};
  try {
    saved = JSON.parse(localStorage.getItem(KEY) ?? "{}") ?? {};
  } catch {
    saved = {};
  }
  return {
    theme: pick(saved.theme, ["system", "dark", "light"] as const, DEFAULT_LOOK.theme),
    accent: pick(saved.accent, ACCENTS, DEFAULT_LOOK.accent),
    density: pick(saved.density, ["normal", "compact"] as const, DEFAULT_LOOK.density),
    size: pick(saved.size, SIZES, DEFAULT_LOOK.size),
    language: pick(saved.language, ["system", "uk", "en"] as const, DEFAULT_LOOK.language),
  };
}

export const look: Appearance = $state(loadAppearance());

const systemLight = window.matchMedia("(prefers-color-scheme: light)");

export function applyAppearance(): void {
  const root = document.documentElement;
  const light = look.theme === "light" || (look.theme === "system" && systemLight.matches);
  root.dataset.theme = light ? "light" : "dark";
  root.dataset.accent = look.accent;
  root.dataset.density = look.density;
  root.style.setProperty("--zoom", String(look.size / BASE_SIZE));
}

// "As the system" follows the system when it switches between light and dark.
systemLight.addEventListener("change", applyAppearance);

/** Change one setting: applied at once and kept for the next launch. */
export function setLook<K extends keyof Appearance>(key: K, value: Appearance[K]): void {
  look[key] = value;
  localStorage.setItem(KEY, JSON.stringify(look));
  applyAppearance();
}

export function savedLanguage(): Language {
  return loadAppearance().language;
}
