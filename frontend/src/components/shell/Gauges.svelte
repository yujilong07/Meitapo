<!-- What the work depends on, at a glance, above the model card: how full the context of the open
     chat is (from its last answer), how much memory the model takes of the computer, and the mode
     and share of the machine the user chose. Numbers the core already sends; nothing is estimated here. -->
<script lang="ts">
  import { memory, tokens } from "../../lib/format";
  import { t, tf, tx } from "../../lib/i18n";
  import { app } from "../../lib/store.svelte";

  const model = $derived(app.runtime?.model ?? null);
  const ram = $derived(app.runtime?.hardware.ram_bytes ?? null);
  const context = $derived(model?.context ?? null);
  // the last answer of the open chat says how many tokens its context held then
  const used = $derived(app.current?.messages.findLast((m) => m.stats)?.stats?.context_used ?? null);
  const held = $derived(model ? model.cpu_bytes + model.gpu_bytes : null);

  const fraction = (part: number | null, whole: number | null) => (part != null && whole ? Math.min(1, part / whole) : 0);
  const contextFull = $derived(fraction(used, context) >= 0.85);

  const contextText = $derived(
    context == null ? "—" : used != null ? `${tokens(used)} ${t("gauge.of")} ${tokens(context)}` : tf("gauge.context.upto", { n: tokens(context) }),
  );
  const memoryText = $derived(held != null && ram != null ? `${memory(held)} ${t("gauge.of")} ${memory(ram)}` : "—");
  const modeText = $derived(app.settings ? tx(`settings.speed.${app.settings.speed}`) : "—");
  const shareText = $derived(app.settings ? `${app.settings.share} %` : "—");
</script>

<section class="gauges" aria-label={t("gauge.title")}>
  <h6>{t("gauge.title")}</h6>

  <div class="row"><span>{t("gauge.context")}</span><b>{contextText}</b></div>
  <div class="meter" class:full={contextFull} role="meter" aria-label={t("gauge.context")} aria-valuemin="0" aria-valuemax={context ?? 0} aria-valuenow={used ?? 0}>
    <i style:width="{fraction(used, context) * 100}%"></i>
  </div>

  <div class="row"><span>{t("gauge.memory")}</span><b>{memoryText}</b></div>
  <div class="meter" role="meter" aria-label={t("gauge.memory")} aria-valuemin="0" aria-valuemax={ram ?? 0} aria-valuenow={held ?? 0}>
    <i style:width="{fraction(held, ram) * 100}%"></i>
  </div>

  <div class="row"><span>{t("gauge.mode")}</span><b class="cap">{modeText}</b></div>
  <div class="row"><span>{t("gauge.share")}</span><b>{shareText}</b></div>
</section>

<style>
  .gauges {
    margin: 0 0 10px;
    padding: 12px 12px 6px;
    border-radius: var(--r-m);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow);
    animation: rise var(--t-slow) var(--ease) both;
  }

  h6 {
    margin: 0 0 8px;
    font-size: 11px;
    font-weight: 600;
    color: var(--tertiary);
  }

  /* the name above, the value below: a value is never cut in a narrow sidebar */
  .row {
    display: flex;
    flex-direction: column;
    gap: 1px;
    min-width: 0;
  }

  .row span {
    font-size: 11.5px;
    color: var(--tertiary);
  }

  .row b.cap {
    text-transform: capitalize;
  }

  .row b {
    min-width: 0;
    overflow: hidden;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--label);
    font-variant-numeric: tabular-nums;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .meter {
    height: 4px;
    margin: 5px 0 10px;
    border-radius: 2px;
    background: var(--fill);
    overflow: hidden;
  }

  .meter i {
    display: block;
    height: 100%;
    border-radius: inherit;
    background: var(--accent);
    transition: width var(--t-slow) var(--ease-out);
  }

  /* the context nearly full: the colour says so before the model has to cut anything */
  .meter.full i {
    background: var(--orange);
  }
</style>
