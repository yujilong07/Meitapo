<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import { onMount } from "svelte";
  import NewProject from "./components/NewProject.svelte";
  import NewReview from "./components/NewReview.svelte";
  import ProjectMemory from "./components/ProjectMemory.svelte";
  import GitHistory from "./components/history/GitHistory.svelte";
  import Running from "./components/running/Running.svelte";
  import Sent from "./components/sent/Sent.svelte";
  import Settings from "./components/Settings.svelte";
  import SetupScreen from "./components/SetupScreen.svelte";
  import ModelStore from "./components/ModelStore.svelte";
  import Alerts from "./components/shell/Alerts.svelte";
  import NewTask from "./components/shell/NewTask.svelte";
  import IssueDraft from "./components/shell/IssueDraft.svelte";
  import PreviewSheet from "./components/shell/PreviewSheet.svelte";
  import PullSheet from "./components/shell/PullSheet.svelte";
  import Palette from "./components/shell/Palette.svelte";
  import Sidebar from "./components/shell/Sidebar.svelte";
  import TaskList from "./components/shell/TaskList.svelte";
  import WorkPane from "./components/shell/WorkPane.svelte";
  import Sheet from "./components/ui/Sheet.svelte";
  import Splitter from "./components/ui/Splitter.svelte";
  import { PANES, look, movePane, setLook, uiScale } from "./lib/appearance.svelte";
  import { t } from "./lib/i18n";
  import { pop } from "./lib/motion";
  import { chooseStart, keepPlace } from "./lib/nav.svelte";
  import { app, notify, start } from "./lib/store.svelte";

  let pickingModel = $state(false);

  // The work pane keeps at least this much. In a narrow window the sidebar and then the task list
  // give way to it; below the sum of all the minimums the page scrolls sideways instead of squeezing
  // the work pane (a window can be narrower than its minimum size where the system does not keep it).
  const WORK_MIN = 360;
  const MIN_WIDTH = PANES.sidebar.min + PANES.list.min + WORK_MIN;
  let viewport = $state(innerWidth);
  const room = $derived(viewport / uiScale()); // the window's width in the interface's own pixels
  const sidebarWidth = $derived(
    Math.max(PANES.sidebar.min, Math.min(look.sidebar_width, room - PANES.list.min - WORK_MIN)),
  );
  const listMax = $derived(Math.max(PANES.list.min, Math.min(PANES.list.max, room - sidebarWidth - WORK_MIN)));
  const listWidth = $derived(Math.min(look.list_width, listMax));
  const close = () => (app.overlay = null);
  const changeModel = () => {
    close();
    pickingModel = true;
  };

  onMount(() => start());

  // Until a model is chosen and installed, setup takes the whole window.
  const blocking = $derived.by(() => {
    const phase = app.runtime?.phase;
    return phase === "detecting" || phase === "needs_setup" || phase === "installing" || phase === "error";
  });

  // Where the window opens, once the core has sent its state.
  let started = false;
  $effect(() => {
    if (!app.loaded || started) return;
    started = true;
    chooseStart().catch(notify);
  });

  // A place or task the core removed is left.
  $effect(() => {
    void app.chats;
    void app.reviews;
    void app.projects;
    void app.tasks;
    if (started) keepPlace();
  });

  function keydown(event: KeyboardEvent) {
    const mod = event.ctrlKey || event.metaKey;
    if (!mod || blocking) return;
    const key = event.key.toLowerCase();
    if (key === "k" || key === "л") app.overlay = { kind: "palette" };
    else if (key === "n" || key === "т") app.overlay = { kind: "task" };
    else if (key === "," || key === "б") app.overlay = { kind: "settings" };
    else return;
    event.preventDefault();
  }

  let confirming = $state(false);
  async function confirmed(run: () => Promise<unknown>) {
    confirming = true;
    try {
      await run();
      close();
    } catch (error) {
      notify(error);
    } finally {
      confirming = false;
    }
  }
</script>

<svelte:window onkeydown={keydown} bind:innerWidth={viewport} />

