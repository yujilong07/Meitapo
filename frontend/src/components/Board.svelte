<script lang="ts">
  import Plus from "@lucide/svelte/icons/plus";
  import X from "@lucide/svelte/icons/x";
  import { ago } from "../lib/format";
  import { t, tf, toolText, tx } from "../lib/i18n";
  import { app, cancelTask, newChat, notify, openProjectChat, openTask, placeOf, stop, wanting } from "../lib/store.svelte";
  import type { Task } from "../lib/types";
  import MessageItem from "./MessageItem.svelte";

  // `only`: the tasks this board shows (a project's); its cards open here, not on the
  // board of all tasks. `onNew`: what "new task" opens.
  let { only, onNew }: { only?: (task: Task) => boolean; onNew?: () => void } = $props();
  const tasks = $derived(only ? app.tasks.filter(only) : app.tasks);

  // The pipeline's stages as columns. A task waiting for the user stays in the column of
  // the stage it waits in; a task under review is in the supervisor's column.
  type Column = "queued" | "running" | "checking" | "supervisor" | "done";
  const COLUMNS: Column[] = ["queued", "running", "checking", "supervisor", "done"];

  function column(task: Task): Column {
    if (task.stage === "waiting") return task.waiting_in === "checking" ? "checking" : "running";
    if (task.stage === "stopped") return "done";
    if (task.stage === "reviewing") return "supervisor";
    return task.stage;
  }

  const byColumn = $derived.by(() => {
    const out: Record<Column, Task[]> = { queued: [], running: [], checking: [], supervisor: [], done: [] };
    for (const task of tasks) out[column(task)].push(task);
    out.done.reverse(); // the newest finished first
    return out;
  });
  const wants = $derived(new Set(wanting(app.tasks).filter((task) => tasks.includes(task)).map((task) => task.id)));
  const selected = $derived(tasks.find((task) => task.id === app.task) ?? null);

  /** Where a task came from: its feature, or its project, else a chat of its own. */
  function origin(task: Task): string {
    const { project, feature } = placeOf(task.chat_id);
    if (feature) return only ? feature.title : `${project?.name} · ${feature.title}`;
    return project && !only ? project.name : t("board.from.chat");
  }

  function openChatOf(task: Task) {
    if (placeOf(task.chat_id).project) run(() => openProjectChat(task.chat_id));
    else app.mode = "chats";
  }

  // Four marks on each card: execution, check, review, done.
  type Mark = "" | "on" | "done" | "bad" | "skip";
  function marks(task: Task): Mark[] {
    const at = column(task);
    const finished = at === "done";
    const failed = ["error", "reported", "rejected", "interrupted"].includes(task.outcome);
    return [
      at === "queued" ? "" : at === "running" ? "on" : "done",
      at === "checking" ? "on" : !finished ? "" : task.checked ? (task.outcome === "reported" ? "bad" : "done") : "skip",
      at === "supervisor" ? "on" : !finished ? "" : task.reviewed ? (task.outcome === "rejected" ? "bad" : "done") : "skip",
      finished ? (failed ? "bad" : task.outcome === "stopped" ? "skip" : "done") : "",
    ];
  }

  function status(task: Task): { text: string; kind: "" | "wants" | "bad" } {
    if (task.stage === "waiting") return { text: t("board.wants.approval"), kind: "wants" };
    if (task.outcome === "asked")
      return wants.has(task.id)
        ? { text: t("board.outcome.asked"), kind: "wants" }
        : { text: t("board.outcome.asked.answered"), kind: "" }; // the user wrote back since
    if (task.outcome) {
      const bad = ["error", "reported", "rejected", "interrupted"].includes(task.outcome);
      return { text: tx(`board.outcome.${task.outcome}`), kind: bad ? "bad" : "" };
    }
    if (task.steps) return { text: tf("board.step", { n: String(task.steps) }), kind: "" };
    return { text: "", kind: "" };
  }

  // The drawer shows the task's own part of its chat: its request and what followed it.
  const work = $derived.by(() => {
    const task = selected;
    const chat = app.current;
    if (!task || !task.message_id || chat?.id !== task.chat_id) return null;
    const start = chat.messages.findIndex((m) => m.id === task.message_id);
    if (start < 0) return null;
    const rest = chat.messages.slice(start + 1);
    const end = rest.findIndex((m) => m.role === "user");
    return end < 0 ? rest : rest.slice(0, end);
  });

  function run(action: () => Promise<unknown>) {
    action().catch((error) => notify((error as Error).message ?? String(error)));
  }

  function open(task: Task) {
    run(() => openTask(task.id, only !== undefined));
  }

  function close() {
    app.task = null;
  }

  function newTask() {
    if (onNew) return onNew();
    run(async () => {
      await newChat();
      app.mode = "chats";
    });
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "Escape" && selected) close();
  }

  const STAGES = ["running", "checking", "supervisor", "done"] as const;

  /** The drawer's heading: the request's first line, whole unless it is very long. */
  function headline(task: Task): string {
    const line = task.request.trim().split("\n")[0];
    return line.length > 160 ? `${line.slice(0, 159)}…` : line;
  }
