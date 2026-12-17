<!-- One row of a timeline: an icon on the line, what was done, to what, and how it ended;
     under it, the details (output, file text, a diff, the buttons of a request).
     tone: "" done · run (now) · wait (asks the user) · bad (failed or refused) ·
     app (Meitapo's own step) · warn (Meitapo stepped in).
     With the brief view (Settings → Appearance) a row is one line and a click opens its
     details; a request for approval always shows them. -->
<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { Component, Snippet } from "svelte";
  import { look } from "../../lib/appearance.svelte";

  let {
    tone = "",
    icon: Icon,
    verb,
    target = "",
    result = "",
    tail,
    more = true,
    children,
  }: {
    tone?: "" | "run" | "wait" | "bad" | "app" | "warn";
    icon: Component;
    verb: string;
    target?: string;
    result?: string;
    tail?: Snippet; // the result, when it needs more than words (+12 −3)
    more?: boolean; // there is something under the line (the brief view folds it behind a click)
    children?: Snippet;
  } = $props();

  let open = $state(false);
  // Only the model's actions and thoughts fold: a request for approval shows all, and
  // Meitapo's own notes (why a task stopped, a warning, an error) are their own words.
  const brief = $derived(look.detail === "brief" && (tone === "" || tone === "run"));
  const folds = $derived(brief && more && !!children);
</script>

{#snippet line()}
  <b>{verb}</b>
  {#if target}<code title={target}>{target}</code>{/if}
  {#if result || tail}<span class="ar">{result}{@render tail?.()}</span>{/if}
{/snippet}

<div class="act {tone}">
  <span class="ico">{#if tone === "run"}<span class="spinner"></span>{:else}<Icon size={12} strokeWidth={2.2} />{/if}</span>
  <div class="ab">
    {#if folds}
      <button class="al fold" class:open aria-expanded={open} onclick={() => (open = !open)}>
        {@render line()}
        <span class="chev"><ChevronRight size={13} /></span>
      </button>
      {#if open}<div class="more">{@render children?.()}</div>{/if}
    {:else}
      <div class="al">{@render line()}</div>
      {#if !brief}{@render children?.()}{/if}
    {/if}
  </div>
</div>

<style>
  .act {
    position: relative;
    display: grid;
    grid-template-columns: 22px minmax(0, 1fr);
    column-gap: 10px;
    padding: 3px 0 calc(7px * var(--dense));
    animation: rise var(--t-slow) var(--ease) both;
  }

  /* the line that joins the rows of one timeline */
  .act::before {
    content: "";
    position: absolute;
    left: 10.5px;
    top: 27px;
    bottom: -1px;
    width: 1px;
    background: var(--separator);
  }

  .act:last-child::before {
    display: none;
  }

  .ico {
    position: relative;
    z-index: 1;
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    background: var(--fill);
    color: var(--secondary);
  }

  .bad .ico {
    background: var(--red-soft);
    color: var(--red);
  }

  .wait .ico {
    background: var(--orange);
    color: #fff;
  }

  .run .ico {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .app .ico {
    background: var(--purple-soft);
    color: var(--purple);
  }

  .warn .ico {
    background: var(--orange-soft);
    color: var(--orange);
  }

  .ab {
    min-width: 0;
  }

  .al {
    display: flex;
    align-items: center;
    gap: 7px;
    min-height: 22px;
    min-width: 0;
    font-size: 13px;
  }

  /* the hover reaches past the text; the line keeps its place */
  .fold {
    width: calc(100% + 12px);
    margin: -1px -6px;
    padding: 1px 6px;
    border-radius: var(--r-s);
    text-align: left;
    transition: background-color var(--t-fast);
  }

  .fold:hover {
    background: var(--hover);
  }

  .chev {
    display: flex;
    flex: none;
    margin-left: auto;
    color: var(--tertiary);
    transition: transform var(--t) var(--ease);
  }

  .fold.open .chev {
    transform: rotate(90deg);
  }

  /* at the right edge; after a result, right behind it */
  .fold .ar + .chev {
    margin-left: 0;
  }

  .more {
    animation: rise var(--t) var(--ease) both;
  }

  .al b {
    font-weight: 600;
    white-space: nowrap;
  }

  .al code {
    min-width: 0;
    padding: 1px 6px;
    border-radius: 5px;
    background: var(--fill);
    font: 12px var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .ar {
    display: flex;
    align-items: center;
    gap: 5px;
    margin-left: auto;
    padding-left: 8px;
    font-size: 12px;
    color: var(--secondary);
    white-space: nowrap;
  }

  .bad .ar {
    color: var(--red);
  }

  .run .ar {
    color: var(--accent);
  }

  .wait .ar {
    color: var(--orange);
  }

  /* a request for approval: the row is the request, and stays as the record */
  .wait .ab {
    margin-top: -4px;
    padding: 10px 12px 12px;
    border-radius: var(--r-l);
    background: var(--orange-soft);
  }

  .wait .ab :global(.ao) {
    background: var(--card);
  }

  /* shared by the rows' details */
  .ab :global(.atext) {
    margin-top: 2px;
    font-size: 12.5px;
    line-height: 1.5;
    color: var(--secondary);
    overflow-wrap: anywhere;
  }

  .ab :global(.aside) {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin-top: 3px;
    font-size: 12px;
    color: var(--secondary);
  }

  .ab :global(.aside code) {
    padding: 0 5px;
    border-radius: 4px;
    background: var(--fill);
    font: 11.5px var(--mono);
  }

  .ab :global(.aside .ok) {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    color: var(--green);
  }

  .ab :global(.aside .no) {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    color: var(--red);
  }

  .ab :global(.plus) {
    color: var(--green);
    font: 12px var(--mono);
  }

  .ab :global(.minus) {
    color: var(--red);
    font: 12px var(--mono);
  }
</style>
