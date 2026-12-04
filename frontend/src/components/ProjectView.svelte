<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import FileText from "@lucide/svelte/icons/file-text";
  import MessageSquarePlus from "@lucide/svelte/icons/message-square-plus";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Play from "@lucide/svelte/icons/play";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import { ago } from "../lib/format";
  import { t, tf, tx } from "../lib/i18n";
  import {
    app,
    backlog,
    createFeature,
    deleteFeature,
    deleteProject,
    featureState,
    newProjectChat,
    notify,
    openProject,
    openProjectChat,
    renameProject,
    startFeature,
    updateFeature,
    writeInstructions,
  } from "../lib/store.svelte";
  import type { Feature, Project } from "../lib/types";
  import Board from "./Board.svelte";
  import ChatView from "./ChatView.svelte";

  let { project }: { project: Project } = $props();

  const chats = $derived(app.chats.filter((c) => c.project === project.id && !c.feature));
  const feature = $derived(project.features.find((f) => f.chat_id === app.current?.id) ?? null);
  const ready = $derived(app.runtime?.phase === "ready");
  const own = $derived(new Set([...project.features.map((f) => f.chat_id), ...chats.map((c) => c.id)]));
  const features = $derived(backlog(project));

  let title = $state("");
  let details = $state("");
  let busy = $state(false);
  let naming = $state<string | null>(null); // the name being edited
  let removing = $state(false); // asked "remove the project?" once
  let deleting = $state<string | null>(null); // the feature asked "delete?" once

  function run(action: () => Promise<unknown>) {
    action().catch((error) => notify((error as Error).message ?? String(error)));
  }

  async function add(begin: boolean) {
    busy = true;
    try {
      await createFeature(project.id, title.trim(), details.trim(), begin);
      title = details = "";
    } catch (error) {
      notify((error as Error).message ?? String(error));
    } finally {
      busy = false;
    }
  }

  function rename() {
    const name = naming?.trim();
    naming = null;
    if (name && name !== project.name) run(() => renameProject(project.id, name));
  }

  function taskCount(f: Feature): number {
    return app.tasks.filter((task) => task.chat_id === f.chat_id).length;
  }
</script>

