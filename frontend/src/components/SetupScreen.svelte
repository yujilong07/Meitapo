<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import Cpu from "@lucide/svelte/icons/cpu";
  import Download from "@lucide/svelte/icons/download";
  import HardDrive from "@lucide/svelte/icons/hard-drive";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import X from "@lucide/svelte/icons/x";
  import { bytes, memory, speed, tokens } from "../lib/format";
  import { errorText, noteText, t, tf } from "../lib/i18n";
  import { app, chooseModel, notify, retry, tryCuda } from "../lib/store.svelte";
  import type { BuildSpeed } from "../lib/types";

  let { dismissible, onClose }: { dismissible: boolean; onClose: () => void } = $props();

  const runtime = $derived(app.runtime!);
  const choices = $derived(runtime.choices);
  let picked = $state<string | null>(null);
  const key = (c: { id: string; quant: string }) => `${c.id}|${c.quant}`;
  const currentKey = $derived(app.settings?.main_model ? key(app.settings.main_model) : null);
  const selected = $derived(
    choices.find((c) => c.fits && key(c) === picked) ??
      choices.find((c) => c.fits && key(c) === currentKey) ??
      choices.find((c) => c.fits && c.recommended) ??
      choices.find((c) => c.fits),
  );
  const needsDownload = $derived(!!selected && (!selected.installed || !runtime.engine_installed));
  const isRunning = $derived(
    !!selected && runtime.phase === "ready" && runtime.model?.model_id === selected.id && runtime.model?.quant === selected.quant,
  );
  const hardware = $derived(
    [runtime.hardware.cpu, `${memory(runtime.hardware.ram_bytes)} RAM`, runtime.hardware.gpus.join(", ") || t("setup.hardware.nogpu")]
      .filter(Boolean)
      .join(" · "),
  );

  // Download speed, from successive progress events.
  let lastSample: { done: number; at: number } | null = null;
  let rate = $state(0);
  $effect(() => {
    const p = runtime.progress;
    if (!p) {
      lastSample = null;
      return;
    }
    const now = performance.now();
    if (lastSample && p.done > lastSample.done) {
      const instant = ((p.done - lastSample.done) / (now - lastSample.at)) * 1000;
      rate = rate ? rate * 0.8 + instant * 0.2 : instant;
    }
    lastSample = { done: p.done, at: now };
  });

  const buildName = (variant: string) => ({ cuda: "CUDA", vulkan: "Vulkan", cpu: "CPU", rocm: "ROCm" })[variant] ?? variant;
  const speedText = (s: BuildSpeed) =>
    tf("setup.cuda.speed", {
      build: buildName(s.variant),
      decode: speed(s.decode_tps),
      prefill: speed(s.prefill_tps),
      step: s.step_seconds.toFixed(1),
    });
  const trial = $derived(runtime.build_trial);
  const substitute = $derived(runtime.substitute);
  const substituteText = $derived.by(() => {
    if (!substitute) return "";
    const values = {
      wanted: substitute.wanted_name,
      needed: bytes(substitute.needed_bytes),
      ram: bytes(substitute.free_ram_bytes),
      gpu: bytes(substitute.free_gpu_bytes),
      running: substitute.running_name ?? "",
    };
    const free = substitute.free_gpu_bytes ? tf("substitute.free.gpu", values) : tf("substitute.free", values);
    return tf(substitute.running_name ? "substitute.running" : "substitute.none", { ...values, free });
  });
  const trialText = $derived.by(() => {
    if (!trial) return "";
    if (!trial.speeds.length) return tf("setup.cuda.no_gpu", { missing: trial.missing.join(", ") || "?" });
    return tf(trial.kept ? "setup.cuda.kept" : "setup.cuda.removed", {
      speeds: trial.speeds.map(speedText).join("; "),
    });
  });

  async function startCuda() {
    try {
      await tryCuda();
    } catch (error) {
      notify((error as Error).message ?? String(error));
    }
  }

  async function start() {
    if (!selected) return;
    try {
      await chooseModel(selected.id, selected.quant);
      if (dismissible) onClose();
    } catch (error) {
      notify((error as Error).message ?? String(error));
    }
  }
