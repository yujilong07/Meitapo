<!-- Where the user writes: a request in the open task, or a new task in the place shown.
     While the model works here, the button stops it; while it works elsewhere, what is
     sent waits its turn, and the button says so. -->
<script lang="ts">
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import Folder from "@lucide/svelte/icons/folder";
  import Lightbulb from "@lucide/svelte/icons/lightbulb";
  import Square from "@lucide/svelte/icons/square";
  import { t, tf } from "../lib/i18n";
  import { placeProject, startTask } from "../lib/nav.svelte";
  import { app, notify, placeOf, send, setThinking, stop } from "../lib/store.svelte";

  let text = $state("");
  let input: HTMLTextAreaElement | undefined = $state();

  const phase = $derived(app.runtime?.phase);
  const ready = $derived(phase === "ready");
  const chat = $derived(app.current);
  const active = (stage: string) => stage !== "done" && stage !== "stopped" && stage !== "queued";
  // This chat has work under way: streaming, running a command, checking, under review or
  // waiting for an approval (no message streams then, but it can stop).
  const busy = $derived(
    (chat?.messages.some((m) => m.status === "streaming") ?? false) ||
      app.tasks.some((t) => t.chat_id === chat?.id && active(t.stage)),
  );
  // Something runs (here or in another chat): what is sent now waits its turn.
  const queues = $derived(app.tasks.some((t) => t.stage !== "done" && t.stage !== "stopped"));
  const thinking = $derived(app.settings?.thinking ?? false);
  const folders = $derived(app.settings?.workspaces ?? []);
  const project = $derived(chat ? (placeOf(chat.id).project ?? null) : placeProject());
  // the model asked, and nothing came after
  const asked = $derived(chat?.messages.findLast((m) => m.role !== "note")?.kind === "question" && !busy);

  const placeholder = $derived(
    phase === "loading" || phase === "measuring" || phase === "installing"
      ? t("composer.placeholder.loading")
      : !ready
        ? t("composer.placeholder.offline")
        : asked
          ? t("composer.placeholder.answer")
          : chat
            ? t("composer.placeholder")
            : t("composer.placeholder.new"),
  );

  // Grow with the text, up to a limit.
  $effect(() => {
    void text;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(Math.max(input.scrollHeight, 44), 220)}px`;
  });

  // Focus the input when the model becomes ready or another chat opens.
  $effect(() => {
    void app.current?.id;
    if (ready) input?.focus();
  });

  async function submit() {
    const value = text.trim();
    if (!value || !ready) return; // while the model works, it joins the queue
    if (app.sel?.startsWith("chat:") && !app.current) return; // the open chat is still loading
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
    } else if (event.key === "Escape" && busy) {
      stop().catch(notify);
    }
  }
</script>

<div class="composer">
  <div class="field" class:empty={!text.trim()} class:off={!ready}>
    <textarea bind:this={input} bind:value={text} rows="1" {placeholder} disabled={!ready} onkeydown={onKeydown}></textarea>
    <div class="row">
      <button
        class="pill"
        class:on={thinking}
        title={thinking ? t("composer.thinking.on") : t("composer.thinking.off")}
        onclick={() => setThinking(!thinking).catch(notify)}
      >
        <Lightbulb size={13} />{t("composer.thinking")}
      </button>
      <button class="pill" title={t("composer.folders.hint")} onclick={() => (app.overlay = { kind: "settings", section: "access" })}>
        <Folder size={13} />{project ? project.name : tf("composer.folders", { n: String(folders.length) })}
      </button>
      {#if busy && !text.trim()}
        <button class="send stop" title={t("composer.stop")} aria-label={t("composer.stop")} onclick={() => stop().catch(notify)}>
          <Square size={11} fill="currentColor" />
        </button>
      {:else}
        {#if queues && text.trim()}<span class="queue" title={t("composer.queue.hint")}>{t("composer.queue")}</span>{/if}
        <button class="send" title={t("composer.send")} aria-label={t("composer.send")} disabled={!ready || !text.trim()} onclick={submit}>
          <ArrowUp size={16} />
        </button>
      {/if}
    </div>
  </div>
  {#if busy}<div class="hint">{t("composer.busy")}</div>{/if}
</div>

<style>
  .composer {
    padding: 10px 24px 18px;
  }

  .field {
    max-width: 760px;
    margin: 0 auto;
    padding: 11px 12px 9px 16px;
    border-radius: var(--r-xl);
    border: 1px solid var(--separator);
    background: var(--card);
    box-shadow: var(--shadow);
    transition:
      box-shadow var(--t) var(--ease-out),
      border-color var(--t) var(--ease-out);
  }

  .field:focus-within {
    border-color: var(--accent);
    box-shadow:
      0 0 0 4px var(--accent-soft),
      var(--shadow);
  }

  .field.off {
    opacity: 0.7;
  }

  textarea {
    display: block;
    width: 100%;
    height: 44px;
    max-height: 220px;
    padding: 0;
    resize: none;
    border: 0;
    border-radius: 0;
    outline: none;
    background: none;
    box-shadow: none;
    color: var(--label);
    font: 14px/1.5 var(--font);
  }

  textarea:focus {
    box-shadow: none;
  }

  textarea::placeholder {
    color: var(--tertiary);
  }

  textarea:disabled {
    cursor: not-allowed;
  }

  .row {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .pill {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 26px;
    max-width: 240px;
    padding: 0 10px;
    border-radius: 13px;
    background: var(--fill);
    color: var(--secondary);
    font-size: 12px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    transition:
      background-color var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .pill:hover {
    background: var(--fill-2);
  }

  .pill.on {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .queue {
    margin-left: auto;
    font-size: 12px;
    font-weight: 550;
    color: var(--secondary);
  }

  .send {
    flex: none;
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    margin-left: auto;
    border-radius: 50%;
    background: var(--accent);
    color: var(--on-accent);
    transition:
      transform var(--t-fast) var(--ease),
      opacity var(--t-fast) var(--ease),
      background-color var(--t-fast) var(--ease);
  }

  .queue + .send {
    margin-left: 8px;
  }

  .send:active:not(:disabled) {
    transform: scale(0.9);
  }

  .send:disabled {
    opacity: 0.35;
  }

  .send.stop {
    background: var(--label);
    color: var(--window);
  }

  .hint {
    max-width: 760px;
    margin: 6px auto 0;
    font-size: 11.5px;
    color: var(--tertiary);
    text-align: center;
  }
</style>
