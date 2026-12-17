<!-- The repository's pull requests, under the button that opened them: one opens its commit in the graph, or
     its page on GitHub. Closes on a click elsewhere; Escape is the history's. -->
<script lang="ts">
  import ExternalLink from "@lucide/svelte/icons/external-link";
  import { uiScale } from "../../lib/appearance.svelte";
  import { t } from "../../lib/i18n";
  import { pop } from "../../lib/motion";
  import type { GitPull, GitPulls } from "../../lib/types";
  import PullChip from "./PullChip.svelte";

  let {
    anchor,
    found,
    note,
    onpick,
    onclose,
  }: {
    anchor: HTMLElement;
    found: GitPulls | null;
    note: string | null; // why there is no list
    onpick: (hash: string) => void;
    onclose: () => void;
  } = $props();

  // placed where the button was, in the interface's pixels (uiScale)
  const WIDTH = 430;
  // svelte-ignore state_referenced_locally
  const rect = anchor.getBoundingClientRect();
  const scale = uiScale();
  const left = Math.max(8, Math.min(rect.right / scale - WIDTH, innerWidth / scale - WIDTH - 8));
  const top = rect.bottom / scale + 6;

  const here = $derived(new Set(found?.here ?? []));
  const commitOf = (pull: GitPull) => [pull.merge, pull.head].find((hash) => here.has(hash)) ?? "";

  function outside(event: MouseEvent) {
    if (!(event.target instanceof Node) || anchor.contains(event.target)) return;
    if (!(event.target as Element).closest?.(".pulls")) onclose();
  }
</script>

<svelte:window onmousedown={outside} />

<div
  class="pulls"
  role="dialog"
  aria-label={t("history.pulls")}
  style:left="{left}px"
  style:top="{top}px"
  style:width="{WIDTH}px"
  transition:pop={{ y: -6, scale: 0.98, duration: 240 }}
>
  {#if note}
    <p class="empty">{note}</p>
  {:else if !found?.pulls.length}
    <p class="empty">{t("history.pulls.none")}</p>
  {:else}
    {#each found.pulls as pull (pull.number)}
      {@const hash = commitOf(pull)}
      <div class="item">
        <button disabled={!hash} onclick={() => onpick(hash)}>
          <span class="line"><PullChip {pull} label={t(`history.pr.state.${pull.state}`)} /><span class="title">{pull.title}</span></span>
          <span class="meta">#{pull.number} · {pull.branch} → {pull.base}{pull.author ? ` · ${pull.author}` : ""}</span>
          {#if !hash}<span class="meta">{t(pull.fork ? "history.pr.from_fork" : "history.pr.not_here")}</span>{/if}
        </button>
        {#if pull.url}
          <a href={pull.url} target="_blank" rel="noopener noreferrer" title={t("history.pr.link")} aria-label={t("history.pr.link")}>
            <ExternalLink size={14} />
          </a>
        {/if}
      </div>
    {/each}
  {/if}
</div>

<style>
  .pulls {
    position: fixed;
    z-index: 35;
    max-height: 60%;
    overflow: auto;
    padding: 5px;
    border: 1px solid var(--separator);
    border-radius: var(--r-l);
    background: var(--card);
    box-shadow: var(--shadow-l);
    transform-origin: top right;
  }

  .empty {
    margin: 10px;
    color: var(--secondary);
    font-size: 12.5px;
  }

  .item {
    display: flex;
    align-items: center;
    border-radius: 6px;
  }

  .item:hover {
    background: var(--hover);
  }

  button {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
    padding: 6px 9px;
    text-align: left;
  }

  button:disabled {
    cursor: default;
  }

  .line {
    display: flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
  }

  .title {
    overflow: hidden;
    font-size: 13px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .meta {
    overflow: hidden;
    color: var(--tertiary);
    font-size: 11.5px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  a {
    display: grid;
    flex: none;
    place-items: center;
    width: 30px;
    height: 30px;
    margin-right: 4px;
    border-radius: 6px;
    color: var(--secondary);
  }

  a:hover {
    background: var(--fill);
    color: var(--label);
  }
</style>
