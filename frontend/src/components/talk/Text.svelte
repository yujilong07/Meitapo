<!-- The model's words: markdown (through DOMPurify), dots while nothing has come yet, and a
     question with its options, which answer it only while it is the newest thing in the
     chat. -->
<script lang="ts">
  import MessageCircleQuestion from "@lucide/svelte/icons/message-circle-question-mark";
  import { t } from "../../lib/i18n";
  import { blockRenderer, renderMarkdown } from "../../lib/markdown";
  import { app, send } from "../../lib/store.svelte";
  import type { Message } from "../../lib/types";

  let { message }: { message: Message } = $props();

  const streaming = $derived(message.status === "streaming");
  const blocks = blockRenderer();
  const html = $derived(streaming ? blocks(message.content) : [renderMarkdown(message.content)]);
  const question = $derived(message.kind === "question");

  let picked = $state(false); // one click sends one answer
  // A question's options answer it only while it is open: the newest words of its chat,
  // with nothing of that chat queued or running. Clicking an old one would send the same
  // answer again as a new request.
  const open = $derived.by(() => {
    const chat = app.current;
    if (picked || !chat || !question) return false;
    const newest = chat.messages.findLast((m) => m.role !== "note");
    const busy = app.tasks.some((t) => t.chat_id === chat.id && !["done", "stopped"].includes(t.stage));
    return newest?.id === message.id && !busy;
  });
  // The answer the user gave: the next message they wrote after the question.
  const chosen = $derived.by(() => {
    const messages = app.current?.messages ?? [];
    const at = messages.findIndex((m) => m.id === message.id);
    return at < 0 ? null : (messages.slice(at + 1).find((m) => m.role === "user")?.content.trim() ?? null);
  });

  function pick(option: string) {
    picked = true;
    send(option).catch(() => (picked = false));
  }

  function onClick(event: MouseEvent) {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-copy]");
    const code = button?.closest(".code-block")?.querySelector("code");
    if (!button || !code) return;
    navigator.clipboard.writeText(code.textContent ?? "");
    button.textContent = t("message.copied");
    setTimeout(() => (button.textContent = t("message.copy")), 1500);
  }
</script>

{#if question}
  <div class="question">
    <b><MessageCircleQuestion size={14} />{t("talk.asks")}</b>
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="markdown" onclick={onClick}>{#each html as block, i (i)}{@html block}{/each}</div>
    {#if message.options.length}
      <div class="opts">
        {#each message.options as option, i (i)}
          <button class="opt" class:chosen={option === chosen} disabled={!open} onclick={() => pick(option)}>{option}</button>
        {/each}
      </div>
    {/if}
    {#if open}<div class="own">{t("talk.asks.own")}</div>{/if}
  </div>
{:else if message.content}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="ai markdown" class:streaming class:repeat={message.repeat} onclick={onClick}>{#each html as block, i (i)}{@html block}{/each}</div>
{:else if streaming}
  <div class="dots" aria-label="…"><i></i><i></i><i></i></div>
{/if}

<style>
  .ai {
    margin-bottom: calc(12px * var(--dense));
    animation: rise var(--t-slow) var(--ease) both;
  }

  .ai.repeat {
    opacity: 0.45;
  }

  /* a soft caret follows the text while the model writes */
  .ai.streaming > :global(:last-child)::after {
    content: "";
    display: inline-block;
    width: 2px;
    height: 1.05em;
    margin-left: 2px;
    vertical-align: -0.15em;
    border-radius: 1px;
    background: var(--accent);
    animation: caret 1s steps(1) infinite;
  }

  .dots {
    display: flex;
    gap: 4px;
    padding: 8px 0 14px;
  }

  .dots i {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--tertiary);
    animation: pulse 1.2s var(--ease) infinite;
  }

  .dots i:nth-child(2) {
    animation-delay: 0.15s;
  }

  .dots i:nth-child(3) {
    animation-delay: 0.3s;
  }

  .question {
    margin: 6px 0 14px;
    padding: 14px 16px;
    border-radius: var(--r-l);
    background: var(--orange-soft);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .question b {
    display: flex;
    align-items: center;
    gap: 7px;
    margin-bottom: 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--orange);
  }

  .opts {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-top: 10px;
  }

  .opt {
    width: 100%;
    padding: 9px 12px;
    border-radius: var(--r-m);
    background: var(--card);
    box-shadow: var(--shadow);
    font-size: 13.5px;
    text-align: left;
    transition:
      transform var(--t-fast) var(--ease),
      background-color var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .opt:hover:not(:disabled) {
    background: color-mix(in srgb, var(--card) 92%, var(--accent));
  }

  .opt:active:not(:disabled) {
    transform: scale(0.985);
  }

  .opt:disabled:not(.chosen) {
    opacity: 0.55;
  }

  .opt.chosen {
    background: var(--accent);
    color: var(--on-accent);
  }

  .own {
    margin-top: 8px;
    font-size: 12px;
    color: var(--secondary);
  }
</style>