<div class="project">
  <header>
    <div class="cap">
      {t("nav.projects")} · <span class="path">{project.folder}</span>
      {#if project.git}<span class="tag">git</span>{/if}
      {#if !project.exists}<span class="tag">{t("project.new_folder")}</span>{/if}
      {#if project.instructions}
        <span class="tag file" title={t("project.instructions.used")}>{project.instructions}</span>
      {:else if project.exists}
        <button class="tag file" disabled={!ready} title={t("project.instructions.hint")}
          onclick={() => run(() => writeInstructions(project.id, t("project.instructions.request")))}>
          <FileText size={11} /> {t("project.instructions.write")}
        </button>
      {/if}
    </div>
    <div class="title-row">
      {#if naming !== null}
        <!-- svelte-ignore a11y_autofocus -->
        <input
          class="name-edit"
          bind:value={naming}
          autofocus
          onkeydown={(e) => (e.key === "Enter" ? rename() : e.key === "Escape" ? (naming = null) : null)}
          onblur={rename}
        />
      {:else}
        <h1>{project.name}</h1>
        <button class="icon-btn" title={t("project.rename")} onclick={() => (naming = project.name)}><Pencil size={14} /></button>
      {/if}
      <span class="spacer"></span>
      <button class="btn small ghost" onclick={() => run(() => newProjectChat(project.id))}>
        <MessageSquarePlus size={14} /> {t("project.chat.new")}
      </button>
      {#if removing}
        <button class="btn small danger" onclick={() => run(() => deleteProject(project.id))}>{t("project.delete")}?</button>
        <button class="btn small ghost" onclick={() => (removing = false)}>✕</button>
      {:else}
        <button class="icon-btn" title={t("project.delete")} onclick={() => (removing = true)}><Trash2 size={15} /></button>
      {/if}
    </div>
    {#if removing}<p class="warn">{tf("project.delete.confirm", { name: project.name })}</p>{/if}
    <div class="tabs" role="tablist">
      {#each ["overview", "board"] as const as view (view)}
        <button role="tab" aria-selected={app.projectView === view} class:on={app.projectView === view}
          onclick={() => ((app.projectView = view), (app.task = null))}>{tx(`project.tab.${view}`)}</button>
      {/each}
      {#if app.projectView === "chat" && app.current && own.has(app.current.id)}
        <span class="crumb"><ChevronRight size={13} /> {app.current.title || t("chat.untitled")}</span>
      {/if}
    </div>
  </header>

  {#if app.projectView === "chat" && app.current && own.has(app.current.id)}
    <div class="chat">
      {#if feature}
        <div class="feature-bar">
          <span class="sq is-{featureState(feature)}"></span>
          <span class="state">{tx(`feature.state.${featureState(feature)}`)}</span>
          <span class="spacer"></span>
          {#if feature.done}
            <button class="btn small ghost" onclick={() => run(() => updateFeature(feature.id, { done: false }))}>{t("feature.reopen")}</button>
          {:else}
            <button class="btn small ghost" onclick={() => run(() => updateFeature(feature.id, { done: true }))}>{t("feature.done")}</button>
          {/if}
        </div>
      {/if}
      <ChatView />
    </div>
  {:else if app.projectView === "board"}
    <div class="board">
      <Board only={(task) => own.has(task.chat_id)} onNew={() => run(() => newProjectChat(project.id))} />
    </div>
  {:else}
    <div class="overview">
      <section>
        <div class="sec-head"><span class="cap">{t("project.features")}</span><span class="n">{project.features.length}</span></div>
        {#each features as f (f.id)}
          {@const state = featureState(f)}
          <div class="row" class:done={f.done}>
            <button class="open" onclick={() => run(() => openProjectChat(f.chat_id))}>
              <span class="sq is-{state}"></span>
              <span class="ti">{f.title}</span>
              <span class="meta">
                <span class="st is-{state}">{tx(`feature.state.${state}`)}</span>
                {#if taskCount(f)} · {tf("feature.tasks", { n: String(taskCount(f)) })}{/if} · {ago(f.created)}
              </span>
            </button>
            <div class="acts">
              {#if state === "new"}
                <button class="btn small ghost" disabled={!ready} onclick={() => run(() => startFeature(f))}><Play size={12} /> {t("feature.start")}</button>
              {/if}
              {#if deleting === f.id}
                <button class="btn small danger" title={tf("feature.delete.confirm", { title: f.title })}
                  onclick={() => run(() => deleteFeature(f))}>{t("feature.delete")}?</button>
                <button class="btn small ghost" onclick={() => (deleting = null)}>✕</button>
              {:else}
                <button class="icon-btn" title={t("feature.delete")} onclick={() => (deleting = f.id)}><Trash2 size={14} /></button>
              {/if}
            </div>
          </div>
        {:else}
          <p class="empty">{t("project.features.empty")}</p>
        {/each}

        <div class="new">
          <span class="cap">{t("feature.new")}</span>
          <input bind:value={title} placeholder={t("feature.title.hint")} aria-label={t("feature.title")} />
          <textarea bind:value={details} rows="3" placeholder={t("feature.details.hint")} aria-label={t("feature.details")}></textarea>
          <div class="new-acts">
            <button class="btn small ghost" disabled={!title.trim() || busy} onclick={() => add(false)}>{t("feature.add")}</button>
            <button class="btn small primary" disabled={!title.trim() || busy || !ready} onclick={() => add(true)}>
              <Play size={12} /> {t("feature.add_start")}
            </button>
          </div>
        </div>
      </section>

      <section>
        <div class="sec-head"><span class="cap">{t("project.chats")}</span><span class="n">{chats.length}</span></div>
        {#each chats as chat (chat.id)}
          <div class="row">
            <button class="open" onclick={() => run(() => openProjectChat(chat.id))}>
              <span class="sq is-chat"></span>
              <span class="ti">{chat.title || t("chat.untitled")}</span>
              <span class="meta">{ago(chat.updated)}</span>
            </button>
          </div>
        {:else}
          <p class="empty">{t("project.chats.empty")}</p>
        {/each}
      </section>
    </div>
  {/if}
</div>

<style>
  .project {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr); /* rows no taller than the window: their content scrolls */
    height: 100%;
    min-height: 0;
    animation: fade var(--t) var(--ease) both;
  }

  header {
    padding: 16px 24px 0;
    border-bottom: 1px solid var(--rule);
  }

  .path {
    text-transform: none;
    letter-spacing: 0.02em;
    color: var(--dim);
  }

  .tag {
    margin-left: 8px;
    padding: 1px 6px;
    border: 1px solid var(--rule-2);
    color: var(--dim);
  }

  .tag.file {
    text-transform: none; /* a file name is shown as it is written */
  }

  button.tag {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    vertical-align: bottom;
    height: 16px; /* no taller than the line it sits in: the header keeps its height */
    padding: 0 6px;
    background: none;
    font: inherit;
    line-height: inherit;
    letter-spacing: inherit;
    cursor: pointer;
    transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
  }

  button.tag:hover:not(:disabled) {
    color: var(--acid);
    border-color: var(--acid);
  }

  button.tag:disabled {
    cursor: default;
    opacity: 0.5;
  }

  .title-row {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 6px 0 10px;
  }

  h1 {
    margin: 0;
    font: 300 24px/1.2 var(--font);
    color: var(--bright);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .name-edit {
    font: 300 22px/1.2 var(--font);
    padding: 2px 8px;
    border: 1px solid var(--acid);
    background: var(--void);
    color: var(--bright);
    outline: none;
    min-width: 0;
    flex: 0 1 420px;
  }

  .spacer {
    flex: 1;
  }

  .btn.danger {
    border: 1px solid var(--red);
    color: var(--red);
  }

  .warn {
    margin: -4px 0 10px;
    color: var(--dim);
    font-size: 12.5px;
  }

  .tabs {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .tabs button {
    padding: 8px 14px 9px;
    font-family: var(--mono);
    font-size: 10.5px;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--dim);
    box-shadow: inset 0 -1px 0 transparent;
    transition:
      color var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .tabs button:hover {
    color: var(--text);
  }

  .tabs button.on {
    color: var(--bright);
    box-shadow: inset 0 -1px 0 var(--acid);
  }

  .crumb {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 8px 6px 9px;
    color: var(--bright);
    box-shadow: inset 0 -1px 0 var(--acid);
    max-width: 50%;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .chat {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr); /* rows no taller than the window: their content scrolls */
    min-height: 0;
  }

  .feature-bar {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 24px;
    border-bottom: 1px solid var(--rule);
    font-size: 12px;
    color: var(--dim);
  }

  .board {
    min-height: 0;
  }

  .overview {
    overflow-y: auto;
    padding: 18px 24px 32px;
    display: grid;
    align-content: start;
    gap: 28px;
    max-width: 920px;
  }

  .sec-head {
    display: flex;
    align-items: baseline;
    gap: 10px;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--rule);
  }

  .n {
    font-size: 11px;
    color: var(--faint);
  }

  .row {
    position: relative;
    display: flex;
    align-items: center;
    border-bottom: 1px solid var(--rule);
    transition: background var(--t-fast) var(--ease);
  }

  .row:hover {
    background: var(--hover);
  }

  .open {
    flex: 1;
    min-width: 0;
    display: grid;
    grid-template-columns: auto 1fr auto;
    align-items: center;
    gap: 12px;
    padding: calc(10px * var(--dense)) 8px;
    text-align: left;
  }

  .ti {
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .row.done .ti {
    color: var(--dim);
  }

  .meta {
    font-size: 11.5px;
    color: var(--faint);
    white-space: nowrap;
  }

  .st.is-wants {
    color: var(--acid-text);
  }

  .acts {
    display: flex;
    align-items: center;
    gap: 6px;
    padding-right: 6px;
  }

  /* the feature's state as one square: hollow before work, filled when done */
  .sq {
    width: 8px;
    height: 8px;
    border: 1px solid var(--rule-2);
    flex: none;
  }

  .sq.is-queued {
    border-style: dashed;
    border-color: var(--dim);
  }

  .sq.is-running,
  .sq.is-checking,
  .sq.is-reviewing {
    border-color: var(--acid);
    animation: blink 1.2s steps(2) infinite;
  }

  .sq.is-wants {
    background: var(--acid);
    border-color: var(--acid);
  }

  .sq.is-work {
    border-color: var(--dim);
  }

  .sq.is-done {
    background: var(--dim);
    border-color: var(--dim);
  }

  .sq.is-chat {
    border-radius: 50%;
  }

  @keyframes blink {
    50% {
      opacity: 0.3;
    }
  }

  .empty {
    margin: 10px 8px;
    color: var(--faint);
  }

  .new {
    display: grid;
    gap: 8px;
    margin-top: 16px;
    padding: 14px;
    border: 1px solid var(--rule);
  }

  .new input,
  .new textarea {
    padding: 8px 10px;
    border: 1px solid var(--rule-2);
    background: var(--void);
    color: var(--bright);
    resize: vertical;
    transition: border-color var(--t-fast) var(--ease);
  }

  .new input:focus,
  .new textarea:focus {
    outline: none;
    border-color: var(--acid);
  }

  .new-acts {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }
</style>
