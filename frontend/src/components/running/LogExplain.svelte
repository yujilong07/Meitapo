<!-- An output explained by the model (decision 125), only on the user's press and after they have seen what goes:
     the end of the output, with the obvious secrets hidden and counted, shown whole before anything is sent.
     The words come as they are written, as for a commit. -->
<script lang="ts">
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Square from "@lucide/svelte/icons/square";
  import { ApiError } from "../../lib/api";
  import { refusalText, t, tf, tx } from "../../lib/i18n";
  import { blockRenderer, copyCode } from "../../lib/markdown";
  import { app, explainLog, notify, prepareLog, stopExplaining } from "../../lib/store.svelte";
  import type { LogPrepared } from "../../lib/types";

  let { project, kind, id, name, output }: { project: string; kind: "container" | "preview"; id: string; name: string; output: string } = $props();

  const what = $derived(`log-${kind}-${id}`);
  const found = $derived(app.explanations[`${project}:${what}`] ?? null);
  const busy = $derived(found?.status === "waiting" || found?.status === "writing");
  const blocks = blockRenderer();
  const html = $derived(blocks(found?.text ?? ""));

  let prepared = $state<LogPrepared | null>(null); // what the user is looking at, before it goes
  let working = $state(false);
  let failed = $state("");

  // Another output chosen: the text that waited for a press was of the first.
  $effect(() => {
    void what;
    prepared = null;
    failed = "";
  });

  const said = (error: unknown) => (error instanceof ApiError ? refusalText(error.code, error.params, error.message) : String(error));
  const hidden = $derived(
    prepared
      ? Object.entries(prepared.hidden)
          .map(([k, n]) => `${tx(`running.explain.hidden.${k}`)} ×${n}`)
          .join(", ")
      : "",
  );

  async function prepare() {
    working = true;
    failed = "";
    try {
      prepared = await prepareLog(project, output);
    } catch (e) {
      failed = said(e);
    } finally {
      working = false;
    }
  }

  async function send() {
    if (!prepared) return;
    working = true;
    failed = "";
    try {
      await explainLog(project, kind, id, name, prepared.text);
      prepared = null;
    } catch (e) {
      failed = said(e);
    } finally {
      working = false;
    }
  }
</script>

<section class="explain">
  <div class="head">
    <span class="cap">{t("running.explain.title")}</span>
    {#if busy}<span class="state faint"><i></i>{t(found?.status === "waiting" ? "history.explain.waiting" : "history.explain.writing")}</span>{/if}
    <span class="sp"></span>
    {#if busy}
      <button class="btn ghost small" onclick={() => stopExplaining(project, what).catch(notify)}><Square size={11} />{t("history.explain.stop")}</button>
    {:else if !prepared}
      <button class="btn ghost small" disabled={working || !output.trim()} onclick={prepare}>
        <Sparkles size={13} />{working ? t("running.explain.preparing") : found ? t("running.explain.again") : t("running.explain.ask")}
      </button>
    {/if}
  </div>

  {#if prepared}
    <div class="sheet">
      <p>{tf("running.explain.goes", { chars: String(prepared.chars) })}</p>
      {#if prepared.cut}<p class="faint">{t("running.explain.cut")}</p>{/if}
      <p>{hidden ? tf("running.explain.hidden", { what: hidden }) : t("running.explain.none_hidden")}</p>
      <p class="faint">{t("running.explain.risk")}</p>
      <details>
        <summary>{t("running.explain.show")}</summary>
        <pre class="goes" aria-label={t("running.explain.show")}>{prepared.text}</pre>
      </details>
      <div class="row">
        <button class="btn small primary" disabled={working} onclick={send}>{t("running.explain.send")}</button>
        <button class="btn small" disabled={working} onclick={() => (prepared = null)}>{t("running.act.cancel")}</button>
      </div>
    </div>
  {/if}
  {#if failed}<p class="note error">{failed}</p>{/if}

  {#if found}
    {#if found.text}
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div class="markdown words" onclick={copyCode}>{#each html as block, i (i)}{@html block}{/each}</div>
    {/if}
    {#if found.status === "stopped"}<p class="note">{t("history.explain.stopped")}</p>{/if}
    {#if found.status === "error"}<p class="note error">{refusalText(found.error_code ?? "", {}, found.error ?? "")}</p>{/if}
    {#if found.cut}<p class="note">{t(`history.explain.${found.cut}`)}</p>{/if}
    {#if found.status === "done"}<p class="given">{found.model} · {t("running.explain.where")}</p>{/if}
  {/if}
</section>

<style>
  section {
    margin-top: 18px;
  }

  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 30px;
  }

  .cap {
    color: var(--secondary);
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }

  .sp {
    flex: 1;
  }

  .state {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
  }

  .state i {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--accent);
    animation: pulse 1.2s var(--ease) infinite;
  }

  .sheet {
    margin: 6px 0 0;
    padding: 10px 12px;
    border: 1px solid var(--separator);
    border-radius: var(--r-s);
    font-size: 13px;
  }

  .sheet p {
    margin: 0 0 6px;
    line-height: 1.45;
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-top: 10px;
  }

  details {
    margin: 4px 0 0;
    font-size: 12px;
  }

  summary {
    cursor: pointer;
    color: var(--secondary);
  }

  .goes {
    margin: 6px 0 0;
    padding: 8px 10px;
    max-height: 30vh;
    overflow: auto;
    border: 1px solid var(--separator);
    border-radius: var(--r-s);
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    white-space: pre-wrap;
    word-break: break-all;
  }

  .words {
    margin-top: 8px;
    font-size: 13px;
  }

  .note {
    margin: 6px 0;
    color: var(--secondary);
    font-size: 12px;
  }

  .note.error {
    color: var(--red);
  }

  .given {
    margin: 6px 0 0;
    color: var(--tertiary);
    font-size: 11.5px;
  }
</style>