{#if !app.runtime}
  <div class="splash">
    <span class="word">Meitapo</span>
    <span class="sweep" aria-hidden="true"><span></span></span>
    <p>{t("status.connecting")}</p>
  </div>
{:else}
  <div class="app" style:--sidebar-w="{sidebarWidth}px" style:--list-w="{listWidth}px" style:min-width="{MIN_WIDTH}px">
    <Sidebar onChangeModel={changeModel} />
    <TaskList />
    <WorkPane />
    <Splitter
      value={sidebarWidth}
      min={PANES.sidebar.min}
      max={Math.max(PANES.sidebar.min, Math.min(PANES.sidebar.max, room - listWidth - WORK_MIN))}
      fallback={PANES.sidebar.fallback}
      at="var(--sidebar-w)"
      label={t("split.sidebar")}
      onmove={(width) => movePane("sidebar_width", width)}
      onend={(width) => setLook("sidebar_width", width).catch(notify)}
    />
    <Splitter
      value={listWidth}
      min={PANES.list.min}
      max={listMax}
      fallback={PANES.list.fallback}
      at="calc(var(--sidebar-w) + var(--list-w))"
      label={t("split.list")}
      onmove={(width) => movePane("list_width", width)}
      onend={(width) => setLook("list_width", width).catch(notify)}
    />
  </div>

  {#if app.overlay?.kind === "settings"}
    <div class="layer" transition:pop={{ y: 0, scale: 0.985, duration: 360 }}>
      <Settings onBack={close} onChangeModel={changeModel} section={app.overlay.section} />
    </div>
  {:else if app.overlay?.kind === "history"}
    {@const id = app.overlay.project}
    {@const project = app.projects.find((p) => p.id === id)}
    {#if project}
      <div class="layer" transition:pop={{ y: 0, scale: 0.985, duration: 360 }}><GitHistory {project} onclose={close} /></div>
    {/if}
  {:else if app.overlay?.kind === "running"}
    {@const id = app.overlay.project}
    {@const project = app.projects.find((p) => p.id === id)}
    {#if project}
      <div class="layer" transition:pop={{ y: 0, scale: 0.985, duration: 360 }}><Running {project} onclose={close} /></div>
    {/if}
  {:else if app.overlay?.kind === "sent"}
    <div class="layer" transition:pop={{ y: 0, scale: 0.985, duration: 360 }}><Sent onclose={close} /></div>
  {:else if app.overlay?.kind === "palette"}
    <Palette onclose={close} onChangeModel={changeModel} />
  {:else if app.overlay?.kind === "task"}
    <NewTask onclose={close} text={app.overlay.text} />
  {:else if app.overlay?.kind === "memory"}
    {@const id = app.overlay.project}
    {@const project = app.projects.find((p) => p.id === id)}
    {#if project}<ProjectMemory {project} onclose={close} />{/if}
  {:else if app.overlay?.kind === "issue"}
    <IssueDraft
      task={app.overlay.task}
      feature={app.overlay.feature}
      review={app.overlay.review}
      finding={app.overlay.finding}
      target={app.overlay.target ?? "github"}
      onclose={close}
    />
  {:else if app.overlay?.kind === "pull"}
    <PullSheet task={app.overlay.task} feature={app.overlay.feature} onclose={close} />
  {:else if app.overlay?.kind === "preview"}
    <PreviewSheet project={app.overlay.project} onclose={close} />
  {:else if app.overlay?.kind === "project"}
    <NewProject onclose={close} />
  {:else if app.overlay?.kind === "review"}
    <NewReview folder={app.overlay.folder} onclose={close} />
  {:else if app.overlay?.kind === "confirm"}
    {@const ask = app.overlay}
    <Sheet title={ask.title} text={ask.text} onclose={close}>
      <div class="footer">
        <span class="sp"></span>
        <button class="btn" onclick={close}>{t("sheet.cancel")}</button>
        <button class="btn danger-fill" disabled={confirming} onclick={() => confirmed(ask.run)}>{ask.action}</button>
      </div>
    </Sheet>
  {/if}

  {#if blocking}
    <SetupScreen dismissible={false} onClose={() => (pickingModel = false)} />
  {:else if pickingModel}
    <ModelStore onClose={() => (pickingModel = false)} />
  {/if}
{/if}

{#if app.runtime}
  <Alerts />
{/if}

{#if app.notice}
  <div class="toast" role="alert"><CircleAlert size={16} />{app.notice}</div>
{/if}

<style>
  .app {
    position: relative;
    display: grid;
    grid-template-columns: var(--sidebar-w) var(--list-w) minmax(0, 1fr);
    height: 100%;
  }

  /* what takes the whole window: the settings, a project's history */
  .layer {
    position: fixed;
    inset: 0;
    z-index: 20;
    background: var(--window);
  }

  .splash {
    height: 100%;
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 14px;
    color: var(--secondary);
    animation: fade var(--t-slow) var(--ease-out) both;
  }

  .splash p {
    margin: 0;
  }

  .word {
    font-size: 20px;
    font-weight: 650;
    letter-spacing: -0.02em;
    color: var(--label);
  }

  .sweep {
    position: relative;
    display: block;
    width: 120px;
    height: 3px;
    border-radius: 2px;
    background: var(--fill);
    overflow: hidden;
  }

  .sweep span {
    position: absolute;
    inset: 0;
    width: 33%;
    border-radius: 2px;
    background: var(--accent);
    animation: sweep 1.3s var(--ease) infinite;
  }

  /* an error said in one line, at the top, as the toasts of the design */
  .toast {
    position: fixed;
    top: 16px;
    left: 50%;
    z-index: 50;
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: min(560px, 90vw);
    padding: 9px 16px 9px 14px;
    border-radius: 20px;
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
    transform: translateX(-50%);
    animation: toast var(--t-slow) var(--ease) both;
  }

  .toast :global(svg) {
    flex: none;
    color: var(--red);
  }

  @keyframes toast {
    from {
      opacity: 0;
      transform: translate(-50%, -12px);
    }
  }
</style>
