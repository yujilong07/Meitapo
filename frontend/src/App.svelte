<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import { onMount } from "svelte";
  import Board from "./components/Board.svelte";
  import ChatView from "./components/ChatView.svelte";
  import NewProject from "./components/NewProject.svelte";
  import NewReview from "./components/NewReview.svelte";
  import ProjectView from "./components/ProjectView.svelte";
  import ReviewView from "./components/ReviewView.svelte";
  import Settings from "./components/Settings.svelte";
  import SetupScreen from "./components/SetupScreen.svelte";
  import Sidebar from "./components/Sidebar.svelte";
  import StatusBar from "./components/StatusBar.svelte";
  import { t } from "./lib/i18n";
  import { app, start } from "./lib/store.svelte";

  let pickingModel = $state(false);
  let before: "projects" | "chats" | "board" | "reviews" = "chats"; // where "back" from the settings returns
  const project = $derived(app.projects.find((p) => p.id === app.project) ?? null);
  const openSettings = () => {
    if (app.mode !== "settings") before = app.mode;
    app.mode = "settings";
  };

  onMount(() => start());

  // Until a model is chosen and installed, setup takes the whole window.
  const blocking = $derived.by(() => {
    const phase = app.runtime?.phase;
    return phase === "detecting" || phase === "needs_setup" || phase === "installing" || phase === "error";
  });
</script>

{#if !app.runtime}
  <div class="splash">
    <span class="word">Meitapo</span>
    <span class="sweep" aria-hidden="true"><span></span></span>
    <p>{t("status.connecting")}</p>
  </div>
{:else}
  <div class="layout">
    {#if app.mode === "settings"}
      <Settings onBack={() => (app.mode = before)} onChangeModel={() => (pickingModel = true)} />
    {:else}
      <Sidebar onChangeModel={() => (pickingModel = true)} onSettings={openSettings} />
      <main class:scroll={app.mode === "reviews"}>
        {#if app.mode === "projects"}
          {#if project}
            {#key project.id}<ProjectView {project} />{/key}
          {:else}
            <div class="scrolling"><NewProject /></div>
          {/if}
        {:else if app.mode === "reviews"}
          {#if app.review}<ReviewView />{:else}<NewReview />{/if}
        {:else if app.mode === "board"}
          <Board />
        {:else}
          <ChatView />
        {/if}
      </main>
    {/if}
    <StatusBar onChangeModel={() => (pickingModel = true)} />
  </div>
  {#if blocking || pickingModel}
    <SetupScreen dismissible={!blocking} onClose={() => (pickingModel = false)} />
  {/if}
{/if}

{#if app.notice}
  <div class="toast" role="alert"><CircleAlert size={16} />{app.notice}</div>
{/if}

<style>
  .layout {
    display: grid;
    grid-template-columns: var(--sidebar) 1fr;
    grid-template-rows: 1fr var(--statusbar);
    height: 100%;
  }

  main {
    min-width: 0;
    min-height: 0;
  }

  main.scroll,
  .scrolling {
    overflow-y: auto;
  }

  .scrolling {
    height: 100%;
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
