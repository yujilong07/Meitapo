<!-- The sidebar: search, a new task, what waits for the user and what runs, the projects
     and the chats of no project, the model and the settings. The chosen place is marked by
     a highlight that slides to it. -->
<script lang="ts">
  import Activity from "@lucide/svelte/icons/activity";
  import Bell from "@lucide/svelte/icons/bell";
  import Folder from "@lucide/svelte/icons/folder";
  import Inbox from "@lucide/svelte/icons/inbox";
  import Plus from "@lucide/svelte/icons/plus";
  import Search from "@lucide/svelte/icons/search";
  import Settings from "@lucide/svelte/icons/settings";
  import { tick } from "svelte";
  import { t } from "../../lib/i18n";
  import { go, listed, openCount } from "../../lib/nav.svelte";
  import { place } from "../../lib/slide";
  import { app, notify } from "../../lib/store.svelte";
  import Gauges from "./Gauges.svelte";
  import ModelCard from "./ModelCard.svelte";

  let { onChangeModel }: { onChangeModel: () => void } = $props();

  const waits = $derived(listed().filter((item) => item.group === "wait").length);
  const running = $derived(listed().some((item) => item.group === "work" || item.group === "wait"));

  let nav: HTMLElement | undefined = $state();
  let hl: HTMLElement | undefined = $state();
  let placed = false;

  // The highlight follows the place, and the rows when projects come and go.
  $effect(() => {
    void app.nav;
    void app.projects.length;
    void waits;
    tick().then(() => {
      place(hl, nav?.querySelector(`[data-nav="${CSS.escape(app.nav)}"]`), !placed);
      placed = true;
    });
  });

  // A count that grows bumps once, so a new request for the user is noticed.
  let bump = $state(false);
  let before = 0;
  $effect(() => {
    if (waits > before) {
      bump = true;
      setTimeout(() => (bump = false), 450);
    }
    before = waits;
  });

  function open(place: string) {
    go(place).catch((error) => notify(error));
  }
</script>

<nav class="side" aria-label={t("side.label")}>
  <button class="search" onclick={() => (app.overlay = { kind: "palette" })}>
    <Search size={15} /><span>{t("side.search")}</span><kbd>Ctrl K</kbd>
  </button>
  <button class="new" onclick={() => (app.overlay = { kind: "task" })}><Plus size={16} />{t("side.new")}</button>

  <div class="nav" bind:this={nav}>
    <div class="hl" bind:this={hl}></div>
    <button class="item waits" data-nav="waits" aria-current={app.nav === "waits"} onclick={() => open("waits")}>
      <span class="ic"><Bell size={16} /></span><span class="lb">{t("place.waits")}</span>
      {#if waits}<span class="badge orange" class:bump>{waits}</span>{/if}
    </button>
    <button class="item runs" data-nav="runs" aria-current={app.nav === "runs"} onclick={() => open("runs")}>
      <span class="ic"><Activity size={16} /></span><span class="lb">{t("place.runs")}</span>
      {#if running}<span class="live" title={t("place.runs.live")}></span>{/if}
    </button>

    <h6>
      {t("place.projects")}
      <button title={t("project.new")} aria-label={t("project.new")} onclick={() => (app.overlay = { kind: "project" })}><Plus size={14} /></button>
    </h6>
    {#each app.projects as project (project.id)}
      {@const n = openCount(project.id)}
      <button class="item" data-nav={project.id} aria-current={app.nav === project.id} onclick={() => open(project.id)} title={project.folder}>
        <span class="ic folder"><Folder size={16} /></span><span class="lb">{project.name}</span>
        {#if n}<span class="badge">{n}</span>{/if}
      </button>
    {/each}
    <button class="item" data-nav="loose" aria-current={app.nav === "loose"} onclick={() => open("loose")}>
      <span class="ic"><Inbox size={16} /></span><span class="lb">{t("place.loose")}</span>
    </button>
  </div>

  <Gauges />

  <div class="foot">
    <ModelCard onclick={onChangeModel} />
    <button class="gear" title={t("settings.open")} aria-label={t("settings.open")} onclick={() => (app.overlay = { kind: "settings" })}>
      <Settings size={16} />
    </button>
  </div>
</nav>

<style>
  .side {
    display: flex;
    flex-direction: column;
    min-height: 0;
    padding: 14px 10px 10px;
    background: var(--side);
    border-right: 1px solid var(--separator);
  }

  .search {
    display: flex;
    align-items: center;
    gap: 7px;
    width: 100%;
    height: 30px;
    padding: 0 9px;
    border-radius: var(--r-s);
    background: var(--fill);
    color: var(--tertiary);
    transition: background-color var(--t-fast);
  }

  .search:hover {
    background: var(--fill-2);
  }

  .search span {
    flex: 1;
    text-align: left;
  }

  .new {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    width: 100%;
    height: 32px;
    margin-top: 10px;
    border-radius: var(--r-s);
    background: var(--accent);
    color: var(--on-accent);
    font-weight: 600;
    box-shadow: 0 1px 2px color-mix(in srgb, var(--accent) 40%, transparent);
    transition:
      transform var(--t) var(--ease),
      filter var(--t-fast);
  }

  .new:hover {
    filter: brightness(1.06);
  }

  .new:active {
    transform: scale(0.97);
  }

  .nav {
    position: relative;
    flex: 1;
    margin-top: 14px;
    overflow: auto;
  }

  .hl {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 30px;
    border-radius: var(--r-s);
    background: var(--selected);
    opacity: 0;
    pointer-events: none;
    transition:
      transform var(--t-slow) var(--ease),
      height var(--t-slow) var(--ease);
  }

  h6 {
    display: flex;
    align-items: center;
    margin: 0;
    padding: 14px 8px 5px;
    font-size: 11px;
    font-weight: 600;
    color: var(--tertiary);
  }

  h6 button {
    display: flex;
    margin-left: auto;
    padding: 2px;
    border-radius: 5px;
    color: var(--tertiary);
  }

  h6 button:hover {
    color: var(--label);
    background: var(--fill);
  }

  .item {
    position: relative;
    display: flex;
    align-items: center;
    gap: 9px;
    width: 100%;
    height: 30px;
    padding: 0 8px;
    border-radius: var(--r-s);
    text-align: left;
  }

  .item:hover {
    background: var(--hover);
  }

  .ic {
    display: flex;
    color: var(--secondary);
  }

  .waits .ic {
    color: var(--orange);
  }

  .runs .ic,
  .ic.folder {
    color: var(--accent);
  }

  .lb {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .bump {
    animation: bump 0.45s var(--ease);
  }

  @keyframes bump {
    40% {
      transform: scale(1.25);
    }
  }

  .live {
    width: 7px;
    height: 7px;
    margin-right: 6px;
    border-radius: 50%;
    background: var(--accent);
    animation: live 2s ease-out infinite;
  }

  .foot {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .gear {
    display: flex;
    padding: 6px;
    border-radius: 6px;
    color: var(--tertiary);
  }

  .gear:hover {
    color: var(--label);
    background: var(--fill);
  }
</style>
