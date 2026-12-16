<!-- The commit in the model's words: asked for with a button, shown as it is written, with what the model was
     and was not given of it. -->
<script lang="ts">
  import RotateCw from "@lucide/svelte/icons/rotate-cw";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Square from "@lucide/svelte/icons/square";
  import { untrack } from "svelte";
  import { refusalText, t, tn, tx } from "../../lib/i18n";
  import { blockRenderer, copyCode } from "../../lib/markdown";
  import { app, explain, loadExplanation, notify, stopExplaining } from "../../lib/store.svelte";
  import type { GitDetail } from "../../lib/types";

  let { project, detail }: { project: string; detail: GitDetail } = $props();

  const what = $derived(detail.hash || "working");
  const found = $derived(app.explanations[`${project}:${what}`] ?? null);
  const busy = $derived(found?.status === "waiting" || found?.status === "writing");
  const blocks = blockRenderer();
  const html = $derived(blocks(found?.text ?? ""));

  // Read with the commit, each time it is read: what is not committed moves on.
  $effect(() => {
    void detail;
    untrack(() => loadExplanation(project, what).catch(notify));
  });
</script>

<section class="explanation">
  <div class="head">
    <span class="cap">{t("history.explain.title")}</span>
    {#if busy}
      <span class="state faint"><i></i>{t(found?.status === "waiting" ? "history.explain.waiting" : "history.explain.writing")}</span>
    {/if}
    <span class="sp"></span>
    {#if busy}
      <button class="btn ghost small stop" onclick={() => stopExplaining(project, what).catch(notify)}>
        <Square size={11} />{t("history.explain.stop")}
      </button>
    {:else}
      <button class="btn ghost small ask" onclick={() => explain(project, what, !!found).catch(notify)}>
        {#if found}<RotateCw size={13} />{t("history.explain.again")}{:else}<Sparkles size={13} />{t("history.explain")}{/if}
      </button>
    {/if}
  </div>
  {#if found}
    {#if found.stale}<p class="note">{t("history.explain.stale")}</p>{/if}
    {#if found.text}
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div class="markdown words" onclick={copyCode}>{#each html as block, i (i)}{@html block}{/each}</div>
    {/if}
    {#if found.status === "stopped"}<p class="note">{t("history.explain.stopped")}</p>{/if}
    {#if found.status === "error"}<p class="note error">{refusalText(found.error_code ?? "", {}, found.error ?? "")}</p>{/if}
    {#if found.cut}<p class="note">{t(`history.explain.${found.cut}`)}</p>{/if}
    {#if found.status === "done"}
      <p class="given">{found.model} · {tn("history.explain.read", found.read)}</p>
      {#if found.partly.length || found.left_out.length}
        <details>
          <summary>{t("history.explain.missed")}</summary>
          <ul>
            {#each found.partly as path (path)}<li><code>{path}</code> · {t("history.explain.why.cut")}</li>{/each}
            {#each found.left_out as file (file.path)}<li><code>{file.path}</code> · {tx(`history.explain.why.${file.why}`)}</li>{/each}
          </ul>
        </details>
      {/if}
    {/if}
  {/if}
</section>

<style>
  section {
    margin-top: 16px;
  }

  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 30px;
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

  .words {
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

  .given,
  details {
    margin: 6px 0 0;
    color: var(--tertiary);
    font-size: 11.5px;
  }

  summary {
    cursor: pointer;
  }

  ul {
    margin: 4px 0 0;
    padding-left: 16px;
    overflow-wrap: anywhere;
  }
</style>
