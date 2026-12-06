<!-- The model, at the foot of the sidebar: its name and one line on how it is (ready and how
     fast, loading, a substitute running, stopped). A click opens the choice of models. -->
<script lang="ts">
  import Cpu from "@lucide/svelte/icons/cpu";
  import { speed } from "../../lib/format";
  import { phaseText, t, tf } from "../../lib/i18n";
  import { app } from "../../lib/store.svelte";

  let { onclick }: { onclick: () => void } = $props();

  const runtime = $derived(app.runtime);
  const model = $derived(runtime?.model ?? null);
  const substitute = $derived(runtime?.substitute?.running_name ? runtime.substitute : null);
  const chosen = $derived(runtime?.choices.find((c) => c.id === app.settings?.main_model?.id) ?? null);

  const name = $derived(substitute?.wanted_name ?? model?.model_name ?? chosen?.name ?? t("model.none"));

  const state = $derived.by((): { dot: "" | "load" | "warn" | "bad" | "off"; text: string; offer: boolean } => {
    if (!app.connected) return { dot: "bad", text: t("status.connecting"), offer: false };
    const phase = runtime?.phase ?? "detecting";
    if (substitute) return { dot: "warn", text: tf("model.substitute", { name: substitute.running_name ?? "" }), offer: false };
    if (phase === "ready" && model) {
      const tps = speed(model.est_decode_tps_empty ?? model.est_decode_tps);
      if (runtime?.cuda_offer) return { dot: "", text: t("status.cuda.offer"), offer: true };
      return { dot: "", text: tf("model.ready", { tps }), offer: false };
    }
    if (phase === "error") return { dot: "bad", text: t("model.stopped"), offer: false };
    if (phase === "stopped" || phase === "needs_setup") return { dot: "off", text: phaseText(phase), offer: false };
    const progress = runtime?.progress;
    const share = phase === "installing" && progress?.total ? ` · ${Math.round((100 * progress.done) / progress.total)}%` : "";
    return { dot: "load", text: `${phaseText(phase)}${share}`, offer: false };
  });
</script>

<button class="modelcard" {onclick} title={t("status.model.change")}>
  <span class="chip"><Cpu size={16} /></span>
  <span class="t">
    <b>{name}</b>
    <span class:offer={state.offer}><i class="dot {state.dot}"></i>{state.text}</span>
  </span>
</button>

<style>
  .modelcard {
    display: flex;
    align-items: center;
    gap: 9px;
    flex: 1;
    min-width: 0;
    padding: 8px;
    border-radius: var(--r-m);
    text-align: left;
    transition: background-color var(--t-fast);
  }

  .modelcard:hover {
    background: var(--hover);
  }

  .chip {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    flex: none;
    border-radius: 8px;
    background: var(--card);
    box-shadow: var(--shadow);
    color: var(--secondary);
  }

  .t {
    flex: 1;
    min-width: 0;
    line-height: 1.25;
  }

  .t b,
  .t span {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .t b {
    font-weight: 600;
  }

  .t span {
    font-size: 11.5px;
    color: var(--secondary);
  }

  .t span.offer {
    color: var(--accent);
  }

  .dot {
    display: inline-block;
    width: 7px;
    height: 7px;
    margin-right: 5px;
    vertical-align: 1px;
    border-radius: 50%;
    background: var(--green);
  }

  .dot.load {
    background: var(--accent);
    animation: live 1.6s ease-out infinite;
  }

  .dot.warn {
    background: var(--orange);
  }

  .dot.bad {
    background: var(--red);
  }

  .dot.off {
    background: var(--tertiary);
  }
</style>
