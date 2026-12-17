<!-- The saved model does not fit in the memory free now: what runs instead, and a retry.
     Shown wherever the model is chosen (the setup screen, the model store). -->
<script lang="ts">
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import { bytes } from "../lib/format";
  import { t, tf } from "../lib/i18n";
  import { app, notify, retry } from "../lib/store.svelte";

  const substitute = $derived(app.runtime?.substitute ?? null);
  const text = $derived.by(() => {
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
</script>

{#if substitute}
  <div class="warn">
    <CircleAlert size={16} />
    <span>{text}</span>
    <button class="btn small" onclick={() => retry().catch((e) => notify(e))}><RotateCw size={13} /> {t("substitute.retry")}</button>
  </div>
{/if}

<style>
  .warn {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 8px 10px;
    align-items: start;
    padding: 12px 14px;
    border-radius: var(--r-m);
    background: var(--orange-soft);
  }

  .warn :global(svg) {
    color: var(--orange);
  }

  .warn .btn {
    grid-column: 2;
    justify-self: start;
  }
</style>
