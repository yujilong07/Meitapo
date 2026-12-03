<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import Cpu from "@lucide/svelte/icons/cpu";
  import Download from "@lucide/svelte/icons/download";
  import HardDrive from "@lucide/svelte/icons/hard-drive";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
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
      <img src="./icon.svg" alt="" />
      <div>
        <h2 id="setup-title">{dismissible ? t("setup.change.title") : t("setup.title")}</h2>
        <p>{dismissible ? t("setup.change.subtitle") : t("setup.subtitle")}</p>
      </div>
    </header>

    {#if runtime.phase === "detecting"}
      <div class="center"><LoaderCircle class="spin" size={28} /><p>{t("setup.detecting")}</p></div>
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
      <div class="center"><LoaderCircle class="spin" size={28} /><p>{t("setup.loading")}</p></div>
    {:else if runtime.phase === "measuring"}
      <div class="center"><LoaderCircle class="spin" size={28} /><p>{t("setup.measuring")}</p></div>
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
    background: color-mix(in srgb, var(--bg) 70%, transparent);
    backdrop-filter: blur(6px);
    z-index: 20;
  }

  .card {
    position: relative;
    width: min(640px, 100%);
    max-height: 100%;
    overflow-y: auto;
    padding: 28px;
    border-radius: 20px;
    background: var(--surface);
    border: 1px solid var(--border);
    box-shadow: var(--shadow);
  }

  .close {
    position: absolute;
    top: 14px;
    right: 14px;
  }

  header {
    display: flex;
    gap: 16px;
    align-items: center;
    margin-bottom: 22px;
  }

  header img {
    width: 48px;
    height: 48px;
  }

  h2 {
    margin: 0;
    font-size: 20px;
    letter-spacing: -0.2px;
  }

  header p {
    margin: 2px 0 0;
    color: var(--muted);
    font-size: 13.5px;
  }

  .facts {
    display: grid;
    gap: 8px;
    margin: 0 0 22px;
    padding: 14px 16px;
    border-radius: var(--radius);
    background: var(--surface-2);
  }

  .facts div {
    display: grid;
    grid-template-columns: 190px 1fr;
    gap: 12px;
    font-size: 13px;
  }

  dt {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    color: var(--muted);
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
    margin: 0 0 14px;
    padding: 12px 14px;
    border-radius: var(--radius);
    background: color-mix(in srgb, var(--warn) 12%, transparent);
    font-size: 13px;
  }

  .substitute .btn {
    grid-column: 2;
    justify-self: start;
  }

  h3 {
    margin: 0 0 10px;
    font-size: 14px;
  }

  .choices {
    display: grid;
    gap: 8px;
  }

  .choice {
    display: flex;
    gap: 12px;
    align-items: flex-start;
    padding: 12px 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    text-align: left;
    transition:
      border-color 0.15s,
      background 0.15s;
  }

  .choice:hover:not(:disabled) {
    background: var(--surface-2);
  }

  .choice:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }

  .nofit {
    color: var(--warn);
  }

  .choice.selected {
    border-color: var(--accent);
    background: var(--accent-soft);
  }

  .radio {
    flex: none;
    width: 16px;
    height: 16px;
    margin-top: 2px;
    border-radius: 50%;
    border: 2px solid var(--border);
  }

  .selected .radio {
    border: 5px solid var(--accent);
  }

  .choice-main {
    display: grid;
    gap: 4px;
  }

  .choice-name {
    font-weight: 600;
  }

  .quant {
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 500;
    color: var(--muted);
  }

  .tag {
    display: inline-block;
    margin-left: 6px;
    padding: 0 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: var(--surface-2);
    color: var(--muted);
    vertical-align: 1px;
  }

  .tag.accent {
    background: var(--gradient);
    color: var(--on-accent);
  }

  .choice-facts {
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    font-size: 12.5px;
    color: var(--muted);
  }

  .hint {
    margin: 10px 2px 0;
    font-size: 12px;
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
    gap: 12px;
    padding: 30px 0 10px;
    color: var(--muted);
  }

  .progress-block {
    padding: 10px 0 4px;
  }

  .progress-title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 600;
    margin-bottom: 12px;
  }

  .bar {
    height: 8px;
    border-radius: 4px;
    background: var(--surface-2);
    overflow: hidden;
  }

  .bar span {
    display: block;
    height: 100%;
    background: var(--gradient);
    transition: width 0.25s;
  }

  .progress-meta {
    display: flex;
    justify-content: space-between;
    margin-top: 8px;
    font-size: 12.5px;
    color: var(--muted);
  }

  .error-title {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--err);
    font-weight: 600;
  }

  .error pre {
    margin: 12px 0 16px;
    padding: 12px;
    max-height: 220px;
    overflow: auto;
    border-radius: var(--radius-sm);
    background: var(--code-bg);
    font-family: var(--mono);
    font-size: 12px;
    white-space: pre-wrap;
  }
</style>
