// Transitions for what appears over the window (sheets, menus, the palette, the settings):
// opacity and transform only, one soft curve, nothing when motion is reduced. Svelte removes
// the element when its transition ends, so no animated layer stays behind (WebKitGTK).

import { quintOut } from "svelte/easing";
import type { TransitionConfig } from "svelte/transition";

/** Motion is reduced in the settings or by the system. */
export function still(): boolean {
  return document.documentElement.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
}

/** Rise or drop a little, grow from slightly smaller, and fade. */
export function pop(_node: Element, { y = -10, scale = 0.97, duration = 320 }: { y?: number; scale?: number; duration?: number } = {}): TransitionConfig {
  return {
    duration: still() ? 0 : duration,
    easing: quintOut,
    css: (t, u) => `opacity: ${Math.min(1, t * 1.6)}; transform: translateY(${u * y}px) scale(${scale + (1 - scale) * t})`,
  };
}

/** Fade only (the scrim behind a sheet). */
export function fade(_node: Element, { duration = 220 }: { duration?: number } = {}): TransitionConfig {
  return { duration: still() ? 0 : duration, css: (t) => `opacity: ${t}` };
}
