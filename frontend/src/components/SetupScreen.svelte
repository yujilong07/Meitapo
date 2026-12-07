<!-- Choosing the model. On first run it takes the whole window: a welcome, what this
     computer has, the models that fit, and the progress of the download and the first
     start. Later (changing the model) the same choice opens as a dialog. -->
<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Cpu from "@lucide/svelte/icons/cpu";
  import Download from "@lucide/svelte/icons/download";
  import Gpu from "@lucide/svelte/icons/gpu";
  import MemoryStick from "@lucide/svelte/icons/memory-stick";
  import HardDrive from "@lucide/svelte/icons/hard-drive";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import X from "@lucide/svelte/icons/x";
  import { bytes, memory, speed, tokens } from "../lib/format";
  import { errorText, noteText, t, tf } from "../lib/i18n";
  import { untrack } from "svelte";
  import { app, chooseModel, notify, retry, tryCuda } from "../lib/store.svelte";
  import type { BuildSpeed } from "../lib/types";

  let { dismissible, onClose }: { dismissible: boolean; onClose: () => void } = $props();

  // First run: no model was ever chosen when this opened. It stays first run through the
  // download and the first start; a later download or a model that stopped is shown as
  // the choice of a model, never as the welcome again.
  const first = untrack(() => !app.settings?.main_model);
  // The running model's speed is measured once `meitapo bench` (or the first start) measured it.
  const measured = (c: { id: string; quant: string }) =>
    runtime.calibrated && runtime.model?.model_id === c.id && runtime.model?.quant === c.quant;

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
      notify(error);
    }
  }

  async function start() {
    if (!selected) return;
    try {
      await chooseModel(selected.id, selected.quant);
      if (dismissible) onClose();
    } catch (error) {
      notify(error);
    }
  }
</script>

