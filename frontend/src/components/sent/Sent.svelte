<!-- What went to the model, over the whole window (decision 120): every request, when it was made and what for, how
     much text it held, and which secrets were hidden in it; and the times the model asked for a project's secret
     file (a .env, a key) and was not given it. No secret and no text of a message is kept here: the chat has the
     text, this is the account of what protection did. Read only. -->
<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import ShieldCheck from "@lucide/svelte/icons/shield-check";
  import { ApiError } from "../../lib/api";
  import { lang, refusalText, t, tf, tx } from "../../lib/i18n";
  import { app, sentToModel } from "../../lib/store.svelte";
  import type { SentEntry } from "../../lib/types";
  import Segmented from "../ui/Segmented.svelte";

  const EVERY = 5000; // ms between two reads while the window is on screen
  const FILTERS = ["protected", "all"] as const;
  type Filter = (typeof FILTERS)[number];

  let { onclose }: { onclose: () => void } = $props();

  let filter = $state<Filter>("protected");
  let entries = $state.raw<SentEntry[] | null>(null);
  let failed = $state("");
  let loading = $state(false);

  async function load() {
    const asked = filter;
    loading = true;
    try {
      const found = await sentToModel(asked === "protected");
      if (asked !== filter) return;
      entries = found;
      failed = "";
    } catch (e) {
      if (asked === filter) failed = e instanceof ApiError ? refusalText(e.code, e.params, e.message) : String(e);
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void filter;
    entries = null;
    void load();
    const timer = setInterval(() => {
      if (!document.hidden) void load();
    }, EVERY);
    return () => clearInterval(timer);
  });

  const clock = $derived(new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
  const dated = $derived(new Intl.DateTimeFormat(lang, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }));
  function stamp(seconds: number): string {
    const at = new Date(seconds * 1000);
    return at.toDateString() === new Date().toDateString() ? clock.format(at) : dated.format(at);
  }

  const titleOf = (chat: string) => (chat ? (app.chats.find((c) => c.id === chat)?.title ?? "") : "");
  const purpose = (code: string) => {
    const key = `sent.purpose.${code}`;
    return tx(key) === key ? code : tx(key);
  };
  const hiddenWords = (hidden: Record<string, number>) =>
    Object.entries(hidden)
      .map(([kind, count]) => `${tx(`sent.hidden.${kind}`)}${count > 1 ? ` ×${count}` : ""}`)
      .join(", ");
  const size = (chars: number) => tf("sent.chars", { count: new Intl.NumberFormat(lang).format(chars) });
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && !e.defaultPrevented && onclose()} onfocus={load} />

<div class="sent">
  <header>
    <button class="btn ghost small" onclick={onclose}><ArrowLeft size={14} />{t("settings.back")}</button>
    <h2>{t("sent.title")}</h2>
    <span class="sp"></span>
    <Segmented options={FILTERS} value={filter} label={(v) => t(`sent.filter.${v}`)} onpick={(v) => (filter = v)} name={t("sent.title")} />
    <button class="round" title={t("running.refresh")} aria-label={t("running.refresh")} onclick={load}>
      <span class="spin" class:on={loading}><RefreshCw size={15} /></span>
    </button>
  </header>

  <p class="lead">{t("sent.lead")}</p>

  <div class="list" role="list">
    {#if failed}
      <p class="empty">{failed}</p>
    {:else if entries === null}
      <p class="empty faint">…</p>
    {:else if !entries.length}
      <p class="empty">{t(filter === "protected" ? "sent.empty.protected" : "sent.empty")}</p>
    {:else}
      {#each entries as entry (`${entry.at}${entry.kind}`)}
        <div class="row" class:kept={entry.kind === "withheld"} role="listitem">
          <span class="when">{stamp(entry.at)}</span>
          {#if entry.kind === "withheld"}
            <span class="what"><ShieldCheck size={13} />{tf(`sent.withheld.${entry.what}`, { path: entry.path ?? "" })}</span>
          {:else}
            <span class="what">{purpose(entry.purpose ?? "")}</span>
            <span class="size">{size(entry.chars ?? 0)}</span>
          {/if}
          {#if titleOf(entry.chat)}<span class="chat" title={titleOf(entry.chat)}>{titleOf(entry.chat)}</span>{/if}
          {#if entry.kind === "sent" && entry.hidden && Object.keys(entry.hidden).length}
            <span class="badge"><ShieldCheck size={12} />{tf("sent.hidden", { what: hiddenWords(entry.hidden) })}</span>
          {/if}
        </div>
      {/each}
    {/if}
  </div>

  <p class="foot faint">{t("sent.foot")}</p>
</div>

<style>
  .sent {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--separator);
  }

  h2 {
    margin: 0 0 0 4px;
    font-size: 15px;
    font-weight: 650;
    white-space: nowrap;
  }

  .sp {
    flex: 1;
  }

  .round {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    color: var(--secondary);
  }

  .round:hover {
    background: var(--hover);
    color: var(--label);
  }

  .spin {
    display: flex;
  }

  .spin.on {
    animation: spin 0.8s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .lead {
    margin: 12px 20px 4px;
    color: var(--secondary);
    font-size: 13px;
    line-height: 1.5;
    max-width: 78ch;
  }

  .list {
    flex: 1;
    min-height: 0;
    overflow: auto;
    padding: 6px 12px 12px;
  }

  .empty {
    margin: 36px 20px;
    text-align: center;
    color: var(--secondary);
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 12px;
    padding: 8px 10px;
    border-radius: var(--r-s);
    font-size: 13px;
  }

  .row:hover {
    background: var(--hover);
  }

  .row.kept {
    background: var(--accent-soft);
  }

  .when {
    flex: none;
    min-width: 6.5em;
    color: var(--secondary);
    font-family: var(--mono);
    font-size: 12px;
  }

  .what {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-weight: 600;
  }

  .size {
    color: var(--secondary);
    font-size: 12px;
  }

  .chat {
    min-width: 0;
    max-width: 28ch;
    overflow: hidden;
    color: var(--secondary);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .badge {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 1px 8px;
    border-radius: 99px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 12px;
    font-weight: 600;
  }

  .foot {
    margin: 0;
    padding: 8px 20px 14px;
    border-top: 1px solid var(--separator);
    font-size: 12px;
    line-height: 1.5;
  }
</style>
