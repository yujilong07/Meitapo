<!-- The edge between two panes. Dragged with the pointer; moved with the arrow keys (with Shift
     by more), Home and End take the smallest and the largest width; a double click gives the
     pane its usual width back. The width is shown while it changes and kept once it is final. -->
<script lang="ts">
  import { uiScale } from "../../lib/appearance.svelte";

  let {
    value,
    min,
    max,
    fallback,
    at,
    label,
    onmove,
    onend,
  }: {
    value: number;
    min: number;
    max: number;
    fallback: number;
    at: string; // where the edge is, as a CSS length
    label: string;
    onmove: (value: number) => void; // while it changes: shown at once
    onend: (value: number) => void; // once final: kept by the core
  } = $props();

  let drag = $state<{ x: number; start: number; moved: boolean } | null>(null);

  const clamp = (width: number) => Math.round(Math.min(max, Math.max(min, width)));

  function down(event: PointerEvent) {
    if (event.button !== 0) return;
    event.preventDefault(); // no text is selected while the edge is dragged
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    drag = { x: event.clientX, start: value, moved: false };
  }

  function move(event: PointerEvent) {
    if (!drag) return;
    const next = clamp(drag.start + (event.clientX - drag.x) / uiScale()); // the pointer's way is in window pixels
    if (next === value) return;
    drag.moved = true;
    onmove(next);
  }

  function up() {
    if (drag?.moved) onend(value);
    drag = null;
  }

  function key(event: KeyboardEvent) {
    const step = event.shiftKey ? 32 : 8;
    const next =
      event.key === "ArrowLeft" ? value - step
      : event.key === "ArrowRight" ? value + step
      : event.key === "Home" ? min
      : event.key === "End" ? max
      : null;
    if (next === null) return;
    event.preventDefault();
    onmove(clamp(next));
    onend(clamp(next));
  }

  function reset() {
    onmove(clamp(fallback));
    onend(clamp(fallback));
  }
</script>

<!-- A focusable separator is the window splitter of the ARIA authoring practices: a widget, not
     a decoration, so it takes keys and a tab stop. -->
<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
<div
  class="split"
  class:on={!!drag}
  style:left={at}
  role="separator"
  aria-orientation="vertical"
  aria-label={label}
  aria-valuemin={min}
  aria-valuemax={max}
  aria-valuenow={value}
  tabindex="0"
  onpointerdown={down}
  onpointermove={move}
  onpointerup={up}
  onpointercancel={up}
  ondblclick={reset}
  onkeydown={key}
></div>

<style>
  .split {
    position: absolute;
    top: 0;
    bottom: 0;
    z-index: 4;
    width: 10px;
    margin-left: -5px;
    cursor: col-resize;
    touch-action: none;
    outline: none;
  }

  /* the line the edge shows: thin, and accented while it is hovered, dragged or focused */
  .split::before {
    content: "";
    position: absolute;
    top: 0;
    bottom: 0;
    left: 4.5px;
    width: 1px;
    background: transparent;
    transition:
      background-color var(--t) var(--ease),
      left var(--t) var(--ease),
      width var(--t) var(--ease);
  }

  .split:hover::before,
  .split.on::before,
  .split:focus-visible::before {
    left: 4px;
    width: 2px;
    background: var(--accent);
  }
</style>
