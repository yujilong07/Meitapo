<script lang="ts">
  import Brain from "@lucide/svelte/icons/brain";
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Copy from "@lucide/svelte/icons/copy";
  import { speed, tokens } from "../lib/format";
  import { t, tf, tx } from "../lib/i18n";
  import { renderMarkdown } from "../lib/markdown";
  import { send } from "../lib/store.svelte";
  import type { Message } from "../lib/types";
  import ToolCallCard from "./ToolCallCard.svelte";

  let { message }: { message: Message } = $props();

  let reasoningOpen = $state(false);
  let copied = $state(false);

  const streaming = $derived(message.status === "streaming");
  const html = $derived(message.role === "assistant" ? renderMarkdown(message.content) : "");
  // While the model is still reasoning, show the reasoning; fold it once the answer starts.
  const showReasoning = $derived(reasoningOpen || (streaming && !message.content));

  async function copy(text: string) {
    await navigator.clipboard.writeText(text);
    copied = true;
    setTimeout(() => (copied = false), 1500);
  }

  function onContentClick(event: MouseEvent) {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>("[data-copy]");
    const code = button?.closest(".code-block")?.querySelector("code");
    if (!button || !code) return;
    navigator.clipboard.writeText(code.textContent ?? "");
    button.textContent = t("message.copied");
    setTimeout(() => (button.textContent = t("message.copy")), 1500);
  }
</script>