</script>

<svelte:window onkeydown={keydown} />

<div class="board-view">
  <div class="top">
    <span class="cap">{t("board.title")}</span>
    <span class="count">{tasks.length}</span>
    <span class="spacer"></span>
    {#if wants.size}
      {@const first = tasks.find((task) => wants.has(task.id))}
      <button class="call cut" onclick={() => first && open(first)}>{tf("board.wants", { n: String(wants.size) })}</button>
    {/if}
    <button class="btn small" onclick={newTask}><Plus size={14} /> {t("board.new")}</button>
  </div>

  <div class="board">
    {#each COLUMNS as col, i (col)}
      {@const tasks = byColumn[col]}
      <section class="col" class:on={(col === "running" || col === "checking" || col === "supervisor") && tasks.length > 0}>
        <header>
          <div class="no">0{i}</div>
          <div class="nm"><span>{tx(`board.col.${col}`)}</span><span>{tasks.length}</span></div>
          <i class="sq" aria-hidden="true"></i>
          <div class="who">{tx(`board.col.${col}.who`)}</div>
        </header>
        <div class="cards">
          {#each tasks as task (task.id)}
            {@const s = status(task)}
            <button class="card" class:sel={task.id === app.task} class:wanting={wants.has(task.id)} onclick={() => open(task)}>
              <span class="id"><span>#{task.number}</span><span class="from">{origin(task)} · {ago(task.finished ?? task.started ?? task.created)}</span></span>
              <span class="ti">{task.title}</span>
              {#if task.step && task.stage !== "done" && task.stage !== "stopped"}
                <span class="now">{toolText(task.step.tool).toLowerCase()} {task.step.subject}</span>
              {/if}
              {#if s.text}<span class="st {s.kind}">{s.text}</span>{/if}
              {#if task.plan_total}
                <span class="plan" class:open={task.plan_done < task.plan_total && !!task.outcome}>
                  {tf("board.plan", { done: String(task.plan_done), total: String(task.plan_total) })}
                </span>
              {/if}
              <span class="prog" aria-hidden="true">
                {#each marks(task) as mark, k (k)}<i class="sq {mark}"></i>{/each}
              </span>
            </button>
          {:else}
            <p class="empty">{t("board.empty")}</p>
          {/each}
        </div>
      </section>
    {/each}
  </div>

  {#if selected}
    {@const s = status(selected)}
    <aside class="drawer" aria-label={selected.title}>
      <div class="head">
        <button class="icon-btn x" title={t("board.drawer.close")} onclick={close}><X size={16} /></button>
        <div class="cap">#{selected.number} · {origin(selected)} · {ago(selected.created)}</div>
        <h2>{headline(selected)}</h2>
        {#if s.text}<div class="st {s.kind}">{s.text}</div>{/if}
        <div class="acts">
          {#if selected.stage === "queued"}
            <button class="btn small" onclick={() => run(() => cancelTask(selected.id))}>{t("task.cancel")}</button>
          {:else if selected.stage !== "done" && selected.stage !== "stopped" && app.current?.id === selected.chat_id}
            <button class="btn small" onclick={() => run(stop)}>{t("board.drawer.stop")}</button>
          {/if}
          {#if selected.message_id}
            <button class="lnk" onclick={() => openChatOf(selected)}>{t("board.drawer.chat")}</button>
          {/if}
        </div>
      </div>

      <div class="body">
        {#if selected.request.trim() !== headline(selected)}
          <div class="sec">
            <div class="cap">{t("board.drawer.request")}</div>
            <p class="request">{selected.request}</p>
          </div>
        {/if}

        <div class="sec">
          <div class="cap">{t("board.drawer.stages")}</div>
          {#each STAGES as stage, k (stage)}
            {@const mark = marks(selected)[k]}
            <div class="stage {mark}">
              <i class="sq {mark}"></i>
              <div>
                <div class="n">0{k + 1} {tx(`board.col.${stage}`)}</div>
                <div class="d">
                  {(stage === "checking" || stage === "supervisor") && mark === "skip"
                    ? ["error", "stopped", "interrupted"].includes(selected.outcome)
                      ? t("board.stage.not_reached")
                      : tx(`board.stage.${stage}.skipped`)
                    : tx(`board.stage.${stage}.d`)}
                </div>
              </div>
            </div>
          {/each}
        </div>

        {#if selected.message_id}
          <div class="sec work">
            <div class="cap">{t("board.drawer.steps")}</div>
            {#if work === null}
              <p class="faint">{t("board.drawer.loading")}</p>
            {:else if work.length === 0}
              <p class="faint">{t("board.drawer.nosteps")}</p>
            {:else}
              <div class="messages">
                {#each work as message (message.id)}<MessageItem {message} />{/each}
              </div>
            {/if}
          </div>
        {/if}
      </div>
    </aside>
  {/if}
</div>

<style>
  .board-view {
    position: relative;
    display: grid;
    grid-template-rows: auto 1fr;
    height: 100%;
    min-height: 0;
    animation: fade var(--t) var(--ease) both;
  }

  .top {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--rule);
  }

  .count {
    color: var(--faint);
    font-size: 11.5px;
  }

  .spacer {
    flex: 1;
  }

  .call {
    padding: 6px 16px;
    background: var(--acid);
    color: var(--on-acid);
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    font-size: 11px;
    animation: pulse 2.4s var(--ease) infinite;
  }

  .board {
    position: relative;
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    min-height: 0;
  }

  /* the line the stages sit on */
  .board::before {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    top: 50px;
    height: 1px;
    background: var(--rule-2);
  }

  .col {
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-right: 1px solid var(--rule);
  }

  .col:last-child {
    border-right: 0;
  }

  header {
    position: relative;
    padding: 14px 14px 18px;
  }

  .no {
    color: var(--faint);
    font-size: 11px;
  }

  .nm {
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--text);
  }

  .nm span:last-child {
    color: var(--faint);
    letter-spacing: 0;
  }

  header .sq {
    position: absolute;
    left: 14px;
    top: 46px;
    background: var(--void);
  }

  .col.on .nm span:first-child {
    color: var(--acid-text);
  }

  .col.on header .sq {
    background: var(--acid);
    border-color: var(--acid);
  }

  .who {
    margin-top: 16px;
    color: var(--faint);
    font-size: 11.5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .sq {
    display: inline-block;
    width: 7px;
    height: 7px;
    border: 1px solid var(--faint);
    flex: none;
  }

  .sq.done {
    background: var(--dim);
    border-color: var(--dim);
  }

  .sq.on {
    background: var(--acid);
    border-color: var(--acid);
  }

  .sq.bad {
    background: var(--red);
    border-color: var(--red);
  }

  .sq.skip {
    border-style: dashed;
    border-color: var(--rule-2);
  }

  .cards {
    flex: 1;
    overflow-y: auto;
    padding: 0 10px 12px;
    display: flex;
    flex-direction: column;
    gap: calc(8px * var(--dense));
  }

  .card {
    display: flex;
    flex-direction: column;
    gap: calc(7px * var(--dense));
    padding: calc(10px * var(--dense)) 11px;
    background: var(--panel);
    border: 1px solid var(--rule);
    text-align: left;
    animation: rise var(--t-slow) var(--ease) both;
    transition:
      border-color var(--t-fast) var(--ease),
      background var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .card:hover {
    border-color: var(--rule-2);
    background: var(--raise);
  }

  .card.sel {
    border-color: var(--rule-2);
    box-shadow: inset 2px 0 0 var(--acid);
  }

  .card.wanting {
    border-color: var(--acid);
  }

  .id {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    color: var(--faint);
    font-size: 11px;
  }

  .from {
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .ti {
    font: 13.5px/1.4 var(--font);
    color: var(--bright);
    overflow-wrap: anywhere;
  }

  .plan {
    font-family: var(--mono);
    font-size: 10.5px;
    color: var(--faint);
  }

  .plan.open {
    color: var(--amber);
  }

  .now {
    font-size: 11.5px;
    color: var(--dim);
    border-left: 1px solid var(--rule-2);
    padding-left: 8px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .st {
    font-size: 11.5px;
    color: var(--dim);
  }

  .st.wants {
    color: var(--acid-text);
  }

  .st.bad {
    color: var(--red);
  }

  .prog {
    display: flex;
    gap: 4px;
  }

  .empty {
    margin: 0;
    border: 1px dashed var(--rule-2);
    padding: 14px 10px;
    color: var(--faint);
    font-size: 11.5px;
    text-align: center;
  }

  /* the task drawer */
  .drawer {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    width: min(560px, 60%);
    display: flex;
    flex-direction: column;
    background: var(--panel);
    border-left: 1px solid var(--rule-2);
    animation: slide-in var(--t) var(--ease) both;
    z-index: 2;
  }

  .head {
    position: relative;
    padding: 16px 20px;
    border-bottom: 1px solid var(--rule);
  }

  .x {
    position: absolute;
    right: 12px;
    top: 12px;
  }

  h2 {
    margin: 6px 0 0;
    padding-right: 28px;
    font: 300 20px/1.25 var(--font);
    color: var(--bright);
    overflow-wrap: anywhere;
  }

  .head .st {
    margin-top: 10px;
    font-size: 12px;
  }

  .acts {
    margin-top: 12px;
    display: flex;
    align-items: center;
    gap: 18px;
  }

  .acts:empty {
    display: none;
  }

  .lnk {
    color: var(--dim);
    border-bottom: 1px solid var(--rule-2);
  }

  .lnk:hover {
    color: var(--bright);
  }

  .body {
    flex: 1;
    overflow-y: auto;
  }

  .sec {
    padding: 16px 20px;
    border-bottom: 1px solid var(--rule);
  }

  .request {
    margin: 8px 0 0;
    font: 13.5px/1.6 var(--font);
    color: var(--text);
    white-space: pre-wrap;
  }

  .stage {
    display: grid;
    grid-template-columns: 18px 1fr;
    gap: 10px;
    margin-top: 12px;
  }

  .stage .sq {
    margin-top: 5px;
  }

  .stage .n {
    font-size: 11px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--dim);
  }

  .stage.on .n {
    color: var(--acid-text);
  }

  .stage.done .n,
  .stage.bad .n {
    color: var(--text);
  }

  .stage .d {
    color: var(--dim);
    font: 12.5px/1.5 var(--font);
  }

  .faint {
    margin: 8px 0 0;
    color: var(--faint);
  }

  .work .messages {
    margin-top: 8px;
  }
</style>
