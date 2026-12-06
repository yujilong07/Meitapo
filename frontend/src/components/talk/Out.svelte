<!-- Output, file text or a diff under a row: six lines always visible, the rest one click
     away. A command's output shows its end (errors are there); a file and a diff their
     start. -->
<script lang="ts">
  import { t, tn } from "../../lib/i18n";

  let {
    text,
    kind = "text",
    end = false,
    open = false,
  }: {
    text: string;
    kind?: "text" | "diff";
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
  const tone = (line: string) =>
    kind !== "diff" ? "" : line.startsWith("@@") ? "n" : line.startsWith("+") ? "a" : line.startsWith("-") ? "r" : "";
</script>

{#if text.trim()}
  <pre class="ao" class:full>{#each shown as line, i (i)}<span class={tone(line)}>{line}
</span>{/each}</pre>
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

  .a {
    color: var(--green);
  }

  .r {
    color: var(--red);
  }

  .n {
    color: var(--tertiary);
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
