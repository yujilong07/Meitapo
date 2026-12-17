<!-- A row that is not a tool call: the model's reasoning in a step, a step of Meitapo's own
     (a push back to work, a diagnosis, compaction, stopping the attempts), or how a step of
     the model ended when it did not end well (cut, stopped, an error, a repeated answer). -->
<script lang="ts">
  import ClipboardCheck from "@lucide/svelte/icons/clipboard-check";
  import Lightbulb from "@lucide/svelte/icons/lightbulb";
  import OctagonX from "@lucide/svelte/icons/octagon-x";
  import Play from "@lucide/svelte/icons/play";
  import Repeat2 from "@lucide/svelte/icons/repeat-2";
  import Scissors from "@lucide/svelte/icons/scissors";
  import Shrink from "@lucide/svelte/icons/shrink";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import Webhook from "@lucide/svelte/icons/webhook";
  import Wrench from "@lucide/svelte/icons/wrench";
  import { t, tf, tx } from "../../lib/i18n";
  import type { Row as FeedRow } from "../../lib/feed";
  import Out from "./Out.svelte";
  import Row from "./Row.svelte";

  let { row }: { row: Exclude<FeedRow, { kind: "call" }> } = $props();

  const m = $derived(row.message);
  const d = $derived(m.detail ?? {});
  const live = $derived(m.status === "streaming");
  // reasoning is open while it streams, then folds to its first line
  let opened = $state(false);
  const thinking = $derived(row.kind === "think" && live && !m.content && !m.tool_calls.length);
</script>

{#if row.kind === "think"}
  <Row tone={thinking ? "run" : ""} icon={Lightbulb} verb={thinking ? t("act.think.run") : t("act.think.done")}>
    {#if thinking || opened}
      <div class="atext think" class:live={thinking}>{m.reasoning}</div>
    {:else}
      <button class="peek" onclick={() => (opened = true)} title={t("act.think.open")}>{m.reasoning.trim().split("\n")[0]}</button>
    {/if}
  </Row>
{:else if row.kind === "end"}
  {#if m.status === "error"}
    <Row tone="bad" icon={OctagonX} verb={t("act.end.error")}><div class="atext">{m.error}</div></Row>
  {:else if m.repeat}
    <Row tone="warn" icon={Repeat2} verb={t("act.meitapo")}><div class="atext">{t("message.repeat")}</div></Row>
  {:else if m.kind === "cut"}
    <Row tone="warn" icon={Scissors} verb={t("act.meitapo")}><div class="atext">{tx(`message.cut.${d.reason}`)}</div></Row>
  {:else if m.kind === "no_answer"}
    <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}><div class="atext">{t("message.no_answer")}</div></Row>
  {:else}
    <Row icon={OctagonX} verb={t("act.end.stopped")} />
  {/if}
{:else if m.kind === "diagnosis"}
  <Row
    tone={live ? "run" : d.outcome ? "warn" : "app"}
    icon={Wrench}
    verb={t("message.diagnosis")}
    target={d.round ? tf("message.diagnosis.round", d) : ""}
    result={d.action ? tf(`message.diagnosis.action.${d.action}`, d) : ""}
  >
    <div class="atext">
      {#if m.content}{m.content}{:else if live}{t("message.diagnosis.live")}{:else}{t("message.diagnosis.none")}{/if}
    </div>
    {#if d.outcome}<div class="atext warn">{tx(`message.diagnosis.outcome.${d.outcome}`)}</div>{/if}
    {#if d.command}
      <div class="sub">{t("message.diagnosis.failed")}</div>
      <Out text={`$ ${d.command}${d.error ? `\n${d.error}` : ""}`} end />
      <div class="sub">{t("message.diagnosis.facts")}</div>
      {#if d.facts}<Out text={d.facts} />{:else}<div class="atext">{t("message.diagnosis.facts.none")}</div>{/if}
      {#if d.files}<div class="sub">{t("message.diagnosis.files")}</div><Out text={d.files} />{/if}
      {#if d.tried && d.tried !== "0"}<div class="sub">{tf("message.diagnosis.tried", d)}</div>{/if}
      {#if d.old || d.new}
        <div class="sub">{t("message.diagnosis.change")}</div>
        <Out kind="diff" text={[...(d.old ?? "").split("\n").filter(Boolean).map((l) => `- ${l}`), ...(d.new ?? "").split("\n").filter(Boolean).map((l) => `+ ${l}`)].join("\n")} />
      {/if}
    {/if}
  </Row>
{:else if m.kind === "handoff"}
  <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}>
    <div class="atext">{tf("message.handoff", { reason: tx(`message.handoff.${d.reason}`) })}</div>
    {#if d.command}<div class="aside">{t("message.handoff.check")} <code>{d.command}</code></div>{/if}
  </Row>
{:else if m.kind === "stuck"}
  <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}>
    <div class="atext">{tf("message.stuck", { reason: tx(`message.stuck.${d.reason}`) })}</div>
  </Row>
{:else if m.kind === "unchecked"}
  <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}><div class="atext">{t("message.unchecked")}</div></Row>
{:else if m.kind === "unreached"}
  <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}><div class="atext">{tf("message.unreached", d)}</div></Row>
{:else if m.kind === "not_shown"}
  <Row tone="warn" icon={TriangleAlert} verb={t("act.meitapo")}><div class="atext">{tf(d.unfinished ? "message.not_shown.unfinished" : "message.not_shown", d)}</div></Row>
{:else if m.kind === "checkpoint"}
  <Row tone="app" icon={Shrink} verb={t("act.meitapo")}><div class="atext">{t("message.checkpoint")}</div></Row>
{:else if m.kind === "import_fix"}
  <Row tone="app" icon={Wrench} verb={t("act.meitapo")}><div class="atext">{tf("message.import_fix", d)}</div></Row>
{:else if m.kind === "app_error"}
  <Row tone="warn" icon={OctagonX} verb={t("act.meitapo")}>
    <div class="atext" title={d.error}>{t("message.app_error")}</div>
  </Row>
{:else if m.kind === "contract"}
  <Row tone="app" icon={ClipboardCheck} verb={t("act.meitapo")}><div class="atext">{t("message.contract_edited")}</div></Row>
{:else if m.kind === "resumed"}
  <Row tone="app" icon={Play} verb={t("act.meitapo")}><div class="atext">{tx(`message.resumed.${d.why}`)}</div></Row>
{:else if m.kind === "hook"}
  <Row tone="warn" icon={Webhook} verb={t("act.meitapo")}><div class="atext">{tf("message.hook", d)}</div></Row>
{:else if m.kind === "push"}
  <Row tone="app" icon={Sparkles} verb={t("act.meitapo")}><div class="atext">{tx(`message.push.${d.reason}`)}</div></Row>
{:else}
  <Row tone="app" icon={Sparkles} verb={t("act.meitapo")}><div class="atext">{t("message.note")}</div></Row>
{/if}

<style>
  .think {
    font-style: italic;
    white-space: pre-wrap;
    max-height: 260px;
    overflow-y: auto;
  }

  .think.live {
    display: flex;
    flex-direction: column-reverse; /* the newest words stay in sight */
  }

  .peek {
    display: block;
    max-width: 100%;
    margin-top: 1px;
    font-size: 12.5px;
    font-style: italic;
    color: var(--tertiary);
    text-align: left;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .peek:hover {
    color: var(--secondary);
  }

  .warn {
    color: var(--orange);
  }

  .sub {
    margin-top: 8px;
    font-size: 11px;
    font-weight: 600;
    color: var(--tertiary);
  }
</style>
