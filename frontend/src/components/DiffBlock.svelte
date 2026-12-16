<!-- A diff: the lines with their numbers on both sides, coloured as the file's language, the words that changed
     marked; in one column, or the old beside the new. Numbers are not part of the text, so a copy is clean. -->
<script lang="ts">
  import { paired, readDiff, type Line } from "../lib/diff";

  let {
    diff,
    path = "",
    split = false,
    wrap = false,
    maxHeight = 360,
    rows = Infinity, // lines drawn; the rest is left out
    focusLine = null,
  }: {
    diff: string;
    path?: string;
    split?: boolean;
    wrap?: boolean;
    maxHeight?: number | null;
    rows?: number;
    focusLine?: number | null;
  } = $props();

  const SIGN = { add: "+", del: "-", ctx: " " };
  type Row = { header: string } | { line: Line } | { left: Line | null; right: Line | null };

  let code: HTMLElement | undefined = $state();
  const parsed = $derived(readDiff(diff, path));
  const digits = $derived(
    parsed.reduce((most, h) => h.lines.reduce((m, l) => Math.max(m, String(Math.max(l.old ?? 0, l.new ?? 0)).length), most), 1),
  );
  const shown = $derived.by(() => {
    const all: Row[] = [];
    for (const hunk of parsed) {
      if (hunk.header) all.push({ header: hunk.header });
      for (const row of split ? paired(hunk.lines) : hunk.lines.map((line) => ({ line }))) all.push(row);
    }
    return rows === Infinity ? all : all.slice(0, rows);
  });
  const number = (n: number | null) => String(n ?? "").padStart(digits);

  // The line to show: only a line of the new file has a number, so a header, a removed
  // line or a diff without headers never matches a missing line (null === null).
  $effect(() => {
    if (focusLine == null) return;
    code?.querySelector('[data-focus-line="true"]')?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
</script>

{#snippet half(line: Line | null, side: "old" | "new")}{#if line}<span class="line {line.kind}" data-nums={number(line[side])} data-focus-line={side === "new" && focusLine != null && line.new === focusLine ? "true" : undefined}>{SIGN[line.kind]}{@html line.html}{"\n"}</span>{:else}<span class="line none">{"\n"}</span>{/if}{/snippet}

<pre bind:this={code} class="diff" class:wrap class:split style:--nums="{split ? digits : 2 * digits + 1}ch" style:max-height={maxHeight ? `${maxHeight}px` : null}>{#each shown as row}{#if "header" in row}<span class="line hunk">{row.header + "\n"}</span>{:else if "line" in row}{@const focus = focusLine != null && row.line.new === focusLine}<span class="line {row.line.kind}" class:focus data-focus-line={focus ? "true" : undefined} data-nums="{number(row.line.old)} {number(row.line.new)}">{SIGN[row.line.kind]}{@html row.line.html}{"\n"}</span>{:else}<span class="pair">{@render half(row.left, "old")}{@render half(row.right, "new")}</span>{/if}{/each}</pre>

<style>
  pre {
    margin: 0;
    padding: 8px 0;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.6;
    border-radius: var(--r-m);
    background: var(--code);
    border: 1px solid var(--separator);
    white-space: pre;
  }

  .line {
    display: block;
    position: relative;
    box-sizing: border-box;
    width: max-content;
    min-width: 100%;
    padding: 0 12px 0 calc(var(--nums) + 20px);
    color: var(--label);
  }

  .line::before {
    position: absolute;
    left: 10px;
    color: var(--tertiary);
    content: attr(data-nums);
    white-space: pre;
    user-select: none;
    -webkit-user-select: none;
  }

  .wrap .line,
  .split .line {
    width: auto;
    min-width: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .pair {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  }

  .pair > .line + .line {
    border-left: 1px solid var(--separator);
  }

  .add {
    background: var(--green-soft);
  }

  .del {
    background: var(--red-soft);
  }

  .none {
    background: color-mix(in srgb, var(--label) 3%, transparent);
  }

  .hunk {
    padding-left: 10px;
    color: var(--tertiary);
  }

  .line :global(mark) {
    border-radius: 2px;
    color: inherit;
  }

  .add :global(mark) {
    background: color-mix(in srgb, var(--green) 30%, transparent);
  }

  .del :global(mark) {
    background: color-mix(in srgb, var(--red) 28%, transparent);
  }

  .focus {
    background: var(--accent-soft);
    box-shadow: inset 2px 0 0 var(--accent);
  }
</style>
