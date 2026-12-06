<script lang="ts">
  import { hunks } from "../lib/format";

  let { diff, maxHeight = 360, focusLine = null }: { diff: string; maxHeight?: number; focusLine?: number | null } = $props();

  let code: HTMLElement | undefined = $state();
  const lines = $derived.by(() => {
    let newLine: number | null = null;
    return hunks(diff)
      .split("\n")
      .filter(Boolean)
      .map((line) => {
        if (line.startsWith("@@")) {
          const start = line.match(/\+(\d+)(?:,\d+)?\s+@@/);
          newLine = start ? Number(start[1]) : null;
          return { text: line, number: null, kind: "hunk" };
        }
        const kind = line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx";
        const number = newLine !== null && kind !== "del" ? newLine : null;
        if (newLine !== null && kind !== "del") newLine += 1;
        return { text: line, number, kind };
      });
  });

  $effect(() => {
    if (focusLine == null) return;
    code?.querySelector('[data-focus-line="true"]')?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
</script>

<pre bind:this={code} style:max-height={`${maxHeight}px`}>{#each lines as line}<span class={line.kind} class:focus={line.number === focusLine} data-focus-line={line.number === focusLine ? "true" : undefined}>{line.text}
</span>{/each}</pre>

<style>
  pre {
    margin: 0;
    padding: 10px 12px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.6;
    background: var(--void);
    border: 1px solid var(--rule);
    white-space: pre;
  }

  span {
    display: block;
    padding: 0 12px;
    margin: 0 -12px;
    color: var(--dim);
  }

  .add {
    color: var(--text);
    background: color-mix(in srgb, var(--acid) 7%, transparent);
    box-shadow: inset 1px 0 0 var(--acid);
  }

  .del {
    background: color-mix(in srgb, var(--red) 7%, transparent);
    box-shadow: inset 1px 0 0 var(--red);
  }

  .hunk {
    color: var(--faint);
  }

  .focus {
    background: color-mix(in srgb, var(--accent) 18%, transparent);
    box-shadow: inset 2px 0 0 var(--accent);
  }
</style>
