<!-- Output, file text or a diff under a row: six lines always visible, the rest one click
     away. A command's output shows its end (errors are there); a file and a diff their
     start. -->
<script lang="ts">
  import { t, tn } from "../../lib/i18n";
  import DiffBlock from "../DiffBlock.svelte";

  let {
    text,
    kind = "text",
    end = false,
    open = false,
    path = "",
  }: {
    text: string;
    kind?: "text" | "diff";
    path?: string; // the file a diff is of, for its colours
    end?: boolean; // show the last lines when folded
    open?: boolean; // shown whole from the start (a request the user decides on)
  } = $props();

  const LINES = 6;
  const CHARS = 700; // a long line folds too (facts, a page's text)
  // svelte-ignore state_referenced_locally
  let full = $state(open);

  const all = $derived(text.replace(/\n+$/, "").split("\n"));
  const folds = $derived(all.length > LINES || text.length > CHARS);
  const shown = $derived.by(() => {
    if (full || !folds) return all;
    const lines = end ? all.slice(-LINES) : all.slice(0, LINES);
    const joined = lines.join("\n");
    if (joined.length <= CHARS) return lines;
    return (end ? "…" + joined.slice(-CHARS) : joined.slice(0, CHARS) + "…").split("\n");
  });
</script>

{#if text.trim()}
  {#if kind === "diff"}
    <div class="ad"><DiffBlock diff={text} {path} wrap maxHeight={full ? 480 : null} rows={full || !folds ? Infinity : LINES} /></div>
  {:else}
    <pre class="ao" class:full>{#each shown as line, i (i)}<span>{line}
</span>{/each}</pre>
  {/if}
  {#if folds}
    <button class="more" onclick={() => (full = !full)}>{full ? t("act.less") : all.length > 1 ? tn("act.more", all.length) : t("act.more.text")}</button>
  {/if}
{/if}

<style>
  .ao {
    margin: 6px 0 0;
    padding: 8px 11px;
    border-radius: 8px;
    border: 1px solid var(--separator);
    background: var(--code);
    font: 12px/1.6 var(--mono);
    color: var(--secondary);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .ao.full {
    max-height: 480px;
    overflow: auto;
  }

  .ad {
    margin: 6px 0 0;
  }

  .more {
    margin-top: 3px;
    padding: 2px 0;
    font-size: 12px;
    color: var(--accent);
  }

  .more:hover {
    text-decoration: underline;
  }
</style>