{#if message.role === "note" && message.kind === "diagnosis"}
  {@const d = message.detail ?? {}}
  <div class="diagnosis">
    <div>
      <strong>{t("message.diagnosis")}</strong>
      {#if d.round}<span class="faint">· {tf("message.diagnosis.round", d)}</span>{/if}
    </div>
    <div>
      {#if message.content}{message.content}{:else if streaming}<span class="pending">{t("message.diagnosis.live")}</span>{:else}{t("message.diagnosis.none")}{/if}
    </div>
    {#if d.action}
      <div><strong>{t("message.diagnosis.action")}:</strong> {tf(`message.diagnosis.action.${d.action}`, d)}</div>
    {/if}
    {#if d.outcome}<div class="outcome">{tx(`message.diagnosis.outcome.${d.outcome}`)}</div>{/if}
    {#if d.command}
      <details open={streaming}>
        <summary>{t("message.diagnosis.details")}</summary>
        <div class="label">{t("message.diagnosis.failed")}</div>
        <pre>$ {d.command}{d.error ? `\n${d.error}` : ""}</pre>
        <div class="label">{t("message.diagnosis.facts")}</div>
        <pre>{d.facts || t("message.diagnosis.facts.none")}</pre>
        <div class="label">{t("message.diagnosis.files")}</div>
        <div class="mono">{d.files || "—"}</div>
        {#if d.tried && d.tried !== "0"}<div class="label">{tf("message.diagnosis.tried", d)}</div>{/if}
        {#if d.old || d.new}
          <div class="label">{t("message.diagnosis.change")}</div>
          {#if d.old}<pre class="old">{d.old}</pre>{/if}
          {#if d.new}<pre class="new">{d.new}</pre>{/if}
        {/if}
      </details>
    {/if}
  </div>
{:else if message.role === "note" && message.kind === "handoff"}
  {@const d = message.detail ?? {}}
  <div class="diagnosis handoff">
    <div>{tf("message.handoff", { reason: tx(`message.handoff.${d.reason}`) })}</div>
    {#if d.command}<div>{t("message.handoff.check")} <code>{d.command}</code></div>{/if}
  </div>
{:else if message.role === "note" && message.kind === "push"}
  <div class="note">{tx(`message.push.${message.detail?.reason}`)}</div>
{:else if message.role === "note" && message.kind === "stuck"}
  <div class="note">{tf("message.stuck", { reason: tx(`message.stuck.${message.detail?.reason}`) })}</div>
{:else if message.role === "note" && message.kind === "import_fix"}
  <div class="diagnosis"><strong>{t("message.diagnosis")}:</strong> {tf("message.import_fix", message.detail ?? {})}</div>
{:else if message.role === "note" && message.kind === "run_hint"}
  <div class="run-hint">
    <span>{t("message.run_hint")}</span>
    <code>cd {message.detail.folder} && {message.detail.command}</code>
    {#if message.detail.url}<span>{t("message.run_hint.open")} <code>{message.detail.url}</code></span>{/if}
  </div>
{:else if message.role === "note"}
  <div class="note">{t("message.note")}</div>
{:else if message.role === "user"}
  <div class="user">
    <div class="bubble">{message.content}</div>
  </div>
{:else}
  <div class="assistant" class:repeat={message.repeat}>
    <img class="avatar" src="./icon.svg" alt="" />
    <div class="body">
      {#if message.reasoning}
        <button class="reasoning-toggle" onclick={() => (reasoningOpen = !reasoningOpen)}>
          <Brain size={14} />
          {streaming && !message.content ? t("message.thinking.live") : t("message.thinking")}
          <span class="chevron" class:open={showReasoning}><ChevronRight size={14} /></span>
        </button>
        {#if showReasoning}
          <div class="reasoning">{message.reasoning}</div>
        {/if}
      {/if}

      {#if message.content}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="markdown" class:streaming onclick={onContentClick}>{@html html}</div>
      {:else if streaming && !message.reasoning}
        <div class="typing" aria-label="…"><span></span><span></span><span></span></div>
      {/if}

      {#if message.kind === "question" && message.options?.length}
        <div class="options">
          {#each message.options as option (option)}
            <button class="btn ghost small" onclick={() => send(option)}>{option}</button>
          {/each}
        </div>
      {/if}

      {#each message.tool_calls as call (call.id)}
        <ToolCallCard {call} />
      {/each}

      {#if message.kind === "no_answer"}
        <div class="meta">{t("message.no_answer")}</div>
      {:else if message.kind === "cut"}
        <div class="meta">{tx(`message.cut.${message.detail?.reason}`)}</div>
      {/if}

      {#if message.status === "error"}
        <div class="error"><CircleAlert size={15} /> {message.error}</div>
      {:else if message.repeat}
        <div class="meta">{t("message.repeat")}</div>
      {:else if message.status === "stopped"}
        <div class="meta">{t("message.stopped")}</div>
      {/if}

      {#if message.stats && !streaming}
        <div class="meta stats">
          <span title={t("message.stats.speed")}>{speed(message.stats.decode_tps)} {t("message.stats.speed")}</span>
          <span>{tokens(message.stats.generated_tokens)} {t("message.stats.tokens")}</span>
          {#if message.stats.cached_tokens}
            <span>{tokens(message.stats.cached_tokens)} {t("message.stats.cached")}</span>
          {/if}
          <button class="icon-btn" title={copied ? t("message.copied") : t("message.copy")} onclick={() => copy(message.content)}>
            {#if copied}<Check size={13} />{:else}<Copy size={13} />{/if}
          </button>
        </div>
      {/if}
    </div>
  </div>
{/if}

<style>
  .note {
    align-self: center;
    max-width: 560px;
    padding: 6px 14px;
    border-radius: 999px;
    background: var(--surface);
    border: 1px dashed var(--border);
    color: var(--faint);
    font-size: 12.5px;
    text-align: center;
  }

  .diagnosis {
    margin-left: 42px;
    padding: 9px 14px;
    border-radius: var(--radius);
    border-left: 3px solid var(--warn);
    background: color-mix(in srgb, var(--warn) 8%, var(--surface));
    font-size: 13.5px;
  }

  .diagnosis {
    display: flex;
    flex-direction: column;
    gap: 5px;
  }

  .diagnosis.handoff {
    border-left-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 8%, var(--surface));
  }

  .diagnosis .faint {
    color: var(--faint);
    font-size: 12.5px;
  }

  .diagnosis .outcome {
    color: var(--warn);
  }

  .diagnosis details summary {
    cursor: pointer;
    color: var(--muted);
    font-size: 12.5px;
  }

  .diagnosis .label {
    margin-top: 8px;
    color: var(--muted);
    font-size: 12px;
  }

  .diagnosis pre,
  .diagnosis .mono,
  .diagnosis code {
    font-family: var(--mono);
    font-size: 12px;
  }

  .diagnosis pre {
    margin: 3px 0 0;
    padding: 6px 9px;
    border-radius: var(--radius-sm);
    background: var(--surface);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 220px;
    overflow-y: auto;
  }

  .diagnosis pre.old {
    background: var(--err-soft);
  }

  .diagnosis pre.new {
    background: color-mix(in srgb, var(--ok) 12%, var(--surface));
  }

  .options {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 10px;
  }

  .run-hint {
    margin-left: 42px;
    padding: 9px 14px;
    border-radius: var(--radius);
    border-left: 3px solid var(--ok);
    background: color-mix(in srgb, var(--ok) 8%, var(--surface));
    font-size: 13.5px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .run-hint code {
    font-family: var(--mono);
    font-size: 12.5px;
    user-select: all;
    overflow-wrap: anywhere;
  }

  .diagnosis .pending {
    color: var(--muted);
    animation: pulse 1.6s ease-in-out infinite;
  }

  @keyframes pulse {
    50% {
      opacity: 0.45;
    }
  }

  .assistant.repeat .body > :not(.meta) {
    opacity: 0.45;
  }

  .user {
    display: flex;
    justify-content: flex-end;
  }

  .bubble {
    max-width: min(78%, 620px);
    padding: 10px 15px;
    border-radius: var(--radius-lg) var(--radius-lg) 6px var(--radius-lg);
    background: var(--user-bubble);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .assistant {
    display: grid;
    grid-template-columns: 28px 1fr;
    gap: 14px;
    align-items: start;
  }

  .avatar {
    width: 28px;
    height: 28px;
    margin-top: 1px;
  }

  .body {
    min-width: 0;
  }

  .reasoning-toggle {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px 3px 7px;
    margin-bottom: 8px;
    border-radius: 999px;
    font-size: 12.5px;
    color: var(--muted);
    background: var(--surface);
    border: 1px solid var(--border-soft);
  }

  .reasoning-toggle:hover {
    color: var(--text);
  }

  .chevron {
    display: inline-flex;
    transition: transform 0.15s;
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .reasoning {
    margin: 0 0 12px;
    padding: 10px 14px;
    border-left: 2px solid var(--border);
    color: var(--muted);
    font-size: 13.5px;
    white-space: pre-wrap;
    max-height: 320px;
    overflow-y: auto;
  }

  .markdown.streaming > :global(:last-child)::after {
    content: "";
    display: inline-block;
    width: 7px;
    height: 1.05em;
    margin-left: 3px;
    vertical-align: text-bottom;
    border-radius: 2px;
    background: var(--accent);
    animation: caret 1s steps(2) infinite;
  }

  @keyframes caret {
    50% {
      opacity: 0;
    }
  }

  .typing {
    display: flex;
    gap: 5px;
    padding: 10px 0;
  }

  .typing span {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--faint);
    animation: bounce 1.2s infinite ease-in-out;
  }

  .typing span:nth-child(2) {
    animation-delay: 0.15s;
  }

  .typing span:nth-child(3) {
    animation-delay: 0.3s;
  }

  @keyframes bounce {
    0%,
    80%,
    100% {
      opacity: 0.3;
      transform: translateY(0);
    }
    40% {
      opacity: 1;
      transform: translateY(-4px);
    }
  }

  .error {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin-top: 8px;
    padding: 9px 12px;
    border-radius: var(--radius-sm);
    background: var(--err-soft);
    color: var(--err);
    font-size: 13.5px;
    white-space: pre-wrap;
  }

  .meta {
    margin-top: 8px;
    font-size: 12px;
    color: var(--faint);
  }

  .stats {
    display: flex;
    align-items: center;
    gap: 12px;
    opacity: 0.75;
    transition: opacity 0.15s;
  }

  .assistant:hover .stats {
    opacity: 1;
  }

  .stats .icon-btn {
    width: 24px;
    height: 24px;
  }
</style>
