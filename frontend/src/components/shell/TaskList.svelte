<!-- The list of the chosen place: its tasks by group (waiting for you, running, queued, not
     started, finished by day), or a project's tasks as a board. Rows move to their new place
     when a task changes group; the open one is marked by a highlight that slides. -->
<script lang="ts">
  import Activity from "@lucide/svelte/icons/activity";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Ellipsis from "@lucide/svelte/icons/ellipsis";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import GitCompare from "@lucide/svelte/icons/git-compare";
  import GitGraph from "@lucide/svelte/icons/git-graph";
  import MonitorPlay from "@lucide/svelte/icons/monitor-play";
  import NotebookPen from "@lucide/svelte/icons/notebook-pen";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Plus from "@lucide/svelte/icons/plus";
  import Trash from "@lucide/svelte/icons/trash-2";
  import { tick } from "svelte";
  import { flip } from "svelte/animate";
  import { quintOut } from "svelte/easing";
  import { t, tf, tx } from "../../lib/i18n";
  import { fade, still } from "../../lib/motion";
  import { day, grouped, itemsOf, listed, placeProject, select, stamp, startTask } from "../../lib/nav.svelte";
  import type { Item } from "../../lib/nav.svelte";
  import { place } from "../../lib/slide";
  import { app, deleteProject, notify, openProjectFolder, renameProject } from "../../lib/store.svelte";
  import { composing, focusSelect } from "../../lib/focus";
  import Menu from "../ui/Menu.svelte";
  import type { MenuItem } from "../ui/Menu.svelte";
  import Segmented from "../ui/Segmented.svelte";
  import Glyph from "./Glyph.svelte";

  const project = $derived(placeProject());
  const list = $derived(itemsOf(app.nav, listed()));
  // how many of the place's tasks are in each group: the header says it, in the groups there are
  const counts = $derived(
    (["wait", "work", "queue", "new", "done"] as const).map((group) => ({ group, n: list.filter((i) => i.group === group).length })).filter((c) => c.n > 0),
  );
  const groups = $derived(grouped(list));
  const cross = $derived(!project && app.nav !== "loose"); // rows from several projects say whose
  const ready = $derived(app.runtime?.phase === "ready");

  let doneOpen = $state(true);

  // One flat list (group heads, day labels, rows), so a row moves smoothly between groups.
  type Entry = { key: string; head?: string; count?: number; want?: boolean; fold?: boolean; day?: string; item?: Item };
  const entries = $derived.by((): Entry[] => {
    const out: Entry[] = [];
    for (const { group, items } of groups) {
      out.push({ key: `g:${group}`, head: tx(`list.group.${group}`), count: items.length, want: group === "wait", fold: group === "done" });
      if (group === "done" && !doneOpen) continue;
      let seen = "";
      for (const item of items) {
        if (group === "done" && day(item) !== seen) {
          seen = day(item);
          out.push({ key: `d:${seen}`, day: tx(`list.day.${seen}`) });
        }
        out.push({ key: item.key, item });
      }
    }
    return out;
  });

  const title = $derived(project ? project.name : tx(`place.${app.nav}`));
  const sub = $derived(project ? project.folder : tx(`place.${app.nav}.sub`));

  // -- the highlight on the open task ---------------------------------------------
  let rows: HTMLElement | undefined = $state();
  let hl: HTMLElement | undefined = $state();
  let shownPlace = "";

  $effect(() => {
    void app.sel;
    void entries;
    void app.view;
    const instant = shownPlace !== app.nav;
    shownPlace = app.nav;
    const at = () => rows?.querySelector(`[data-key="${CSS.escape(app.sel ?? "")}"]`);
    // A row that changes size (density, text size) takes the highlight with it. The
    // observer only fixes a highlight that no longer fits, so its first call (right after
    // observe) does not cut a slide short.
    const sized = new ResizeObserver(() => {
      const row = at();
      if (row instanceof HTMLElement && hl && hl.style.height !== `${row.offsetHeight}px`) place(hl, row, true);
    });
    const watch = () => {
      sized.disconnect();
      const row = at();
      if (row) sized.observe(row, { box: "border-box" }); // density changes padding only
    };
    // What comes or goes above the row (a row that has left) moves it without changing its size.
    const moved = new MutationObserver(() => place(hl, at()));
    tick().then(() => {
      place(hl, at(), instant);
      watch();
      if (rows) moved.observe(rows, { childList: true, subtree: true });
    });
    // rows that moved finish their slide later: follow them there (and watch the row that
    // stayed, not one that was leaving)
    const later = setTimeout(() => {
      place(hl, at());
      watch();
    }, 460);
    return () => {
      clearTimeout(later);
      sized.disconnect();
      moved.disconnect();
    };
  });

  // -- the project's menu and its name ----------------------------------------------
  let menuFor: HTMLElement | null = $state(null);
  let naming = $state<string | null>(null);

  const menu = $derived.by((): MenuItem[] => {
    if (!project) return [];
    const p = project;
    // The instruction file is offered by the banner above the list when it is missing, not here.
    const items: MenuItem[] = [
      { icon: GitCompare, label: t("project.menu.review"), run: () => (app.overlay = { kind: "review", folder: p.path }) },
      { icon: NotebookPen, label: t("project.menu.memory"), run: () => (app.overlay = { kind: "memory", project: p.id }) },
      { icon: GitGraph, label: t("project.menu.history"), run: () => (app.overlay = { kind: "history", project: p.id }) },
      { icon: Activity, label: t("project.menu.running"), run: () => (app.overlay = { kind: "running", project: p.id }) },
      { icon: MonitorPlay, label: t("project.menu.preview"), run: () => (app.overlay = { kind: "preview", project: p.id }) },
      { icon: FolderOpen, label: t("project.open"), run: () => openProjectFolder(p.id).catch(notify) },
    ];
    items.push(
      "-",
      { icon: Pencil, label: t("project.rename"), run: () => (naming = p.name) },
      {
        icon: Trash,
        label: t("project.menu.remove"),
        danger: true,
        run: () =>
          (app.overlay = {
            kind: "confirm",
            title: tf("project.remove.title", { name: p.name }),
            text: t("project.remove.text"),
            action: t("project.remove.action"),
            run: () => deleteProject(p.id),
          }),
      },
    );
    return items;
  });

  function rename() {
    const name = naming?.trim();
    naming = null;
    if (project && name && name !== project.name) renameProject(project.id, name).catch(notify);
  }

  function composeAgents() {
    if (project) startTask(t("project.instructions.request"), project.id).catch(notify);
  }

  function open(item: Item) {
    select(item.key).catch(notify);
  }

  // -- the board: the same tasks by stage --------------------------------------------
  type Column = "queued" | "running" | "checking" | "supervisor" | "done";
  const COLUMNS: Column[] = ["queued", "running", "checking", "supervisor", "done"];

  function column(item: Item): Column {
    if (item.group === "queue" || item.group === "new") return "queued";
    if (item.group === "done") return "done";
    const task = item.task;
    if (!task) return "running"; // a review under way
    if (task.stage === "checking" || task.waiting_in === "checking") return "checking";
    if (task.stage === "reviewing") return "supervisor";
    return "running";
  }

  const board = $derived(COLUMNS.map((col) => ({ col, items: groups.flatMap((g) => g.items).filter((item) => column(item) === col) })));

  function fromBoard(item: Item) {
    app.view = "list";
    open(item);
  }
