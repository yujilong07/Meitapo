<script lang="ts">
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import Brain from "@lucide/svelte/icons/brain";
  import Folder from "@lucide/svelte/icons/folder";
  import Square from "@lucide/svelte/icons/square";
  import { t } from "../lib/i18n";
  import { placeProject, startTask } from "../lib/nav.svelte";
  import { app, notify, send, setThinking, stop } from "../lib/store.svelte";

  let text = $state("");
  let input: HTMLTextAreaElement | undefined = $state();

  const phase = $derived(app.runtime?.phase);
  const ready = $derived(phase === "ready");
  // The chat has work under way: streaming, or a task running a command, checking,
  // under review or waiting for an approval (no message streams then, but it can stop).
  const busy = $derived(
    (app.current?.messages.some((m) => m.status === "streaming") ?? false) ||
      app.tasks.some((t) => t.chat_id === app.current?.id && t.stage !== "done" && t.stage !== "stopped"),
  );
  // Something runs (here or in another chat): what is sent now waits its turn.
  const queues = $derived(app.tasks.some((t) => t.stage !== "done" && t.stage !== "stopped"));
  const thinking = $derived(app.settings?.thinking ?? false);
  const folders = $derived(app.settings?.workspaces ?? []);
  const placeholder = $derived(
    ready
      ? t("composer.placeholder")
      : phase === "loading" || phase === "measuring" || phase === "installing"
        ? t("composer.placeholder.loading")
        : t("composer.placeholder.offline"),
  );

  // Grow with the text, up to a limit.
  $effect(() => {
    void text;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 220)}px`;
  });

  // Focus the input when the model becomes ready or another chat opens.
  $effect(() => {
    void app.current?.id;
    if (ready) input?.focus();
  });

  async function submit() {
    const value = text.trim();
    if (!value || !ready) return; // while the model works, it joins the queue
    text = "";
    try {
      // In an open chat, a request there; with none open, a new task in the place shown.
      if (app.current) await send(value);
      else await startTask(value, placeProject()?.id ?? null);
    } catch (error) {
      text = value;
      notify(error);
    }
  }

  function onKeydown(event: KeyboardEvent) {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  }
</script>

<div class="wrap">
  <div class="composer" class:disabled={!ready}>
    <span class="gt" aria-hidden="true">›</span>
    <textarea
      bind:this={input}
      bind:value={text}
      rows="1"
      {placeholder}
      disabled={!ready}
      onkeydown={onKeydown}
    ></textarea>
    <div class="actions">
      <button
        class="toggle"
        class:on={thinking}
        title={thinking ? t("composer.thinking.on") : t("composer.thinking.off")}
        onclick={() => setThinking(!thinking).catch((e) => notify(e))}
      >
        <Brain size={15} />
        {t("composer.thinking")}
      </button>
      {#if folders.length}
        <span class="folders" title={folders.map((f) => `${f.path} (${f.access})`).join("\n")}>
          <Folder size={14} />
          {t("composer.tools")}: {folders.length}
        </span>
      {/if}
      <span class="spacer"></span>
      {#if busy && !text.trim()}
        <button class="send stop" title={t("composer.stop")} onclick={() => stop()}>
          <Square size={10} fill="currentColor" />
          {t("composer.stop")}
        </button>
      {:else}
        <button class="send" title={t("composer.send")} disabled={!ready || !text.trim()} onclick={submit}>
          {queues ? t("composer.queue") : t("composer.go")}
          <ArrowUp size={14} />
        </button>
      {/if}
    </div>
  </div>
</div>

<style>
  .wrap {
    padding: 0 28px 18px;
  }

  .composer {
    display: grid;
    grid-template-columns: 18px 1fr;
    max-width: var(--content);
    margin: 0 auto;
    padding: 14px 0 0;
    border-top: 1px solid var(--rule-2);
    transition: border-color var(--t) var(--ease);
  }

  .composer:focus-within {
    border-top-color: var(--acid);
  }

  .composer.disabled {
    opacity: 0.6;
  }

  .gt {
    color: var(--faint);
    font-size: 15px;
    line-height: 1.5;
    transition: color var(--t) var(--ease);
  }

  .composer:focus-within .gt {
    color: var(--acid-text);
  }

  textarea {
    width: 100%;
    resize: none;
    border: none;
    outline: none;
    background: transparent;
    color: var(--bright);
    font: 14.5px/1.5 var(--font);
    max-height: 220px;
  }

  textarea::placeholder {
    color: var(--faint);
  }

  .actions {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 16px;
    margin-top: 10px;
  }

  .spacer {
    flex: 1;
  }

  .toggle {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 3px 10px;
    font-size: 11.5px;
    color: var(--dim);
    border: 1px solid var(--rule-2);
    transition:
      color var(--t-fast) var(--ease),
      border-color var(--t-fast) var(--ease);
  }

  .toggle:hover {
    color: var(--text);
    border-color: var(--dim);
  }

  .toggle.on {
    color: var(--acid-text);
    border-color: var(--acid);
  }

  .folders {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    font-size: 11.5px;
    color: var(--faint);
  }

  .send {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 7px 16px;
    font-size: 11.5px;
    font-weight: 700;
    background: var(--acid);
    color: var(--on-acid);
    clip-path: var(--cut);
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease),
      transform var(--t-fast) var(--ease);
  }

  .send:hover:not(:disabled) {
    background: color-mix(in srgb, var(--acid) 86%, white);
  }

  .send:active:not(:disabled) {
    transform: translateY(1px);
  }

  .send:disabled {
    background: var(--rule-2);
    color: var(--faint);
  }

  .send.stop {
    background: var(--text);
    color: var(--void);
  }
</style>
