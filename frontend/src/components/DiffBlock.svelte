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

  // The line to show: only a line of the new file has a number, so a header, a removed
  // line or a diff without headers never matches a missing line (null === null).
  $effect(() => {
    if (focusLine == null) return;
    code?.querySelector('[data-focus-line="true"]')?.scrollIntoView({ behavior: "smooth", block: "center" });
  });
</script>

<pre bind:this={code} style:max-height={`${maxHeight}px`}>{#each lines as line}{@const focus = focusLine != null && line.number === focusLine}<span class={line.kind} class:focus data-focus-line={focus ? "true" : undefined}>{line.text}
</span>{/each}</pre>

<style>
  /* a diff as the timeline shows one: added lines green, removed red, on the code colour */
  pre {
    margin: 0;
    padding: 8px 12px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.6;
    border-radius: var(--r-m);
    background: var(--code);
    border: 1px solid var(--separator);
    white-space: pre;
  }

  span {
    display: block;
    padding: 0 12px;
    margin: 0 -12px;
    color: var(--label);
  }

  .add {
    color: var(--green);
    background: var(--green-soft);
  }

  .del {
    color: var(--red);
    background: var(--red-soft);
  }

  .hunk {
    color: var(--tertiary);
  }

  .focus {
    background: var(--accent-soft);
    box-shadow: inset 2px 0 0 var(--accent);
  }
</style>
