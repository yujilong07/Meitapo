<!-- A sheet: a card that drops in over a dimmed window, for a short form or a question.
     Escape or a click on the dimmed window closes it; the first field gets the focus. -->
<script lang="ts">
  import type { Snippet } from "svelte";
  import { fade, pop } from "../../lib/motion";

  let { title, text, wide = false, onclose, children }: { title: string; text?: string; wide?: boolean; onclose: () => void; children: Snippet } =
    $props();

  function focusFirst(node: HTMLElement) {
    const field = node.querySelector<HTMLElement>("textarea, input:not([disabled]), select");
    setTimeout(() => field?.focus(), 60);
  }
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && onclose()} />

<div class="scrim" role="presentation" onclick={onclose} transition:fade></div>
<div class="sheet" class:wide role="dialog" aria-modal="true" aria-label={title} use:focusFirst transition:pop={{ y: -14 }}>
  <h3>{title}</h3>
  {#if text}<p class="lead">{text}</p>{/if}
  {@render children()}
</div>

<style>
  .scrim {
    position: fixed;
    inset: 0;
    z-index: 30;
    background: var(--scrim);
  }

  .sheet {
    position: fixed;
    top: 56px;
    left: 50%;
    z-index: 31;
    width: 580px;
    max-width: calc(100vw - 40px);
    max-height: calc(100vh - 100px);
    margin-left: max(-290px, calc(-50vw + 20px));
    overflow: auto;
    padding: 20px 22px 18px;
    border-radius: var(--r-l);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
  }

  .sheet.wide {
    width: 680px;
    margin-left: max(-340px, calc(-50vw + 20px));
  }

  h3 {
    margin: 0;
    font-size: 16px;
    font-weight: 650;
  }

  .lead {
    margin: 4px 0 0;
    color: var(--secondary);
    font-size: 12.5px;
    line-height: 1.5;
  }

  /* the parts of a form inside a sheet */
  .sheet :global(.lbl) {
    display: block;
    margin: 14px 0 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
  }

  .sheet :global(.lbl small) {
    font-weight: 400;
    color: var(--tertiary);
  }

  .sheet :global(.footer) {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 16px;
  }

  .sheet :global(.footer .sp) {
    flex: 1;
  }

  .sheet :global(.err) {
    margin-top: 6px;
    color: var(--red);
    font-size: 12px;
    line-height: 1.45;
  }

  .sheet :global(.note) {
    margin: 10px 0 0;
    color: var(--tertiary);
    font-size: 12px;
    line-height: 1.45;
  }
</style>
