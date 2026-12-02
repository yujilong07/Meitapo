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
    font-size: 12.5px;
    line-height: 1.55;
    background: var(--code-bg);
    white-space: pre;
  }

  span {
    display: block;
    padding: 0 6px;
    margin: 0 -6px;
  }

  .add {
    background: color-mix(in srgb, var(--ok) 13%, transparent);
  }

  .del {
    background: color-mix(in srgb, var(--err) 12%, transparent);
  }

  .hunk {
    color: var(--accent-text);
    opacity: 0.8;
  }
</style>
