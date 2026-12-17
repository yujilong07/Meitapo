<!-- The open task: its title, where it lives, the stages of its latest request, and its
     conversation or review. With nothing open, a new conversation in the chosen place. -->
<script lang="ts">
  import Activity from "@lucide/svelte/icons/activity";
  import Check from "@lucide/svelte/icons/check";
  import CircleDot from "@lucide/svelte/icons/circle-dot";
  import GitPullRequest from "@lucide/svelte/icons/git-pull-request";
  import Ellipsis from "@lucide/svelte/icons/ellipsis";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import GitGraph from "@lucide/svelte/icons/git-graph";
  import ListStart from "@lucide/svelte/icons/list-start";
  import MonitorPlay from "@lucide/svelte/icons/monitor-play";
  import MessageSquarePlus from "@lucide/svelte/icons/message-square-plus";
  import Pencil from "@lucide/svelte/icons/pencil";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import Square from "@lucide/svelte/icons/square";
  import Trash from "@lucide/svelte/icons/trash-2";
  import { t, tf, tx } from "../../lib/i18n";
  import { STAGES, listed, stageMarks } from "../../lib/nav.svelte";
  import type { StageMark } from "../../lib/nav.svelte";
  import { app, canRunNext, deleteChat, deleteReview, inQueue, notify, openProjectFolder, placeOf, renameChat, runNext, stopReview, updateFeature } from "../../lib/store.svelte";
  import { composing, focusSelect } from "../../lib/focus";
  import Feed from "../talk/Feed.svelte";
  import ReviewView from "../ReviewView.svelte";
  import Menu from "../ui/Menu.svelte";
  import type { MenuItem } from "../ui/Menu.svelte";

  const item = $derived(listed().find((i) => i.key === app.sel) ?? null);
  // A chat just made is open before its row is listed.
  const chat = $derived(app.sel?.startsWith("chat:") ? app.current : null);
  const title = $derived(item?.title ?? chat?.title ?? "");
  const project = $derived(item?.project ?? (chat ? (placeOf(chat.id).project ?? null) : null));
  const feature = $derived(chat ? (placeOf(chat.id).feature ?? null) : null);
  const task = $derived(item?.task ?? null);
  const marks = $derived(task ? stageMarks(task) : null);

  function stageLabel(i: number, mark: StageMark): string {
    const name = tx(`board.col.${STAGES[i]}`);
    if (mark === "wait") return `${name} · ${t("list.stage.waits")}`;
    if (mark !== "bad" || !task) return name;
    if (i === 1) return `${name} · ${tx(`board.outcome.${task.outcome}`)}`;
    return `${name} · ${t(i === 2 ? "list.stage.check.failed" : "list.stage.review.failed")}`;
  }

  function stageHint(i: number, mark: StageMark): string {
    const stage = STAGES[i];
    if (mark === "skip") return tx(`board.stage.${stage}.skipped`);
    return stage === "queued" || stage === "done" ? tx(`list.stage.${stage}.d`) : tx(`board.stage.${stage}.d`);
  }

  let menuFor: HTMLElement | null = $state(null);

  // Renaming: the title becomes a field; Enter or leaving it keeps the name, Escape does not.
  let naming = $state<string | null>(null);
  let renaming: string | null = null; // the chat being renamed, if the open one changes meanwhile
  // The field starts from the chat's own name: an untitled chat starts empty, never with
  // the word the list shows for it ("Untitled").
  let before = "";
  function startRename() {
    if (!chat) return;
    renaming = chat.id;
    naming = before = chat.title;
  }
  function rename() {
    const name = naming?.trim();
    const id = renaming;
    naming = renaming = null;
    if (id && name && name !== before) renameChat(id, name).catch(notify);
  }
  function renameKey(event: KeyboardEvent) {
    if (event.key === "Enter" && !composing(event)) rename();
    else if (event.key === "Escape") {
      event.stopPropagation(); // the field's Escape, not the window's
      naming = renaming = null;
    }
  }
  // Another task opened while renaming: the field closes and nothing is renamed.
  $effect(() => {
    void app.sel;
    naming = renaming = null;
  });

  const menu = $derived.by((): MenuItem[] => {
    const items: MenuItem[] = [];
    if (app.review && item?.kind === "review") {
      const review = app.review;
      if (review.status === "running") items.push({ icon: Square, label: t("task.menu.stop"), run: () => stopReview().catch(notify) });
      items.push(
        { icon: Trash, label: t("review.menu.delete"), danger: true, run: () => confirm(tf("review.delete.title", { title }), t("review.delete.text"), () => deleteReview(review.id)) },
      );
      return items;
    }
    if (!chat) return items;
    const id = chat.id;
    // Only what the board and the composer do not already offer: the chat's own actions, the
    // request again, the queue, and its project's folder. Stop and cancel are on the cards.
    items.push({ icon: Pencil, label: t("task.menu.rename"), run: startRename });
    const asked = chat.messages.findLast((m) => m.role === "user")?.content ?? "";
    if (asked) items.push({ icon: MessageSquarePlus, label: t("task.menu.again"), run: () => (app.overlay = { kind: "task", text: asked }) });
    const waiting = app.tasks.filter((t) => t.stage === "queued").sort(inQueue);
    if (task && task.stage === "queued" && waiting[0]?.id !== task.id && canRunNext(task, app.tasks))
      items.push({ icon: ListStart, label: t("task.menu.next"), run: () => runNext(task.id).catch(notify) });
    if (project && feature) {
      items.push({ icon: CircleDot, label: t("task.menu.issue"), run: () => (app.overlay = { kind: "issue", feature: feature.id }) });
      items.push({ icon: CircleDot, label: t("task.menu.jira"), run: () => (app.overlay = { kind: "issue", feature: feature.id, target: "jira" }) });
      items.push({ icon: GitPullRequest, label: t("task.menu.pull"), run: () => (app.overlay = { kind: "pull", feature: feature.id }) });
    } else if (project && task) {
      items.push({ icon: CircleDot, label: t("task.menu.issue"), run: () => (app.overlay = { kind: "issue", task: task.id }) });
      items.push({ icon: CircleDot, label: t("task.menu.jira"), run: () => (app.overlay = { kind: "issue", task: task.id, target: "jira" }) });
      items.push({ icon: GitPullRequest, label: t("task.menu.pull"), run: () => (app.overlay = { kind: "pull", task: task.id }) });
    }
    if (project) items.push({ icon: GitGraph, label: t("task.menu.history"), run: () => (app.overlay = { kind: "history", project: project.id }) });
    if (project) items.push({ icon: Activity, label: t("task.menu.running"), run: () => (app.overlay = { kind: "running", project: project.id }) });
    if (project) items.push({ icon: MonitorPlay, label: t("task.menu.preview"), run: () => (app.overlay = { kind: "preview", project: project.id }) });
    if (project) items.push({ icon: FolderOpen, label: t("project.open"), run: () => openProjectFolder(project.id).catch(notify) });
    if (feature)
      items.push(
        feature.done
          ? { icon: RotateCcw, label: t("feature.reopen"), run: () => updateFeature(feature.id, { done: false }).catch(notify) }
          : { icon: Check, label: t("feature.done"), run: () => updateFeature(feature.id, { done: true }).catch(notify) },
      );
    items.push("-", {
      icon: Trash,
      label: t("task.menu.delete"),
      danger: true,
      run: () => confirm(tf("task.delete.title", { title }), t("task.delete.text"), () => deleteChat(id)),
    });
    return items;
  });

  function confirm(title: string, text: string, run: () => Promise<unknown>) {
    app.overlay = { kind: "confirm", title, text, action: t("task.delete.action"), run };
  }