<div class="layer" class:full={first}>
  <div class="box" role="dialog" aria-modal="true" aria-labelledby="setup-title">
    {#if dismissible}
      <button class="icon-btn close" title={t("setup.close")} aria-label={t("setup.close")} onclick={onClose}><X size={17} /></button>
    {/if}
    {#if first}<img class="logo" src="./icon.svg" alt="" />{/if}
    <h1 id="setup-title">{first ? t("setup.welcome") : t("setup.change.title")}</h1>
    <p class="lead">
      {#if first}{t("setup.subtitle")} {t("chat.welcome.text")}{:else}{t("setup.change.subtitle")}{/if}
    </p>

    {#if runtime.phase === "detecting"}
      <div class="detect"><span class="spinner"></span>{t("setup.detecting")}</div>
    {:else if runtime.phase === "installing"}
      {@const p = runtime.progress}
      <div class="phase">
        <div class="phase-title"><Download size={15} /> {t("setup.installing")} {p?.label ?? ""}</div>
        <div class="bar"><i style:width={p?.total ? `${(100 * p.done) / p.total}%` : "0%"}></i></div>
        <small>
          <span>{bytes(p?.done)} / {bytes(p?.total)}</span>
          <span>{rate ? `${bytes(rate)}/s` : ""}</span>
        </small>
      </div>
    {:else if runtime.phase === "loading" || runtime.phase === "measuring"}
      <div class="phase">
        <div class="bar sweep"><i></i></div>
        <small><span>{runtime.phase === "loading" ? t("setup.loading") : t("setup.measuring")}</span></small>
      </div>
    {:else if runtime.phase === "error"}
      <div class="problem">
        <div class="problem-title"><CircleAlert size={17} /> {t("setup.error")}</div>
        {#if errorText(runtime.error_code)}
          <p>{errorText(runtime.error_code)}</p>
        {:else}
          <pre>{runtime.error}</pre>
        {/if}
        <button class="btn" onclick={() => retry().catch((e) => notify(e))}><RotateCw size={14} /> {t("setup.retry")}</button>
      </div>
    {:else}
      {#if substitute}
        <div class="warn">
          <CircleAlert size={16} />
          <span>{substituteText}</span>
          <button class="btn small" onclick={() => retry().catch((e) => notify(e))}><RotateCw size={13} /> {t("substitute.retry")}</button>
        </div>
      {/if}

      <div class="hw" aria-label={t("setup.hardware")}>
        <span><Cpu size={14} /><b>{runtime.hardware.cpu}</b></span>
        <span><MemoryStick size={14} /><b>{memory(runtime.hardware.ram_bytes)}</b> {t("setup.ram")}</span>
        {#each runtime.hardware.gpus as gpu, i (i)}
          <span><Gpu size={14} /><b>{gpu}</b></span>
        {:else}
          <span><Gpu size={14} />{t("setup.hardware.nogpu")}</span>
        {/each}
        <span><HardDrive size={14} />{t("setup.disk")} <b>{bytes(runtime.disk_free_bytes)}</b></span>
      </div>

      <div class="models" role="radiogroup" aria-label={t("setup.choose")}>
        {#each choices as choice (key(choice))}
          {@const on = !!selected && key(selected) === key(choice)}
          <button class="mrow" class:on role="radio" aria-checked={on} disabled={!choice.fits} onclick={() => (picked = key(choice))}>
            <b>{choice.name} <span class="quant">{choice.quant}</span></b>
            <span class="tags">
              {#if choice.recommended}<span class="tag ac">{t("setup.recommended")}</span>{/if}
              {#if choice.installed}<span class="tag">{t("setup.installed")}</span>{/if}
              {#if choice.source === "ollama"}<span class="tag" title={t("setup.from_ollama.title")}>{t("setup.from_ollama")}</span>{/if}
            </span>
            {#if choice.fits}
              <span class="nums">
                <span title={t("setup.speed.hint")}>
                  {speed(choice.est_decode_tps_empty)} → {speed(choice.est_decode_tps)} {t("unit.tps")} <span class="faint">{measured(choice) ? t("settings.engine.measured") : t("settings.engine.estimated")}</span>
                </span>
                <span>{t("setup.context")} {tokens(choice.context)}</span>
                <span>{t("setup.size")} {bytes(choice.size_bytes)}</span>
              </span>
            {:else}
              <span class="why">{t("setup.nofit").replace("{n}", memory(choice.needed_bytes))}</span>
            {/if}
          </button>
        {/each}
      </div>

      <div class="notes">
        <p>{t("setup.engine")}: {runtime.engine_installed ? t("setup.engine.ok") : t("setup.engine.missing")}</p>
        {#each runtime.engine_notes as note (note.code + note.message)}
          <p title={note.message}>{noteText(note)}</p>
        {/each}
        {#if runtime.cuda_offer}
          {@const offer = runtime.cuda_offer}
          <p>
            {tf("setup.cuda.offer", { size: bytes(offer.download_bytes) })}
            {#if offer.current}{tf("setup.cuda.now", { speed: speedText(offer.current) })}{/if}
          </p>
          <p><button class="btn small" onclick={startCuda}><Download size={13} /> {tf("setup.cuda.try", { size: bytes(offer.download_bytes) })}</button></p>
        {:else if trial}
          <p>{trialText}</p>
        {/if}
        {#each runtime.ollama_skipped as item (item.name)}
          <p title={item.detail}>{tf(`ollama.skipped.${item.reason}`, { name: item.name })}</p>
        {/each}
        <p>{t("setup.speed")}: {t("setup.speed.hint")}</p>
      </div>

      <div class="actions">
        <button class="btn primary big" disabled={!selected || isRunning} onclick={start}>
          {#if isRunning}{t("setup.running")}{:else if needsDownload}<Download size={16} /> {t("setup.download")}{:else}{t("setup.start")}{/if}
        </button>
      </div>
    {/if}
  </div>
</div>

<style>
  /* first run: the whole window; changing the model: a dialog over the work */
  .layer {
    position: fixed;
    inset: 0;
    z-index: 30;
    display: grid;
    place-items: center;
    padding: 24px;
    overflow: auto;
    background: var(--scrim);
    animation: fade var(--t) var(--ease-out) both;
  }

  .layer.full {
    background: var(--window);
  }

  .box {
    position: relative;
    width: min(620px, 100%);
    padding: 26px 28px 24px;
    border-radius: var(--r-xl);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .full .box {
    padding: 30px 0;
    border: 0;
    background: none;
    box-shadow: none;
  }

  .close {
    position: absolute;
    top: 12px;
    right: 12px;
  }

  .logo {
    display: block;
    width: 64px;
    height: 64px;
    filter: drop-shadow(0 6px 14px rgba(13, 106, 120, 0.25));
  }

  h1 {
    margin: 0;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.02em;
  }

  .full h1 {
    margin-top: 18px;
    font-size: 28px;
  }

  .lead {
    margin: 6px 0 0;
    color: var(--secondary);
    line-height: 1.5;
  }

  .full .lead {
    font-size: 14px;
  }

  .detect {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-top: 20px;
    color: var(--secondary);
  }

  .detect .spinner {
    color: var(--accent);
  }

  .hw {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 16px;
    margin-top: 18px;
    padding: 10px 12px;
    border-radius: var(--r-m);
    background: var(--fill);
    font-size: 12.5px;
    color: var(--secondary);
  }

  .hw span {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .hw b {
    font-weight: 550;
    color: var(--label);
  }

  .models {
    display: grid;
    gap: 6px;
    margin-top: 12px;
  }

  .mrow {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 4px 10px;
    width: 100%;
    padding: 11px 13px;
    border-radius: var(--r-m);
    border: 1px solid var(--separator);
    text-align: left;
    transition:
      border-color var(--t),
      background-color var(--t);
  }

  .mrow:hover:not(:disabled) {
    border-color: var(--fill-2);
  }

  .mrow.on {
    border-color: var(--accent);
    background: var(--accent-soft);
  }

  .mrow:disabled {
    opacity: 0.55;
  }

  .mrow b {
    font-weight: 600;
  }

  .quant {
    font: 400 11.5px var(--mono);
    color: var(--tertiary);
  }

  .tags {
    display: flex;
    gap: 5px;
    justify-content: flex-end;
  }

  .nums {
    grid-column: 1 / 3;
    display: flex;
    flex-wrap: wrap;
    gap: 4px 16px;
    font-size: 12px;
    color: var(--secondary);
  }

  .why {
    grid-column: 1 / 3;
    font-size: 12px;
    color: var(--orange);
  }

  .notes {
    margin-top: 10px;
    font-size: 12.5px;
    line-height: 1.5;
    color: var(--secondary);
  }

  .notes p {
    margin: 4px 0 0;
  }

  .actions {
    display: flex;
    justify-content: flex-end;
    margin-top: 20px;
  }

  .full .actions {
    justify-content: flex-start;
  }

  .btn.big {
    height: 36px;
    padding: 0 20px;
  }

  .phase {
    margin-top: 22px;
  }

  .phase-title {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
    font-weight: 550;
  }

  .bar {
    position: relative;
    height: 8px;
    border-radius: 4px;
    background: var(--fill-2);
    overflow: hidden;
  }

  .bar i {
    display: block;
    height: 100%;
    border-radius: 4px;
    background: var(--accent);
    transition: width 0.9s var(--ease-out);
  }

  /* a step without a known length: a part of the bar runs across */
  .bar.sweep i {
    position: absolute;
    inset: 0;
    width: 33%;
    animation: sweep 1.3s var(--ease) infinite;
  }

  .phase small {
    display: flex;
    justify-content: space-between;
    gap: 20px;
    margin-top: 8px;
    font-size: 12.5px;
    line-height: 1.45;
    color: var(--secondary);
  }

  .warn,
  .problem {
    margin-top: 18px;
    padding: 12px 14px;
    border-radius: var(--r-m);
  }

  .warn {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 8px 10px;
    align-items: start;
    background: var(--orange-soft);
  }

  .warn :global(svg) {
    color: var(--orange);
  }

  .warn .btn {
    grid-column: 2;
    justify-self: start;
  }

  .problem {
    background: var(--red-soft);
  }

  .problem-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    color: var(--red);
  }

  .problem p {
    margin: 8px 0 12px;
    line-height: 1.5;
  }

  .problem pre {
    margin: 10px 0 12px;
    padding: 10px 12px;
    max-height: 220px;
    overflow: auto;
    border-radius: var(--r-s);
    background: var(--card);
    font-size: 12px;
    white-space: pre-wrap;
  }
</style>
