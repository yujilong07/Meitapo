<script lang="ts">
  import Brain from "@lucide/svelte/icons/brain";
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Copy from "@lucide/svelte/icons/copy";
  import { speed, tokens } from "../lib/format";
  import { t, tf, tx } from "../lib/i18n";
  import { renderMarkdown } from "../lib/markdown";
  import { app, send } from "../lib/store.svelte";
  import type { Message, PlanStep, ToolCall } from "../lib/types";
  import PlanList from "./PlanList.svelte";
  import SupervisorNote from "./SupervisorNote.svelte";
  import ToolCallCard from "./ToolCallCard.svelte";

  let { message }: { message: Message } = $props();

  let reasoningOpen = $state(false);
  let picked = $state(false); // one click sends one answer

  // A question's options answer it only while it is open: the newest words of its chat,
  // with nothing of that chat queued or running. Clicking an old one would send the same
  // answer again as a new request.
  const open = $derived.by(() => {
    const chat = app.current;
    if (picked || !chat || message.kind !== "question") return false;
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
  let copied = $state(false);

  // A plan as the app kept it (the detail of an update_plan call that went through, or of a
  // plan carried over from an earlier request); null when there is none to show.
  function planOf(text: string | undefined): PlanStep[] | null {
    try {
      const steps = JSON.parse(text ?? "");
      if (!Array.isArray(steps)) return null;
      const known = ["pending", "in_progress", "done"];
      const kept = steps
        .filter((s) => s && typeof s.step === "string" && s.step.trim())
        .map((s) => ({ step: s.step.trim(), status: known.includes(s.status) ? s.status : "pending" }));
      return kept.length ? kept : null;
    } catch {
      return null;
    }
  }
  const planCall = (call: ToolCall) => (call.name === "update_plan" && call.status === "done" ? planOf(call.detail?.plan) : null);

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
{:else if message.role === "note" && message.kind === "unchecked"}
  <div class="note">{t("message.unchecked")}</div>
{:else if message.role === "note" && message.kind === "import_fix"}
  <div class="diagnosis"><strong>{t("message.diagnosis")}:</strong> {tf("message.import_fix", message.detail ?? {})}</div>
{:else if message.role === "note" && message.kind === "run_hint"}
  <div class="run-hint">
    <span>{t("message.run_hint")}</span>
    <code>cd {message.detail.folder} && {message.detail.command}</code>
    {#if message.detail.url}<span>{t("message.run_hint.open")} <code>{message.detail.url}</code></span>{/if}
  </div>
{:else if message.role === "note" && message.kind === "supervisor"}
  <SupervisorNote {message} />
{:else if message.role === "note" && message.kind === "plan" && planOf(message.detail?.plan)}
  <div class="carried"><PlanList steps={planOf(message.detail?.plan) ?? []} caption={t("plan.carried")} /></div>
{:else if message.role === "note" && message.kind === "checkpoint"}
  <div class="note">{t("message.checkpoint")}</div>
{:else if message.role === "note"}
  <div class="note">{t("message.note")}</div>
{:else if message.role === "user"}
  <div class="m user">
    <span class="who">{t("message.who.user")}</span>
    <div class="bubble">{message.content}</div>
  </div>
{:else}
  <div class="m assistant" class:repeat={message.repeat}>
    <span class="who" class:live={streaming}>meitapo</span>
    <div class="body">
      {#if message.reasoning}
        <button class="reasoning-toggle" onclick={() => (reasoningOpen = !reasoningOpen)}>
          <Brain size={13} />
          {streaming && !message.content ? t("message.thinking.live") : t("message.thinking")}
          <span class="chevron" class:open={showReasoning}><ChevronRight size={13} /></span>
        </button>
        {#if showReasoning}
          <div class="reasoning">{message.reasoning}</div>
        {/if}
      {/if}

      {#if message.content}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="markdown" class:streaming onclick={onContentClick}>{@html html}</div>
      {:else if streaming && !message.reasoning}
        <div class="typing caret" aria-label="…"></div>
      {/if}

      {#if message.kind === "question" && message.options?.length}
        <div class="options">
          {#each message.options as option (option)}
            <button class="btn ghost small" class:chosen={option === chosen} disabled={!open} onclick={() => pick(option)}>
              {option}
            </button>
          {/each}
        </div>
      {/if}

      {#each message.tool_calls as call (call.id)}
        {@const steps = planCall(call)}
        {#if steps}<PlanList {steps} caption={t("plan.caption")} />{:else}<ToolCallCard {call} />{/if}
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
  /* a message is a row: who on the left, what on the right, a hairline between */
  .m {
    display: grid;
    grid-template-columns: 74px 1fr;
    gap: 0 16px;
    padding: calc(18px * var(--dense)) 0;
    border-top: 1px solid var(--rule);
    animation: rise var(--t-slow) var(--ease) both;
  }

  :global(.messages) > .m:first-child {
    border-top: 0;
    padding-top: 0;
  }

  .who {
    padding-top: 2px;
    font-size: 11.5px;
    color: var(--faint);
  }

  .who.live {
    color: var(--acid-text);
  }

  .user .bubble {
    font: 14.5px/1.6 var(--font);
    color: var(--bright);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .body {
    min-width: 0;
  }

  .assistant.repeat .body > :not(.meta) {
    opacity: 0.45;
  }

  /* what the app says between messages: aligned with the text column */
  .note,
  .carried,
  .diagnosis,
  .run-hint {
    margin: 0 0 14px 90px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  .note {
    color: var(--faint);
    font-size: 12px;
  }

  .note::before {
    content: "// ";
    color: var(--rule-2);
  }

  .diagnosis,
  .run-hint {
    display: flex;
    flex-direction: column;
    gap: 5px;
    padding: 2px 0 2px 14px;
    border-left: 1px solid var(--amber);
    font-family: var(--font);
    font-size: 13.5px;
  }

  .diagnosis strong {
    font-family: var(--mono);
    font-size: 10.5px;
    font-weight: 400;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--amber);
  }

  .diagnosis.handoff {
    border-left-color: var(--acid);
  }

  .run-hint {
    border-left-color: var(--acid);
  }

  .diagnosis .faint {
    color: var(--faint);
    font-size: 12.5px;
  }

  .diagnosis .outcome {
    color: var(--amber);
  }

  .diagnosis details summary {
    cursor: pointer;
    font-family: var(--mono);
    color: var(--dim);
    font-size: 11.5px;
    transition: color var(--t-fast) var(--ease);
  }

  .diagnosis details summary:hover {
    color: var(--text);
  }

  .diagnosis details[open] > :not(summary) {
    animation: fade var(--t) var(--ease) both;
  }

  .diagnosis .label {
    margin-top: 8px;
    font-family: var(--mono);
    color: var(--faint);
    font-size: 10.5px;
    letter-spacing: 0.14em;
    text-transform: uppercase;
  }

  .diagnosis pre,
  .diagnosis .mono,
  .diagnosis code,
  .run-hint code {
    font-family: var(--mono);
    font-size: 12px;
  }

  .diagnosis pre {
    margin: 3px 0 0;
    padding: 6px 10px;
    background: var(--panel);
    border: 1px solid var(--rule);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 220px;
    overflow-y: auto;
  }

  .diagnosis pre.old {
    border-left: 1px solid var(--red);
    color: var(--dim);
  }

  .diagnosis pre.new {
    border-left: 1px solid var(--acid);
  }

  .run-hint code {
    color: var(--bright);
    user-select: all;
    overflow-wrap: anywhere;
  }

  .diagnosis .pending {
    color: var(--dim);
    animation: pulse 1.6s var(--ease) infinite;
  }

  .options {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 12px;
  }

  .options :global(.btn:disabled) {
    opacity: 0.45;
  }

  .options :global(.btn.chosen:disabled) {
    opacity: 1;
    border-color: var(--acid);
    color: var(--bright);
  }

  .options :global(.btn) {
    padding: 6px 12px;
    font-weight: 400;
    letter-spacing: 0;
    text-transform: none;
    font-size: 12.5px;
  }

  .reasoning-toggle {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    margin-bottom: 10px;
    font-size: 11.5px;
    color: var(--dim);
    transition: color var(--t-fast) var(--ease);
  }

  .reasoning-toggle:hover {
    color: var(--bright);
  }

  .chevron {
    display: inline-flex;
    transition: transform var(--t) var(--ease);
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .reasoning {
    margin: 0 0 14px;
    padding: 2px 0 2px 14px;
    border-left: 1px solid var(--rule-2);
    color: var(--dim);
    font: 13.5px/1.6 var(--font);
    white-space: pre-wrap;
    max-height: 320px;
    overflow-y: auto;
    animation: fade var(--t) var(--ease) both;
  }

  /* the block caret follows the text while the model writes */
  .markdown.streaming > :global(:last-child)::after {
    content: "";
    display: inline-block;
    width: 0.55em;
    height: 1.05em;
    margin-left: 2px;
    vertical-align: -0.15em;
    background: var(--acid);
    animation: caret 1s steps(1) infinite;
  }

  .typing {
    padding: 2px 0;
  }

  .error {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    margin-top: 10px;
    padding: 2px 0 2px 12px;
    border-left: 1px solid var(--red);
    color: var(--red);
    font-size: 12.5px;
    white-space: pre-wrap;
  }

  .meta {
    margin-top: 10px;
    font-size: 11.5px;
    color: var(--faint);
  }

  .stats {
    display: flex;
    align-items: center;
    gap: 14px;
    opacity: 0;
    transition: opacity var(--t) var(--ease);
  }

  .assistant:hover .stats,
  .stats:focus-within {
    opacity: 1;
  }

  .stats .icon-btn {
    width: 22px;
    height: 22px;
  }
</style>
