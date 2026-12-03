<script lang="ts">
  let { diff, maxHeight = 360 }: { diff: string; maxHeight?: number } = $props();

  const lines = $derived(
    diff
      .split("\n")
      .filter((line) => line && !line.startsWith("---") && !line.startsWith("+++"))
      .map((line) => ({
        text: line,
        kind: line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx",
      })),
  );
</script>

<pre style:max-height={`${maxHeight}px`}>{#each lines as line}<span class={line.kind}>{line.text}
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
</style>
