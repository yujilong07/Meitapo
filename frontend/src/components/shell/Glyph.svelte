<!-- The mark of a task's state in a row: what waits for the user (orange), what runs
     (spinning), queued, finished well, failed, an honest report, a review, a plain chat.
     The shapes are drawn here (no text), coloured by --c and --m from the row. -->
<script lang="ts">
  import type { Glyph } from "../../lib/nav.svelte";

  let { kind }: { kind: Glyph } = $props();
</script>

<span class="st {kind}" aria-hidden="true">
  <svg viewBox="0 0 16 16">
    {#if kind === "waiting"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <path d="M8 4.5v4.2" stroke="var(--m)" stroke-width="1.7" stroke-linecap="round" />
      <circle cx="8" cy="11.2" r=".95" fill="var(--m)" />
    {:else if kind === "asked"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <path d="M6.2 6.3a1.9 1.9 0 0 1 3.6.6c0 1.2-1.8 1.5-1.8 2.4" fill="none" stroke="var(--m)" stroke-width="1.5" stroke-linecap="round" />
      <circle cx="8" cy="11.6" r=".9" fill="var(--m)" />
    {:else if kind === "working"}
      <circle cx="8" cy="8" r="6.2" fill="none" stroke="var(--c)" stroke-opacity=".25" stroke-width="1.8" />
      <path d="M8 1.8a6.2 6.2 0 0 1 6.2 6.2" fill="none" stroke="var(--c)" stroke-width="1.8" stroke-linecap="round" />
    {:else if kind === "queued"}
      <circle cx="8" cy="8" r="6.2" fill="none" stroke="var(--c)" stroke-width="1.4" />
    {:else if kind === "new"}
      <circle cx="8" cy="8" r="6.2" fill="none" stroke="var(--c)" stroke-width="1.4" stroke-dasharray="2.4 2.2" />
    {:else if kind === "done"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <path d="m5 8.2 2 2 4-4.2" fill="none" stroke="var(--m)" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" />
    {:else if kind === "failed"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <path d="m5.6 5.6 4.8 4.8m0-4.8-4.8 4.8" stroke="var(--m)" stroke-width="1.6" stroke-linecap="round" />
    {:else if kind === "reported"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <path d="M5 8h6" stroke="var(--m)" stroke-width="1.7" stroke-linecap="round" />
    {:else if kind === "review"}
      <circle cx="8" cy="8" r="7" fill="var(--c)" />
      <circle cx="7.4" cy="7.4" r="2.3" fill="none" stroke="var(--m)" stroke-width="1.4" />
      <path d="m9.1 9.1 2 2" stroke="var(--m)" stroke-width="1.5" stroke-linecap="round" />
    {:else}
      <path d="M13.5 9.5a1.2 1.2 0 0 1-1.2 1.2H5.5L3 13.2V3.7a1.2 1.2 0 0 1 1.2-1.2h8.1a1.2 1.2 0 0 1 1.2 1.2z" fill="none" stroke="var(--c)" stroke-width="1.4" stroke-linejoin="round" />
    {/if}
  </svg>
</span>

<style>
  .st {
    --m: #fff;
    width: 16px;
    height: 16px;
    display: grid;
    place-items: center;
    flex: none;
  }

  svg {
    width: 16px;
    height: 16px;
  }

  .waiting,
  .asked,
  .reported {
    --c: var(--orange);
  }

  .working {
    --c: var(--accent);
  }

  .working svg {
    animation: spin 1s linear infinite;
  }

  .queued,
  .new,
  .chat {
    --c: var(--tertiary);
  }

  .done {
    --c: var(--green);
  }

  .failed {
    --c: var(--red);
  }

  .review {
    --c: var(--purple);
  }

  /* on the selected row (accent background) every mark is white */
  :global(.sel) > .st {
    --c: var(--on-accent);
    --m: var(--accent);
  }
</style>
