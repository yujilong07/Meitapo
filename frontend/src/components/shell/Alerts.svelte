<!-- The popups of tasks that ended or wait for the user (lib/alerts.svelte.ts, decision 71):
     banners at the top right, the newest at the bottom of the stack, each opening its task.
     An approval stays while its task waits; the others leave after a while once seen. -->
<script lang="ts">
  import BellRing from "@lucide/svelte/icons/bell-ring";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import GitMerge from "@lucide/svelte/icons/git-merge";
  import MessageCircleQuestion from "@lucide/svelte/icons/message-circle-question-mark";
  import X from "@lucide/svelte/icons/x";
  import type { Component } from "svelte";
  import { flip } from "svelte/animate";
  import { alerts, dismiss, type Alert, type AlertKind } from "../../lib/alerts.svelte";
  import { t, tx } from "../../lib/i18n";
  import { pop, still } from "../../lib/motion";
  import { chatKey, reveal } from "../../lib/nav.svelte";
  import { app, notify } from "../../lib/store.svelte";

  const ICONS: Record<AlertKind, Component> = {
    approval: BellRing,
    done: CircleCheck,
    question: MessageCircleQuestion,
    report: CircleAlert,
    error: CircleAlert,
    pull_merged: GitMerge,
    pull_stopped: CircleAlert,
  };

  function open(alert: Alert) {
    if (!alert.sticky) dismiss(alert.id); // an approval leaves once it is answered
    if (alert.pullId) {
      app.overlay = { kind: "settings", section: "integrations" }; // a pull request: the list of them
      return;
    }
    app.overlay = null;
    reveal(chatKey(alert.chatId)).catch(notify);
  }
</script>

<div class="alerts" role="region" aria-label={t("alert.region")} aria-live="polite">
  {#each alerts as alert (alert.id)}
    {@const Icon = ICONS[alert.kind]}
    <div class="alert {alert.kind}" animate:flip={{ duration: still() ? 0 : 260 }} transition:pop={{ y: -12, scale: 0.96 }}>
      <button class="body" title={t("alert.open")} onclick={() => open(alert)}>
        <span class="icon" aria-hidden="true"><Icon size={17} /></span>
        <span class="text">
          <b>{tx(`alert.${alert.kind}`)}</b>
          {#if alert.task}<span class="task">{alert.task}</span>{/if}
        </span>
      </button>
      <button class="close" title={t("alert.dismiss")} aria-label={t("alert.dismiss")} onclick={() => dismiss(alert.id)}>
        <X size={12} />
      </button>
    </div>
  {/each}
</div>

<style>
  .alerts {
    position: fixed;
    top: 14px;
    right: 14px;
    z-index: 45; /* over the settings and sheets, under an error toast */
    display: flex;
    flex-direction: column;
    gap: 8px;
    width: min(360px, calc(100vw - 28px));
    pointer-events: none; /* only the banners take clicks */
  }

  .alert {
    position: relative;
    pointer-events: auto;
    border-radius: 16px;
    background: color-mix(in srgb, var(--card) 92%, transparent);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
  }

  .body {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    padding: 11px 34px 11px 12px;
    border: 0;
    border-radius: inherit;
    background: none;
    color: var(--label);
    font: inherit;
    text-align: left;
    cursor: pointer;
    transition: background var(--t-fast) var(--ease);
  }

  .body:hover {
    background: var(--hover);
  }

  .body:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .icon {
    flex: none;
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    border-radius: 10px;
    background: var(--accent-soft);
    color: var(--accent);
  }

  .done .icon,
  .pull_merged .icon {
    background: var(--green-soft);
    color: var(--green);
  }

  .approval .icon,
  .report .icon,
  .pull_stopped .icon {
    background: var(--orange-soft);
    color: var(--orange);
  }

  .error .icon {
    background: var(--red-soft);
    color: var(--red);
  }

  .text {
    display: grid;
    gap: 2px;
    min-width: 0;
  }

  .text b {
    font-weight: 600;
  }

  .task {
    overflow: hidden;
    color: var(--secondary);
    font-size: 0.93em;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .close {
    position: absolute;
    top: 8px;
    right: 8px;
    display: grid;
    place-items: center;
    width: 20px;
    height: 20px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: var(--fill);
    color: var(--secondary);
    cursor: pointer;
    opacity: 0;
    transition: opacity var(--t-fast) var(--ease);
  }

  .alert:hover .close,
  .close:focus-visible {
    opacity: 1;
  }
</style>
