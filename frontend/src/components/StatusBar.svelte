<script lang="ts">
  import Gauge from "@lucide/svelte/icons/gauge";
  import Zap from "@lucide/svelte/icons/zap";
  import Layers from "@lucide/svelte/icons/layers";
  import { memory, speed, tokens } from "../lib/format";
  import { phaseText, t, tf } from "../lib/i18n";
  import { app, notify, openTask, wanting } from "../lib/store.svelte";
  import StatusDot from "./StatusDot.svelte";

  let { onChangeModel }: { onChangeModel: () => void } = $props();

  const runtime = $derived(app.runtime);
  const model = $derived(runtime?.model);
  // The latest answer tells how full the context is and how fast it went.
  const lastStats = $derived(
    app.current?.messages.findLast((m) => m.role === "assistant" && m.stats)?.stats ?? null,
  );
  const contextShare = $derived(model && lastStats ? Math.min(1, lastStats.context_used / model.context) : 0);
  const progress = $derived(runtime?.progress);
  const waiting = $derived(app.tasks.filter((t) => t.stage === "queued").length);
  const wants = $derived(wanting(app.tasks));
</script>

<footer>
  <button class="state" onclick={onChangeModel} title={t("status.model.change")}>
    <StatusDot />
    {app.connected ? phaseText(runtime?.phase ?? "detecting") : t("status.connecting")}
    {#if runtime?.phase === "installing" && progress?.total}
      · {progress.label} {Math.round((100 * progress.done) / progress.total)}%
    {/if}
  </button>

  {#if wants.length}
    <span class="sep"></span>
    <button class="item wants" onclick={() => openTask(wants[0].id).catch((e) => notify(String(e)))}>
      {tf("status.wants", { n: String(wants.length) })}
    </button>
  {/if}

  {#if waiting}
    <span class="sep"></span>
    <button class="item queue" onclick={() => (app.mode = "board")}>{tf("status.queue", { n: String(waiting) })}</button>
  {/if}

  {#if model}
    <span class="sep"></span>
    <span class="item">{model.model_name} · {model.quant} · {model.placement.toUpperCase()}</span>
    <span class="sep"></span>
    <span class="item" title={`${t("status.context")}: ${lastStats?.context_used ?? 0} / ${model.context}`}>
      <Layers size={13} />
      <span class="meter"><span style:width={`${contextShare * 100}%`}></span></span>
      {tokens(lastStats?.context_used ?? 0)} / {tokens(model.context)}
    </span>
    <span class="sep"></span>
    <span class="item">
      <Gauge size={13} />
      {speed(lastStats?.decode_tps ?? model.est_decode_tps_empty ?? model.est_decode_tps)}
      {t("unit.tps")}
      <span class="badge">{lastStats?.decode_tps ? t("status.measured") : t("status.estimated")}</span>
    </span>
    <span class="grow"></span>
    {#if runtime?.substitute?.running_name}
      <button class="offer warn" onclick={onChangeModel}>
        {tf("status.substitute", { wanted: runtime.substitute.wanted_name })}
      </button>
      <span class="sep"></span>
    {/if}
    {#if runtime?.cuda_offer}
      <button class="offer" onclick={onChangeModel} title={t("status.cuda.offer.title")}>
        <Zap size={13} />
        {t("status.cuda.offer")}
      </button>
      <span class="sep"></span>
    {/if}
    <span class="item faint">RAM {memory(model.cpu_bytes)}{model.gpu_bytes ? ` · VRAM ${memory(model.gpu_bytes)}` : ""}</span>
  {/if}
</footer>

<style>
  footer {
    grid-column: 1 / -1;
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 0 18px;
    font-size: 11.5px;
    color: var(--faint);
    background: var(--void);
    border-top: 1px solid var(--rule);
    white-space: nowrap;
    overflow: hidden;
  }

  .state {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    height: 100%;
    color: var(--dim);
    transition: color var(--t-fast) var(--ease);
  }

  .state:hover {
    color: var(--bright);
  }

  .item {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    color: var(--dim);
  }

  .faint {
    color: var(--faint);
  }

  .queue {
    color: var(--amber);
  }

  .wants {
    color: var(--acid-text);
  }

  button.item:hover {
    color: var(--bright);
  }

  .sep {
    width: 1px;
    height: 11px;
    background: var(--rule-2);
  }

  .grow {
    flex: 1;
  }

  .meter {
    position: relative;
    width: 64px;
    height: 3px;
    background: var(--rule-2);
    overflow: hidden;
  }

  .meter span {
    display: block;
    height: 100%;
    background: var(--dim);
    transition: width var(--t-slow) var(--ease);
  }

  .badge {
    font-size: 10px;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .offer {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 1px 8px;
    border: 1px solid var(--acid);
    color: var(--acid-text);
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .offer:hover {
    background: var(--acid);
    color: var(--on-acid);
  }

  .offer.warn {
    border-color: var(--amber);
    color: var(--amber);
  }

  .offer.warn:hover {
    background: var(--amber);
    color: var(--void);
  }
</style>
