<script lang="ts">
  import ArrowUp from "@lucide/svelte/icons/arrow-up";
  import Brain from "@lucide/svelte/icons/brain";
  import Folder from "@lucide/svelte/icons/folder";
  import Square from "@lucide/svelte/icons/square";
  import { t } from "../lib/i18n";
  import { app, notify, send, setThinking, stop } from "../lib/store.svelte";

  let text = $state("");
  let input: HTMLTextAreaElement | undefined = $state();

  const phase = $derived(app.runtime?.phase);
  const ready = $derived(phase === "ready");
  const busy = $derived(app.current?.messages.some((m) => m.status === "streaming") ?? false);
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
    if (!value || busy || !ready) return;
    text = "";
    try {
      await send(value);
    } catch (error) {
      text = value;
      notify((error as Error).message ?? String(error));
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
        onclick={() => setThinking(!thinking).catch((e) => notify(String(e)))}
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
      {#if busy}
        <button class="send stop" title={t("composer.stop")} onclick={() => stop()}>
          <Square size={13} fill="currentColor" />
        </button>
      {:else}
        <button class="send" title={t("composer.send")} disabled={!ready || !text.trim()} onclick={submit}>
          <ArrowUp size={18} />
        </button>
      {/if}
    </div>
  </div>
</div>

<style>
  .wrap {
    padding: 8px 28px 18px;
  }

  .composer {
    max-width: var(--content);
    margin: 0 auto;
    padding: 12px 12px 10px 16px;
    border-radius: var(--radius-lg);
    background: var(--surface);
    border: 1px solid var(--border);
    box-shadow: 0 8px 28px rgba(0, 0, 0, 0.12);
    transition:
      border-color 0.15s,
      box-shadow 0.15s;
  }

  .composer:focus-within {
    border-color: color-mix(in srgb, var(--accent) 55%, var(--border));
    box-shadow:
      0 8px 28px rgba(0, 0, 0, 0.12),
      0 0 0 3px var(--accent-soft);
  }

  .composer.disabled {
    opacity: 0.7;
  }

  textarea {
    width: 100%;
    resize: none;
    border: none;
    outline: none;
    background: transparent;
    color: var(--text);
    font: inherit;
    line-height: 1.5;
    max-height: 220px;
  }

  textarea::placeholder {
    color: var(--faint);
  }

  .actions {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 6px;
  }

  .spacer {
    flex: 1;
  }

  .toggle {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12.5px;
    color: var(--muted);
    border: 1px solid var(--border);
    transition:
      background 0.15s,
      color 0.15s,
      border-color 0.15s;
  }

  .toggle:hover {
    color: var(--text);
  }

  .folders {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12.5px;
    color: var(--faint);
  }

  .toggle.on {
    color: var(--accent-text);
    background: var(--accent-soft);
    border-color: transparent;
  }

  .send {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: 11px;
    background: var(--gradient);
    color: var(--on-accent);
    transition:
      opacity 0.15s,
      filter 0.15s;
  }

  .send:hover:not(:disabled) {
    filter: brightness(1.1);
  }

  .send:disabled {
    opacity: 0.35;
  }

  .send.stop {
    background: var(--text);
    color: var(--bg);
  }
</style>
