<script lang="ts">
  import Gauge from "@lucide/svelte/icons/gauge";
  import Zap from "@lucide/svelte/icons/zap";
  import Layers from "@lucide/svelte/icons/layers";
  import { memory, speed, tokens } from "../lib/format";
  import { phaseText, t, tf } from "../lib/i18n";
  import { app } from "../lib/store.svelte";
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
</script>

<footer>
  <button class="state" onclick={onChangeModel} title={t("status.model.change")}>
    <StatusDot />
    {app.connected ? phaseText(runtime?.phase ?? "detecting") : t("status.connecting")}
    {#if runtime?.phase === "installing" && progress?.total}
      · {progress.label} {Math.round((100 * progress.done) / progress.total)}%
    {/if}
  </button>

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
    gap: 12px;
    padding: 0 14px;
    font-size: 12px;
    color: var(--muted);
    background: var(--bg-side);
    border-top: 1px solid var(--border-soft);
    white-space: nowrap;
    overflow: hidden;
  }

  .state {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 2px 6px;
    margin-left: -6px;
    border-radius: 6px;
    color: var(--text);
  }

  .state:hover {
    background: var(--hover);
  }

  .item {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }

  .faint {
    color: var(--faint);
  }

  .sep {
    width: 1px;
    height: 12px;
    background: var(--border);
  }

  .grow {
    flex: 1;
  }

  .meter {
    width: 54px;
    height: 5px;
    border-radius: 3px;
    background: var(--border);
    overflow: hidden;
  }

  .meter span {
    display: block;
    height: 100%;
    background: var(--gradient);
    transition: width 0.3s;
  }

  .badge {
    padding: 0 6px;
    border-radius: 999px;
    font-size: 10.5px;
    background: var(--surface-2);
    color: var(--faint);
  }

  .offer {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border: 1px solid var(--accent);
    border-radius: 999px;
    background: none;
    color: var(--accent);
    font: inherit;
    cursor: pointer;
  }

  .offer.warn {
    border-color: var(--warn);
    color: var(--warn);
  }
</style>
