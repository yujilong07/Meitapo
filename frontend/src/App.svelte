<script lang="ts">
  import { onMount } from "svelte";
  import ChatView from "./components/ChatView.svelte";
  import NewReview from "./components/NewReview.svelte";
  import ReviewView from "./components/ReviewView.svelte";
  import SetupScreen from "./components/SetupScreen.svelte";
  import Sidebar from "./components/Sidebar.svelte";
  import StatusBar from "./components/StatusBar.svelte";
  import { t } from "./lib/i18n";
  import { app, start } from "./lib/store.svelte";

  let pickingModel = $state(false);

  onMount(() => start());

  // Until a model is chosen and installed, setup takes the whole window.
  const blocking = $derived.by(() => {
    const phase = app.runtime?.phase;
    return phase === "detecting" || phase === "needs_setup" || phase === "installing" || phase === "error";
  });
</script>

{#if !app.runtime}
  <div class="splash">
    <img src="./icon.svg" alt="" />
    <p>{t("status.connecting")}</p>
  </div>
{:else}
  <div class="layout">
    <Sidebar onChangeModel={() => (pickingModel = true)} />
    <main class:scroll={app.mode === "reviews"}>
      {#if app.mode === "reviews"}
        {#if app.review}<ReviewView />{:else}<NewReview />{/if}
      {:else}
        <ChatView />
      {/if}
    </main>
    <StatusBar onChangeModel={() => (pickingModel = true)} />
  </div>
  {#if blocking || pickingModel}
    <SetupScreen dismissible={!blocking} onClose={() => (pickingModel = false)} />
  {/if}
{/if}

{#if app.notice}
  <div class="toast" role="alert">{app.notice}</div>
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

  main.scroll {
    overflow-y: auto;
  }

  .splash {
    height: 100%;
    display: grid;
    place-content: center;
    justify-items: center;
    gap: 14px;
    color: var(--muted);
  }

  .splash img {
    width: 64px;
    height: 64px;
    animation: pulse 1.6s ease-in-out infinite;
  }

  @keyframes pulse {
    50% {
      opacity: 0.55;
      transform: scale(0.96);
    }
  }

  .toast {
    position: fixed;
    bottom: calc(var(--statusbar) + 16px);
    left: 50%;
    transform: translateX(-50%);
    max-width: min(560px, 90vw);
    padding: 10px 16px;
    border-radius: var(--radius);
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-left: 3px solid var(--err);
    box-shadow: var(--shadow);
    z-index: 50;
  }
</style>