</script>

<section class="work">
  {#if app.sel && (chat || app.review)}
    <header>
      <div class="row">
        {#if naming !== null}
          <input class="inp rename" bind:value={naming} use:focusSelect maxlength="120" aria-label={t("task.menu.rename")}
            placeholder={t("chat.untitled")} onkeydown={renameKey} onblur={rename} />
        {:else}
          <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
          <h2 title={chat ? `${title}\n${t("task.rename.hint")}` : title} ondblclick={startRename}>{title}</h2>
        {/if}
        <button class="round" title={t("task.menu")} aria-label={t("task.menu")} onclick={(e) => (menuFor = e.currentTarget)}><Ellipsis size={17} /></button>
      </div>
      <div class="where">{project ? `${project.name} · ${project.folder}` : app.review ? app.review.repo : t("place.loose")}</div>
      {#if item?.kind === "review" && app.review}
        <div class="stages">
          <span class="stage" class:on={app.review.status === "running"} class:done={app.review.status !== "running"}>
            {#if app.review.status !== "running"}<Check size={12} />{/if}{tx(`list.review.stage.${app.review.status}`)}
          </span>
        </div>
      {:else if marks}
        <div class="stages">
          {#each marks as mark, i (i)}
            <span class="stage {mark}" title={stageHint(i, mark)}>{#if mark === "done"}<Check size={12} />{/if}{stageLabel(i, mark)}</span>
          {/each}
        </div>
      {/if}
    </header>
  {/if}

  <div class="body" class:scroll={!!app.review && app.sel?.startsWith("review:")}>
    {#if app.sel?.startsWith("review:")}
      {#if app.review}<ReviewView />{/if}
    {:else}
      <Feed />
    {/if}
  </div>
</section>

{#if menuFor}
  <Menu anchor={menuFor} items={menu} onclose={() => (menuFor = null)} />
{/if}

<style>
  .work {
    position: relative;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: var(--window);
  }

  header {
    padding: 16px 24px 14px;
    border-bottom: 1px solid var(--separator);
  }

  .row {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .rename {
    flex: 1;
    height: 32px;
    font-size: 17px;
    font-weight: 600;
  }

  h2 {
    flex: 1;
    min-width: 0;
    margin: 0;
    font-size: 17px;
    font-weight: 650;
    letter-spacing: -0.01em;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .round {
    display: grid;
    place-items: center;
    flex: none;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    color: var(--secondary);
    transition: background-color var(--t-fast);
  }

  .round:hover {
    background: var(--fill);
    color: var(--label);
  }

  .where {
    margin-top: 2px;
    color: var(--secondary);
    font-size: 12px;
  }

  .stages {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }

  .stage {
    position: relative;
    display: flex;
    align-items: center;
    gap: 5px;
    height: 24px;
    padding: 0 10px;
    overflow: hidden;
    border-radius: 12px;
    background: var(--fill);
    color: var(--tertiary);
    font-size: 11.5px;
    font-weight: 550;
    transition:
      background-color 0.5s var(--ease-out),
      color 0.5s var(--ease-out);
  }

  .stage.done {
    color: var(--secondary);
  }

  .stage.skip {
    text-decoration: line-through;
    text-decoration-color: var(--fill-2);
  }

  .stage.on {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .stage.wait {
    background: var(--orange-soft);
    color: var(--orange);
  }

  .stage.bad {
    background: var(--red-soft);
    color: var(--red);
  }

  /* a sheen passes over the stage that runs now */
  .stage.on::after {
    content: "";
    position: absolute;
    inset: 0;
    width: 40%;
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.55), transparent);
    transform: translateX(-120%);
    animation: sheen 2.2s var(--ease-out) infinite;
  }

  :global(:root[data-theme="dark"]) .stage.on::after {
    background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.14), transparent);
  }

  @keyframes sheen {
    60%,
    100% {
      transform: translateX(260%);
    }
  }

  .body {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }

  .body > :global(*) {
    flex: 1;
    min-height: 0;
  }

  .body.scroll {
    display: block;
    overflow-y: auto;
  }
</style>
