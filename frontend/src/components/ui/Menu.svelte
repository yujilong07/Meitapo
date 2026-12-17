<!-- A menu under the button that opened it: actions with icons, a line between groups, the
     destructive one in red. Closes on a choice, a click elsewhere or Escape. -->
<script lang="ts" module>
  import type { Component } from "svelte";

  export type MenuItem = { icon: Component; label: string; run: () => void; danger?: boolean } | "-";
</script>

<script lang="ts">
  import { uiScale } from "../../lib/appearance.svelte";
  import { pop } from "../../lib/motion";

  let { anchor, items, onclose }: { anchor: HTMLElement; items: MenuItem[]; onclose: () => void } = $props();

  // placed once, where the button was when the menu opened; the rectangle and the window's width are in
  // the window's pixels, the menu's place is in the interface's (uiScale)
  // svelte-ignore state_referenced_locally
  const rect = anchor.getBoundingClientRect();
  const scale = uiScale();
  const left = Math.max(8, Math.min(rect.left / scale, innerWidth / scale - 262));
  const top = rect.bottom / scale + 6;

  function choose(item: Exclude<MenuItem, "-">) {
    onclose();
    item.run();
  }

  function outside(event: MouseEvent) {
    if (!(event.target instanceof Node) || anchor.contains(event.target)) return;
    if (!(event.target as Element).closest?.(".menu")) onclose();
  }
</script>

<svelte:window onmousedown={outside} onkeydown={(e) => e.key === "Escape" && onclose()} onblur={onclose} />

<div class="menu" role="menu" style:left="{left}px" style:top="{top}px" transition:pop={{ y: -6, scale: 0.98, duration: 260 }}>
  {#each items as item, i (i)}
    {#if item === "-"}
      <hr />
    {:else}
      {@const Icon = item.icon}
      <button role="menuitem" class:danger={item.danger} onclick={() => choose(item)}><Icon size={16} />{item.label}</button>
    {/if}
  {/each}
</div>

<style>
  .menu {
    position: fixed;
    z-index: 35;
    width: 250px;
    padding: 5px;
    border-radius: var(--r-l);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
    transform-origin: top left;
  }

  button {
    display: flex;
    align-items: center;
    gap: 9px;
    width: 100%;
    height: 30px;
    padding: 0 9px;
    border-radius: 6px;
    font-size: 13px;
    text-align: left;
  }

  button:hover,
  button:focus-visible {
    background: var(--accent);
    color: var(--on-accent);
    outline: none;
  }

  button.danger {
    color: var(--red);
  }

  button.danger:hover,
  button.danger:focus-visible {
    background: var(--red);
    color: #fff;
  }

  hr {
    margin: 4px 6px;
    border: 0;
    border-top: 1px solid var(--separator);
  }
</style>
