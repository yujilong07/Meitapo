<!-- The names on a commit: branches (the one checked out filled), remote branches and tags. -->
<script lang="ts">
  import Tag from "@lucide/svelte/icons/tag";
  import type { GitRef } from "../../lib/types";

  let { refs }: { refs: GitRef[] } = $props();
</script>

{#each refs as ref (ref.kind + ref.name)}
  <span class="ref {ref.kind}" class:current={ref.current} title={ref.name}>
    {#if ref.kind === "tag"}<Tag size={10} />{/if}{ref.name}
  </span>
{/each}

<style>
  .ref {
    display: inline-flex;
    flex: none;
    align-items: center;
    gap: 3px;
    max-width: 180px;
    overflow: hidden;
    padding: 0 7px;
    border-radius: 9px;
    font-size: 11px;
    font-weight: 600;
    line-height: 18px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .branch {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .branch.current,
  .head {
    background: var(--accent);
    color: var(--on-accent);
  }

  .remote {
    box-shadow: inset 0 0 0 1px var(--separator-2);
    color: var(--secondary);
  }

  .tag {
    background: var(--fill);
    color: var(--orange);
  }
</style>
