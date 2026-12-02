<script lang="ts">
  import Cpu from "@lucide/svelte/icons/cpu";
  import MessageSquare from "@lucide/svelte/icons/message-square";
  import ScanSearch from "@lucide/svelte/icons/scan-search";
  import Plus from "@lucide/svelte/icons/plus";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { ago } from "../lib/format";
  import { phaseText, t, tx } from "../lib/i18n";
  import { app, deleteChat, deleteReview, newChat, notify, openChat, openReview } from "../lib/store.svelte";
  import StatusDot from "./StatusDot.svelte";
  import SearchSource from "./SearchSource.svelte";
  import Workspaces from "./Workspaces.svelte";

  let { onChangeModel }: { onChangeModel: () => void } = $props();

  const model = $derived(app.runtime?.model);
  const choice = $derived(app.runtime?.choices.find((c) => c.id === app.settings?.main_model?.id));

  function run(action: () => Promise<void>) {
    action().catch((error) => notify(error.message ?? String(error)));
  }
</script>

<aside>
  <div class="brand">
    <img src="./icon.svg" alt="" />
    <div>
      <strong>Meitapo</strong>
      <span>{t("app.tagline")}</span>
    </div>
  </div>

  <div class="tabs" role="tablist">
    <button role="tab" aria-selected={app.mode === "chats"} class:on={app.mode === "chats"} onclick={() => (app.mode = "chats")}>
      <MessageSquare size={14} /> {t("nav.chats")}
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
  <button class="new-chat" onclick={() => run(newChat)}>
    <Plus size={17} />
    {t("chat.new")}
  </button>

  <nav>
    {#each app.chats as chat (chat.id)}
      <div class="item" class:active={app.current?.id === chat.id}>
        <button class="open" onclick={() => run(() => openChat(chat.id))}>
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

  <Workspaces />
  <SearchSource />

  <button class="model" onclick={onChangeModel} title={t("status.model.change")}>
    <span class="chip"><Cpu size={16} /></span>
    <span class="info">
      <strong>{model?.model_name ?? choice?.name ?? "—"}</strong>
      <span>{model ? `${model.quant} · ${model.placement.toUpperCase()}` : phaseText(app.runtime?.phase ?? "detecting")}</span>
    </span>
    <StatusDot />
  </button>
</aside>

<style>
  aside {
    grid-row: 1;
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 14px 10px 10px;
    background: var(--bg-side);
    border-right: 1px solid var(--border-soft);
    min-height: 0;
  }

  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 2px 8px 12px;
  }

  .brand img {
    width: 32px;
    height: 32px;
  }

  .brand div {
    display: grid;
    line-height: 1.2;
  }

  .brand strong {
    font-size: 15px;
    letter-spacing: 0.2px;
  }

  .brand span {
    font-size: 12px;
    color: var(--faint);
  }

  .tabs {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    padding: 3px;
    margin-bottom: 4px;
    border-radius: var(--radius);
    background: var(--surface);
  }

  .tabs button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 6px 8px;
    border-radius: 9px;
    font-size: 12.5px;
    color: var(--muted);
  }

  .tabs button.on {
    background: var(--surface-2);
    color: var(--text);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.15);
  }

  .new-chat {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 9px 12px;
    margin-bottom: 8px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border);
    font-weight: 600;
    transition: background 0.15s;
  }

  .new-chat:hover {
    background: var(--hover);
  }

  nav {
    flex: 1;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin: 0 -4px;
    padding: 0 4px;
  }

  .item {
    position: relative;
    border-radius: var(--radius-sm);
    transition: background 0.12s;
  }

  .item:hover {
    background: var(--surface);
  }

  .item.active {
    background: var(--surface-2);
  }

  .open {
    display: grid;
    width: 100%;
    text-align: left;
    padding: 7px 34px 7px 10px;
  }

  .title {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 13.5px;
  }

  .time {
    font-size: 11.5px;
    color: var(--faint);
  }

  .delete {
    position: absolute;
    right: 4px;
    top: 50%;
    transform: translateY(-50%);
    opacity: 0;
  }

  .item:hover .delete,
  .delete:focus-visible {
    opacity: 1;
  }

  .empty {
    color: var(--faint);
    font-size: 13px;
    padding: 6px 10px;
  }

  .model {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 9px 10px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border-soft);
    text-align: left;
    transition: background 0.15s;
  }

  .model:hover {
    background: var(--hover);
  }

  .chip {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border-radius: 9px;
    background: var(--accent-soft);
    color: var(--accent-text);
    flex: none;
  }

  .info {
    flex: 1;
    min-width: 0;
    display: grid;
    line-height: 1.25;
  }

  .info strong {
    font-size: 13px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .info span {
    font-size: 11.5px;
    color: var(--faint);
  }
</style>
