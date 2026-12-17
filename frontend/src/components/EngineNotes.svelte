<!-- About the llama.cpp build and the models found elsewhere: why the build is the one it
     is, the offer of the CUDA build (and how its try went), Ollama models that cannot run.
     Shown wherever the model is chosen (the setup screen, the model store). -->
<script lang="ts">
  import Download from "@lucide/svelte/icons/download";
  import type { Snippet } from "svelte";
  import { bytes, speed } from "../lib/format";
  import { noteText, t, tf } from "../lib/i18n";
  import { app, notify, tryCuda } from "../lib/store.svelte";
  import type { BuildSpeed } from "../lib/types";

  let { children }: { children?: Snippet } = $props();

  const runtime = $derived(app.runtime!);
  const trial = $derived(runtime.build_trial);

  const buildName = (variant: string) => ({ cuda: "CUDA", vulkan: "Vulkan", cpu: "CPU", rocm: "ROCm" })[variant] ?? variant;
  const speedText = (s: BuildSpeed) =>
    tf("setup.cuda.speed", {
      build: buildName(s.variant),
      decode: speed(s.decode_tps),
      prefill: speed(s.prefill_tps),
      step: s.step_seconds.toFixed(1),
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
</script>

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
  {#each runtime.found_skipped as item (item.app + item.name)}
    <p title={item.detail}>{tf(`found.skipped.${item.reason}`, { name: item.name, from: t(`app.from.${item.app}` as never) })}</p>
  {/each}
  {@render children?.()}
</div>

<style>
  .notes {
    font-size: 12.5px;
    line-height: 1.5;
    color: var(--secondary);
  }

  .notes :global(p) {
    margin: 4px 0 0;
  }
</style>
