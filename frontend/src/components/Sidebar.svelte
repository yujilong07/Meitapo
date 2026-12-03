<script lang="ts">
  import Cpu from "@lucide/svelte/icons/cpu";
  import MessageSquare from "@lucide/svelte/icons/message-square";
  import ScanSearch from "@lucide/svelte/icons/scan-search";
  import LayoutGrid from "@lucide/svelte/icons/layout-grid";
  import Plus from "@lucide/svelte/icons/plus";
  import SettingsIcon from "@lucide/svelte/icons/settings";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { ago } from "../lib/format";
  import { phaseText, t, tf, tx } from "../lib/i18n";
  import { app, deleteChat, deleteReview, newChat, notify, openChat, openReview, wanting } from "../lib/store.svelte";
  import StatusDot from "./StatusDot.svelte";

  let { onChangeModel, onSettings }: { onChangeModel: () => void; onSettings: () => void } = $props();

  const model = $derived(app.runtime?.model);
  const waiting = $derived(wanting(app.tasks).length);
  const choice = $derived(app.runtime?.choices.find((c) => c.id === app.settings?.main_model?.id));

  function run(action: () => Promise<void>) {
    action().catch((error) => notify(error.message ?? String(error)));
  }
</script>

<aside>
  <div class="brand">
    <span class="word">MEITAPO</span>
    <span class="cap">{t("app.tagline")}</span>
  </div>

  <div class="tabs" role="tablist">
    <button role="tab" aria-selected={app.mode === "chats"} class:on={app.mode === "chats"} onclick={() => (app.mode = "chats")}>
      <MessageSquare size={14} /> {t("nav.chats")}
    </button>
    <button role="tab" aria-selected={app.mode === "board"} class:on={app.mode === "board"} onclick={() => (app.mode = "board")}>
      <LayoutGrid size={14} /> {t("nav.board")}
      {#if waiting}<i class="dot" title={tf("status.wants", { n: String(waiting) })}></i>{/if}
    </button>
    <button role="tab" aria-selected={app.mode === "reviews"} class:on={app.mode === "reviews"} onclick={() => (app.mode = "reviews")}>
      <ScanSearch size={14} /> {t("nav.reviews")}
    </button>
  </div>

  {#if app.mode === "reviews"}
    <button class="new-chat" onclick={() => (app.review = null)}>
      <Plus size={17} />
      {t("review.new")}
    </button>
    <nav>
      {#each app.reviews as review (review.id)}
        <div class="item" class:active={app.review?.id === review.id}>
          <button class="open" onclick={() => run(() => openReview(review.id))}>
            <span class="title">{review.repo}</span>
            <span class="time">
              {tx(`review.mode.${review.target.mode}`)} · {review.findings} {t("review.findings")} · {ago(review.created)}
            </span>
          </button>
          <button class="icon-btn delete" title={t("chat.delete")} onclick={() => run(() => deleteReview(review.id))}>
            <Trash2 size={14} />
          </button>
        </div>
      {:else}
        <p class="empty">{t("review.empty")}</p>
      {/each}
    </nav>
  {:else}
  <button class="new-chat" onclick={() => run(() => newChat().then(() => void (app.mode = "chats")))}>
    <Plus size={17} />
    {t("chat.new")}
  </button>

  <nav>
    {#each app.chats as chat (chat.id)}
      <div class="item" class:active={app.current?.id === chat.id}>
        <button class="open" onclick={() => run(() => openChat(chat.id).then(() => void (app.mode = "chats")))}>
          <span class="title">{chat.title || t("chat.untitled")}</span>
          <span class="time">{ago(chat.updated)}</span>
        </button>
        <button class="icon-btn delete" title={t("chat.delete")} onclick={() => run(() => deleteChat(chat.id))}>
          <Trash2 size={14} />
        </button>
      </div>
    {:else}
      <p class="empty">{t("chat.empty")}</p>
    {/each}
  </nav>
  {/if}

  <div class="foot">
    <button class="model" onclick={onChangeModel} title={t("status.model.change")}>
      <span class="chip"><Cpu size={15} /></span>
      <span class="info">
        <strong>{model?.model_name ?? choice?.name ?? "—"}</strong>
        <span>{model ? `${model.quant} · ${model.placement.toUpperCase()}` : phaseText(app.runtime?.phase ?? "detecting")}</span>
      </span>
      <StatusDot />
    </button>
    <button class="gear" onclick={onSettings} title={t("settings.open")} aria-label={t("settings.open")}>
      <SettingsIcon size={16} />
    </button>
  </div>
</aside>

<style>
  aside {
    grid-row: 1;
    display: flex;
    flex-direction: column;
    min-height: 0;
    background: var(--panel);
    border-right: 1px solid var(--rule);
  }

  .brand {
    display: grid;
    gap: 2px;
    padding: 16px 18px 14px;
    border-bottom: 1px solid var(--rule);
  }

  .word {
    font-weight: 700;
    font-size: 12px;
    letter-spacing: 0.3em;
    color: var(--bright);
  }

  .tabs {
    display: grid;
    grid-template-columns: repeat(3, auto);
    border-bottom: 1px solid var(--rule);
  }

  .tabs button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 10px 6px 9px;
    font-size: 10.5px;
    letter-spacing: 0.1em;
    white-space: nowrap;
    text-transform: uppercase;
    color: var(--dim);
    box-shadow: inset 0 -1px 0 transparent;
    transition:
      color var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .tabs button + button {
    border-left: 1px solid var(--rule);
  }

  .tabs button:hover {
    color: var(--text);
  }

  .dot {
    width: 6px;
    height: 6px;
    background: var(--acid);
  }

  .tabs button.on {
    color: var(--bright);
    box-shadow: inset 0 -1px 0 var(--acid);
  }

  .new-chat {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 11px 18px;
    border-bottom: 1px solid var(--rule);
    color: var(--text);
    text-align: left;
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .new-chat :global(svg) {
    color: var(--acid-text);
  }

  .new-chat:hover {
    background: var(--hover);
    color: var(--bright);
  }

  nav {
    flex: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    padding: 6px 0;
  }

  .item {
    position: relative;
    box-shadow: inset 0 0 0 transparent;
    transition:
      background var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .item:hover {
    background: var(--hover);
  }

  .item.active {
    background: var(--raise);
    box-shadow: inset 2px 0 0 var(--acid);
  }

  .open {
    display: grid;
    width: 100%;
    text-align: left;
    padding: calc(7px * var(--dense)) 38px calc(7px * var(--dense)) 18px;
  }

  .title {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    font-family: var(--font);
    font-size: 13.5px;
    color: var(--text);
  }

  .item.active .title {
    color: var(--bright);
  }

  .time {
    font-size: 11px;
    color: var(--faint);
  }

  .delete {
    position: absolute;
    right: 8px;
    top: 50%;
    transform: translateY(-50%);
    opacity: 0;
    transition: opacity var(--t-fast) var(--ease);
  }

  .delete:hover {
    color: var(--red);
  }

  .item:hover .delete,
  .delete:focus-visible {
    opacity: 1;
  }

  .empty {
    color: var(--faint);
    padding: 6px 18px;
    margin: 0;
  }

  .foot {
    display: flex;
    border-top: 1px solid var(--rule);
  }

  .model {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 14px 12px 18px;
    text-align: left;
    transition: background var(--t-fast) var(--ease);
  }

  .model:hover,
  .gear:hover {
    background: var(--hover);
  }

  .gear {
    flex: none;
    display: grid;
    place-items: center;
    width: 48px;
    border-left: 1px solid var(--rule);
    color: var(--dim);
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .gear:hover {
    color: var(--bright);
  }

  .chip {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border: 1px solid var(--rule-2);
    color: var(--dim);
    flex: none;
  }

  .info {
    flex: 1;
    min-width: 0;
    display: grid;
    line-height: 1.3;
  }

  .info strong {
    font-weight: 500;
    color: var(--bright);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .info span {
    font-size: 11px;
    color: var(--faint);
  }
</style>