</script>

<section class="list">
  <header>
    <div class="row">
      {#if naming !== null}
        <input
          class="inp rename"
          bind:value={naming}
          use:focusSelect
          aria-label={t("project.rename")}
          onkeydown={(e) => (e.key === "Enter" && !composing(e) ? rename() : e.key === "Escape" ? (naming = null) : null)}
          onblur={rename}
        />
      {:else}
        <h1 title={title}>{title}</h1>
      {/if}
      <button class="round" title={t("list.new.here")} aria-label={t("list.new.here")} onclick={() => (app.overlay = { kind: "task" })}><Plus size={17} /></button>
      {#if project}
        <button class="round" title={t("project.menu")} aria-label={t("project.menu")} onclick={(e) => (menuFor = e.currentTarget)}><Ellipsis size={17} /></button>
      {/if}
    </div>
    <div class="sub">
      <span>{sub}</span>
      {#if project?.instructions}<span class="faint" title={t("project.instructions.used")}>· {project.instructions}</span>{/if}
    </div>
    {#if counts.length}
      <div class="counts">
        {#each counts as c (c.group)}
          <span class="count {c.group}"><b>{c.n}</b>{tx(`list.group.${c.group}`)}</span>
        {/each}
      </div>
    {/if}
    {#if project}
      <div class="seg">
        <Segmented options={["list", "board"] as const} value={app.view} label={(v) => tx(`list.view.${v}`)} onpick={(v) => (app.view = v)} />
      </div>
    {/if}
  </header>

  {#key app.nav}
    <div class="tasks" bind:this={rows}>
      {#if project && project.exists && !project.instructions}
        <div class="banner">
          <b>{t("project.instructions.missing")}</b>
          {t("project.instructions.offer")}
          <div class="acts"><button class="btn primary small" disabled={!ready} onclick={composeAgents}>{t("project.instructions.write")}</button></div>
        </div>
      {/if}

      {#if project && app.view === "board"}
        {#each board as { col, items } (col)}
          {@const busy = col !== "queued" && col !== "done" && items.length > 0}
          {@const shown = col === "done" ? items.slice(0, 3) : items}
          <div class="col" class:on={busy}>
            <h5>{tx(`board.col.${col}`)} <span class="n">{items.length}</span><span class="d">{tx(`board.col.${col}.who`)}</span></h5>
            {#each shown as item (item.key)}
              <button class="bcard" onclick={() => fromBoard(item)}><b>{item.title}</b>{#if item.why}<span class={item.tone}>{item.why}</span>{/if}</button>
            {:else}
              <div class="bcard none">{t("board.empty")}</div>
            {/each}
            {#if items.length > shown.length}
              <button class="bcard none" onclick={() => (app.view = "list")}>{tf("list.board.more", { n: String(items.length - shown.length) })}</button>
            {/if}
          </div>
        {/each}
      {:else if entries.length === 0}
        <div class="empty">
          <b>{tx(`list.empty.${project ? "project" : app.nav}`)}</b>
          {tx(`list.empty.${project ? "project" : app.nav}.text`)}
          <br />
          <button class="btn primary" onclick={() => (app.overlay = { kind: "task" })}><Plus size={14} />{t("side.new")}</button>
        </div>
      {:else}
        <div class="hl" bind:this={hl}></div>
        {#each entries as entry (entry.key)}
          <!-- rows fade in and out; the rows around them slide to their new places (flip), so
               every row's place is final at once and the highlight can follow it -->
          <div class="entry" animate:flip={{ duration: still() ? 0 : 400, easing: quintOut }} transition:fade={{ duration: 200 }}>
            {#if entry.item}
              {@const item = entry.item}
              {@const why = cross ? [item.project?.name ?? t("place.loose"), item.why].filter(Boolean).join(" · ") : item.why}
              <button class="task" class:sel={item.key === app.sel} data-key={item.key} onclick={() => open(item)}>
                <Glyph kind={item.glyph} />
                <span class="ti">{item.title}</span>
                <span class="ag">{stamp(item)}</span>
                {#if why}<span class="why {item.tone}">{why}</span>{/if}
              </button>
            {:else if entry.head && entry.fold}
              <button class="grp" class:closed={!doneOpen} aria-expanded={doneOpen} onclick={() => (doneOpen = !doneOpen)}>
                {entry.head} <span class="n">{entry.count}</span><span class="chev"><ChevronDown size={12} /></span>
              </button>
            {:else if entry.head}
              <div class="grp" class:want={entry.want}>{entry.head} <span class="n">{entry.count}</span></div>
            {:else}
              <div class="day">{entry.day}</div>
            {/if}
          </div>
        {/each}
      {/if}
    </div>
  {/key}
</section>

{#if menuFor}
  <Menu anchor={menuFor} items={menu} onclose={() => (menuFor = null)} />
{/if}

<style>
  .list {
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    background: var(--list);
    border-right: 1px solid var(--separator);
  }

  header {
    padding: 18px 16px 12px;
  }

  .row {
    display: flex;
    align-items: center;
    gap: 4px;
  }

  h1 {
    flex: 1;
    min-width: 0;
    margin: 0;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.02em;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .rename {
    flex: 1;
    height: 32px;
    font-size: 17px;
    font-weight: 600;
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

  .sub {
    display: flex;
    gap: 6px;
    margin-top: 2px;
    overflow: hidden;
    color: var(--secondary);
    font-size: 12px;
    white-space: nowrap;
  }

  .sub span:first-child {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .counts {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }

  .count {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 22px;
    padding: 0 9px;
    border-radius: 11px;
    background: var(--fill);
    color: var(--secondary);
    font-size: 11.5px;
    animation: fade var(--t) var(--ease) both;
  }

  .count b {
    font-weight: 650;
    color: var(--label);
    font-variant-numeric: tabular-nums;
  }

  .count.wait {
    background: var(--orange-soft);
    color: var(--orange);
  }

  .count.wait b,
  .count.work b {
    color: inherit;
  }

  .count.work {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .seg {
    margin-top: 12px;
  }

  .banner {
    margin: 2px 0 6px;
    padding: 10px 12px;
    border-radius: var(--r-m);
    background: var(--accent-soft);
    font-size: 12.5px;
    line-height: 1.45;
  }

  .banner b {
    font-weight: 600;
  }

  .banner .acts {
    display: flex;
    gap: 8px;
    margin-top: 8px;
  }

  .tasks {
    position: relative;
    flex: 1;
    overflow: auto;
    padding: 0 8px 24px;
  }

  .hl {
    position: absolute;
    top: 0;
    left: 8px;
    right: 8px;
    height: 52px;
    border-radius: var(--r-m);
    background: var(--accent);
    opacity: 0;
    pointer-events: none;
    transition:
      transform var(--t-slow) var(--ease),
      height var(--t-slow) var(--ease),
      opacity var(--t);
  }

  .grp {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding: calc(14px * var(--dense)) 8px 5px;
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
    text-align: left;
  }

  .grp .n {
    color: var(--tertiary);
    font-weight: 500;
  }

  .grp .chev {
    display: flex;
    margin-left: auto;
    color: var(--tertiary);
    transition: transform var(--t) var(--ease);
  }

  .grp.closed .chev {
    transform: rotate(-90deg);
  }

  .grp.want {
    color: var(--orange);
  }

  .day {
    padding: 8px 10px 3px;
    font-size: 11px;
    color: var(--tertiary);
  }

  .task {
    position: relative;
    display: grid;
    grid-template-columns: 18px 1fr auto;
    column-gap: 9px;
    align-items: center;
    width: 100%;
    padding: calc(8px * var(--dense)) 10px;
    border-radius: var(--r-m);
    text-align: left;
    transition: color var(--t);
  }

  .task:hover:not(.sel) {
    background: var(--hover);
  }

  .ti {
    font-weight: 550;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .ag {
    font-size: 11.5px;
    color: var(--tertiary);
    font-variant-numeric: tabular-nums;
  }

  .why {
    grid-column: 2 / 4;
    font-size: 12px;
    color: var(--secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .why.want {
    color: var(--orange);
  }

  .why.bad {
    color: var(--red);
  }

  .why.run {
    color: var(--accent);
  }

  .task.sel {
    color: var(--on-accent);
  }

  .task.sel .ag,
  .task.sel .why {
    color: color-mix(in srgb, var(--on-accent) 82%, transparent);
  }

  .empty {
    margin: 40px 20px;
    text-align: center;
    color: var(--secondary);
    font-size: 12.5px;
    line-height: 1.5;
  }

  .empty b {
    display: block;
    margin-bottom: 4px;
    color: var(--label);
    font-size: 14px;
    font-weight: 600;
  }

  .empty .btn {
    margin-top: 12px;
  }

  /* the board */
  .col {
    margin-bottom: 14px;
  }

  .col h5 {
    display: flex;
    align-items: center;
    gap: 7px;
    margin: 0;
    padding: 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
  }

  .col h5 .n {
    color: var(--tertiary);
    font-weight: 500;
  }

  .col h5 .d {
    margin-left: auto;
    font-size: 11.5px;
    font-weight: 400;
    color: var(--tertiary);
  }

  .col.on h5 {
    color: var(--accent);
  }

  .bcard {
    display: block;
    width: 100%;
    margin-bottom: 6px;
    padding: 10px 12px;
    border-radius: var(--r-m);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow);
    text-align: left;
    transition: border-color var(--t-fast);
  }

  .bcard:hover {
    border-color: var(--fill-2);
  }

  .bcard b {
    display: block;
    font-weight: 550;
  }

  .bcard span {
    font-size: 12px;
    color: var(--secondary);
  }

  .bcard span.want {
    color: var(--orange);
  }

  .bcard span.run {
    color: var(--accent);
  }

  .bcard span.bad {
    color: var(--red);
  }

  .bcard.none {
    background: none;
    border: 1px dashed var(--fill-2);
    box-shadow: none;
    color: var(--tertiary);
    text-align: center;
    font-size: 12px;
  }
</style>
