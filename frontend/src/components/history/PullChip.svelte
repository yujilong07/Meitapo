<!-- A pull request's mark, coloured by where it is: its number on a commit of the graph, its state in words. -->
<script lang="ts">
  import type { GitPull } from "../../lib/types";

  let { pull, label }: { pull: GitPull; label: string } = $props();
</script>

<span class="chip {pull.state}" title={pull.title}>{label}</span>

<style>
  .chip {
    --tone: var(--green);
    flex: none;
    padding: 0 7px;
    border-radius: 9px;
    background: color-mix(in srgb, var(--tone) 16%, transparent);
    color: var(--tone);
    font-size: 11px;
    font-weight: 600;
    line-height: 18px;
    white-space: nowrap;
  }

  .draft {
    --tone: var(--secondary);
  }

  .merged {
    --tone: var(--purple);
  }

  .closed {
    --tone: var(--red);
  }
</style>