</script>

<div class="backdrop">
  <div class="card" role="dialog" aria-modal="true" aria-labelledby="setup-title">
    {#if dismissible}
      <button class="icon-btn close" title={t("setup.close")} onclick={onClose}><X size={17} /></button>
    {/if}
    <header>
      <span class="cap">MEITAPO</span>
      <div>
        <h2 id="setup-title">{dismissible ? t("setup.change.title") : t("setup.title")}</h2>
        <p>{dismissible ? t("setup.change.subtitle") : t("setup.subtitle")}</p>
      </div>
    </header>

    {#if runtime.phase === "detecting"}
      <div class="center"><span class="sweep" aria-hidden="true"><span></span></span><p>{t("setup.detecting")}</p></div>
    {:else if runtime.phase === "installing"}
      {@const p = runtime.progress}
      <div class="progress-block">
        <div class="progress-title">
          <Download size={16} />
          {t("setup.installing")} {p?.label ?? ""}
        </div>
        <div class="bar"><span style:width={p?.total ? `${(100 * p.done) / p.total}%` : "0%"}></span></div>
        <div class="progress-meta">
          <span>{bytes(p?.done)} / {bytes(p?.total)}</span>
          <span>{rate ? `${bytes(rate)}/s` : ""}</span>
        </div>
      </div>
    {:else if runtime.phase === "loading"}
      <div class="center"><span class="sweep" aria-hidden="true"><span></span></span><p>{t("setup.loading")}</p></div>
    {:else if runtime.phase === "measuring"}
      <div class="center"><span class="sweep" aria-hidden="true"><span></span></span><p>{t("setup.measuring")}</p></div>
    {:else if runtime.phase === "error"}
      <div class="error">
        <div class="error-title"><CircleAlert size={18} /> {t("setup.error")}</div>
        {#if errorText(runtime.error_code)}
          <p>{errorText(runtime.error_code)}</p>
        {:else}
          <pre>{runtime.error}</pre>
        {/if}
        <button class="btn ghost" onclick={() => retry().catch((e) => notify(String(e)))}>
          <RotateCw size={15} />
          {t("setup.retry")}
        </button>
      </div>
    {:else}
      {#if substitute}
        <div class="substitute">
          <CircleAlert size={16} />
          <span>{substituteText}</span>
          <button class="btn ghost" onclick={() => retry().catch((e) => notify(String(e)))}>
            <RotateCw size={15} />
            {t("substitute.retry")}
          </button>
        </div>
      {/if}
      <dl class="facts">
        <div><dt><Cpu size={15} /> {t("setup.hardware")}</dt><dd>{hardware}</dd></div>
        <div>
          <dt><CircleCheck size={15} /> {t("setup.engine")}</dt>
          <dd>{runtime.engine_installed ? t("setup.engine.ok") : t("setup.engine.missing")}</dd>
        </div>
        {#each runtime.engine_notes as note (note.code + note.message)}
          <div class="engine-note"><dt></dt><dd title={note.message}>{noteText(note)}</dd></div>
        {/each}
        {#if runtime.cuda_offer}
          {@const offer = runtime.cuda_offer}
          <div class="engine-note">
            <dt></dt>
            <dd>
              {tf("setup.cuda.offer", { size: bytes(offer.download_bytes) })}
              {#if offer.current}{tf("setup.cuda.now", { speed: speedText(offer.current) })}{/if}
              <button class="btn ghost cuda" onclick={startCuda}>
                <Download size={15} />
                {tf("setup.cuda.try", { size: bytes(offer.download_bytes) })}
              </button>
            </dd>
          </div>
        {:else if trial}
          <div class="engine-note"><dt></dt><dd>{trialText}</dd></div>
        {/if}
        <div><dt><HardDrive size={15} /> {t("setup.disk")}</dt><dd>{bytes(runtime.disk_free_bytes)}</dd></div>
      </dl>

      <h3>{t("setup.choose")}</h3>
      <div class="choices" role="radiogroup">
        {#each choices as choice (key(choice))}
          <button
            class="choice"
            class:selected={selected && key(selected) === key(choice)}
            role="radio"
            aria-checked={selected && key(selected) === key(choice)}
            disabled={!choice.fits}
            onclick={() => (picked = key(choice))}
          >
            <span class="radio"></span>
            <span class="choice-main">
              <span class="choice-name">
                {choice.name} <span class="quant">{choice.quant}</span>
                {#if choice.recommended}<span class="tag accent">{t("setup.recommended")}</span>{/if}
                {#if choice.installed}<span class="tag">{t("setup.installed")}</span>{/if}
                {#if choice.source === "ollama"}
                  <span class="tag" title={t("setup.from_ollama.title")}>{t("setup.from_ollama")}</span>
                {/if}
              </span>
              {#if choice.fits}
                <span class="choice-facts">
                  <span title={t("setup.speed.hint")}>
                    {speed(choice.est_decode_tps_empty)} → {speed(choice.est_decode_tps)} {t("unit.tps")}
                  </span>
                  <span>{t("setup.context")} {tokens(choice.context)}</span>
                  <span>{t("setup.size")} {bytes(choice.size_bytes)}</span>
                </span>
              {:else}
                <span class="choice-facts nofit">{t("setup.nofit").replace("{n}", memory(choice.needed_bytes))}</span>
              {/if}
            </span>
          </button>
        {/each}
      </div>
      {#each runtime.ollama_skipped as item (item.name)}
        <p class="hint" title={item.detail}>{tf(`ollama.skipped.${item.reason}`, { name: item.name })}</p>
      {/each}
      <p class="hint">{t("setup.speed")}: {t("setup.speed.hint")}</p>

      <footer>
        <button class="btn primary" disabled={!selected || isRunning} onclick={start}>
          {#if isRunning}{t("setup.running")}{:else if needsDownload}<Download size={16} /> {t("setup.download")}{:else}{t("setup.start")}{/if}
        </button>
      </footer>
    {/if}
  </div>
</div>

<style>
  .backdrop {
    position: fixed;
    inset: 0;
    display: grid;
    place-items: center;
    padding: 24px;
    background: color-mix(in srgb, var(--void) 84%, transparent);
    z-index: 20;
    animation: fade var(--t) var(--ease) both;
  }

  .card {
    position: relative;
    width: min(680px, 100%);
    max-height: 100%;
    overflow-y: auto;
    padding: 26px 28px 24px;
    background: var(--panel);
    border: 1px solid var(--rule-2);
    border-top: 1px solid var(--acid);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .close {
    position: absolute;
    top: 12px;
    right: 12px;
  }

  header {
    display: grid;
    gap: 8px;
    margin-bottom: 22px;
  }

  h2 {
    margin: 0;
    font: 300 24px/1.25 var(--font);
    letter-spacing: -0.01em;
    color: var(--bright);
  }

  header p {
    margin: 4px 0 0;
    color: var(--dim);
  }

  .facts {
    display: grid;
    margin: 0 0 24px;
    border-top: 1px solid var(--rule);
  }

  .facts div {
    display: grid;
    grid-template-columns: 190px 1fr;
    gap: 12px;
    padding: 8px 0;
    border-bottom: 1px solid var(--rule);
  }

  .facts .engine-note {
    border-bottom: 0;
    padding-top: 0;
    color: var(--dim);
  }

  dt {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    color: var(--faint);
  }

  dd {
    margin: 0;
  }

  .cuda {
    display: flex;
    margin-top: 8px;
  }

  .substitute {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 8px 10px;
    align-items: start;
    margin: 0 0 18px;
    padding: 4px 0 4px 14px;
    border-left: 1px solid var(--amber);
    color: var(--text);
  }

  .substitute :global(svg) {
    color: var(--amber);
  }

  .substitute .btn {
    grid-column: 2;
    justify-self: start;
  }

  h3 {
    margin: 0 0 10px;
    font-size: 10.5px;
    font-weight: 400;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .choices {
    display: grid;
    border-top: 1px solid var(--rule);
  }

  .choice {
    display: flex;
    gap: 14px;
    align-items: flex-start;
    padding: 12px 12px 12px 10px;
    border-bottom: 1px solid var(--rule);
    text-align: left;
    box-shadow: inset 0 0 0 transparent;
    transition:
      background var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .choice:hover:not(:disabled) {
    background: var(--hover);
  }

  .choice:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .nofit {
    color: var(--amber);
  }

  .choice.selected {
    background: var(--raise);
    box-shadow: inset 2px 0 0 var(--acid);
  }

  .radio {
    flex: none;
    position: relative;
    width: 11px;
    height: 11px;
    margin-top: 4px;
    border: 1px solid var(--dim);
    transition: border-color var(--t-fast) var(--ease);
  }

  .radio::after {
    content: "";
    position: absolute;
    inset: 2px;
    background: var(--acid);
    transform: scale(0);
    transition: transform var(--t) var(--ease);
  }

  .selected .radio {
    border-color: var(--acid);
  }

  .selected .radio::after {
    transform: scale(1);
  }

  .choice-main {
    display: grid;
    gap: 4px;
  }

  .choice-name {
    font-family: var(--font);
    font-size: 14px;
    color: var(--bright);
  }

  .quant {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--dim);
  }

  .tag {
    display: inline-block;
    margin-left: 8px;
    padding: 0 6px;
    font-family: var(--mono);
    font-size: 10px;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    border: 1px solid var(--rule-2);
    color: var(--dim);
    vertical-align: 2px;
  }

  .tag.accent {
    border-color: var(--acid);
    color: var(--acid-text);
  }

  .choice-facts {
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    font-size: 11.5px;
    color: var(--dim);
  }

  .hint {
    margin: 10px 2px 0;
    font-size: 11.5px;
    color: var(--faint);
  }

  footer {
    display: flex;
    justify-content: flex-end;
    margin-top: 22px;
  }

  .center {
    display: grid;
    justify-items: center;
    gap: 16px;
    padding: 34px 0 14px;
    color: var(--dim);
  }

  /* an indeterminate line while something without a known length runs */
  .sweep {
    position: relative;
    display: block;
    width: 160px;
    height: 1px;
    background: var(--rule-2);
    overflow: hidden;
  }

  .sweep span {
    position: absolute;
    inset: 0;
    width: 33%;
    background: var(--acid);
    animation: sweep 1.3s var(--ease) infinite;
  }

  .progress-block {
    padding: 10px 0 4px;
  }

  .progress-title {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 14px;
    color: var(--bright);
  }

  .bar {
    height: 3px;
    background: var(--rule-2);
    overflow: hidden;
  }

  .bar span {
    display: block;
    height: 100%;
    background: var(--acid);
    transition: width var(--t-slow) var(--ease);
  }

  .progress-meta {
    display: flex;
    justify-content: space-between;
    margin-top: 8px;
    font-size: 11.5px;
    color: var(--dim);
  }

  .error-title {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--red);
  }

  .error p {
    font-family: var(--font);
  }

  .error pre {
    margin: 12px 0 16px;
    padding: 12px;
    max-height: 220px;
    overflow: auto;
    background: var(--void);
    border: 1px solid var(--rule);
    font-family: var(--mono);
    font-size: 12px;
    white-space: pre-wrap;
  }
</style>
