<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Square from "@lucide/svelte/icons/square";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import WandSparkles from "@lucide/svelte/icons/wand-sparkles";
  import X from "@lucide/svelte/icons/x";
  import { refusalText, t, tx } from "../lib/i18n";
  import { renderMarkdown } from "../lib/markdown";
  import { app, decideFix, notify, proposeFix, stopReview, undoFix } from "../lib/store.svelte";
  import type { FileReview, Finding } from "../lib/types";
  import DiffBlock from "./DiffBlock.svelte";

  const review = $derived(app.review!);
  const reviewable = $derived(review.files.filter((f) => !f.skipped));
  const finished = $derived(reviewable.filter((f) => f.state === "done" || f.state === "error").length);
  let openDiffs = $state<Record<string, boolean>>({});
  let busy = $state<string | null>(null);

  const target = $derived(
    review.target.mode === "working"
      ? t("review.mode.working")
      : `${tx(`review.mode.${review.target.mode}`)} ${review.target.base ?? ""}`.trim(),
  );

  async function act(id: string, action: () => Promise<void>) {
    busy = id;
    try {
      await action();
    } catch (error) {
      notify(error);
    } finally {
      busy = null;
    }
  }

  /** Tool findings with a code are worded by the UI, in its language; the model's are shown as written. */
  function text(finding: Finding, part: "title" | "text"): string {
    const key = `check.${finding.code}.${part}`;
    const own = finding.code ? tx(key) : key;
    if (own !== key) return own;
    return part === "title" ? finding.title : finding.explanation;
  }

  const fileState = (f: FileReview) =>
    f.skipped ? `${t("review.file.skipped")}: ${tx(`review.skip.${f.skipped}`)}` : tx(`review.file.${f.state}`);
</script>

<div class="page">
  <header>
    <div>
      <h1>{review.repo}</h1>
      <p>{target} · {tx(`review.status.${review.status}`)}</p>
    </div>
    {#if review.status === "running"}
      <div class="progress">
        <span>{t("review.progress")}: {finished} / {reviewable.length}</span>
        <div class="bar"><span style:width={`${reviewable.length ? (100 * finished) / reviewable.length : 0}%`}></span></div>
      </div>
      <button class="btn ghost" onclick={() => stopReview()}><Square size={13} fill="currentColor" /> {t("review.stop")}</button>
    {/if}
  </header>

  {#if review.error}
    <div class="error" title={review.error}><CircleAlert size={16} /> {refusalText(review.error_code ?? "", {}, review.error)}</div>
  {/if}

  {#if review.overview}
    <section class="overview">
      <h2>{t("review.overview")}</h2>
      <div class="markdown">{@html renderMarkdown(review.overview)}</div>
    </section>
  {/if}

  {#each review.files as file (file.path)}
    <section class="file" class:muted={!!file.skipped}>
      <div class="file-head">
        <span class="path">{file.path}</span>
        <span class="counts"><span class="add">+{file.additions}</span> <span class="del">−{file.deletions}</span></span>
        <span class="state">
          {#if file.state === "reviewing"}<LoaderCircle class="spin" size={14} />{/if}
          {#if file.state !== "done"}{fileState(file)}{:else if !file.findings.length}<Check size={14} /> {t("review.file.clean")}{:else}{file.findings.length} {t("review.findings")}{/if}
        </span>
      </div>

      {#if file.summary}<p class="summary">{file.summary}</p>{/if}
      {#if file.error}<div class="error" title={file.error}><CircleAlert size={15} /> {refusalText(file.error_code ?? "", {}, file.error)}</div>{/if}

      {#each file.findings as finding (finding.id)}
        <div class="finding sev-{finding.severity}">
          <div class="finding-head">
            <span class="badge">{tx(`review.sev.${finding.severity}`)}</span>
            <strong>{@html renderMarkdown(text(finding, "title")).replace(/^<p>|<\/p>\s*$/g, "")}</strong>
            <span class="where">
              {#if finding.line}{t("review.line")} {finding.line}{/if}
              {#if finding.source !== "model"} · {t("review.tool")}: {finding.source}{/if}
            </span>
          </div>
          {#if text(finding, "text")}
            <div class="markdown explanation">{@html renderMarkdown(text(finding, "text"))}</div>
          {/if}

          {#if finding.change}
            <div class="fix"><DiffBlock diff={finding.change.diff} maxHeight={240} /></div>
            <div class="fix-actions">
              {#if finding.change.status === "pending"}
                <button class="btn ghost small" disabled={busy === finding.id} onclick={() => act(finding.id, () => decideFix(finding.id, false))}>
                  <X size={14} /> {t("tool.reject")}
                </button>
                <button class="btn primary small" disabled={busy === finding.id} onclick={() => act(finding.id, () => decideFix(finding.id, true))}>
                  <Check size={14} /> {t("tool.approve")}
                </button>
              {:else if finding.change.status === "applied"}
                <span class="label ok"><Check size={14} /> {t("tool.applied")}</span>
                <button class="btn ghost small" disabled={busy === finding.id} onclick={() => act(finding.id, () => undoFix(finding.id))}>
                  <Undo2 size={14} /> {t("tool.undo")}
                </button>
              {:else}
                <span class="label">{finding.change.status === "undone" ? t("tool.undone") : t("tool.rejected")}</span>
              {/if}
            </div>
          {:else if finding.old_code.trim()}
            <div class="suggested">
              <span>{t("review.fix")}</span>
              <DiffBlock
                diff={[...finding.old_code.split("\n").map((l) => `-${l}`), ...finding.new_code.split("\n").map((l) => `+${l}`)].join("\n")}
                maxHeight={180}
              />
              <button class="btn ghost small" disabled={busy === finding.id} onclick={() => act(finding.id, () => proposeFix(finding.id))}>
                <WandSparkles size={14} /> {t("review.fix.apply")}
              </button>
            </div>
          {/if}
        </div>
      {/each}

      {#if file.patch}
        <button class="toggle" onclick={() => (openDiffs[file.path] = !openDiffs[file.path])}>
          <span class="chevron" class:open={openDiffs[file.path]}><ChevronRight size={14} /></span>
          {t("review.file.diff")}
        </button>
        {#if openDiffs[file.path]}<DiffBlock diff={file.patch} maxHeight={480} />{/if}
      {/if}
    </section>
  {/each}
</div>

<style>
  .page {
    max-width: 860px;
    margin: 0 auto;
    padding: 26px 28px 40px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }

  header {
    display: flex;
    align-items: center;
    gap: 18px;
    padding-bottom: 16px;
    border-bottom: 1px solid var(--rule);
  }

  header > div:first-child {
    flex: 1;
    min-width: 0;
  }

  h1 {
    margin: 0;
    font-size: 17px;
    font-weight: 500;
    color: var(--bright);
    overflow: hidden;
    text-overflow: ellipsis;
  }

  header p {
    margin: 4px 0 0;
    color: var(--dim);
    font-size: 12px;
  }

  .progress {
    display: grid;
    gap: 6px;
    font-size: 11.5px;
    color: var(--dim);
    min-width: 180px;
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

  section {
    border: 1px solid var(--rule);
    background: var(--panel);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .overview {
    padding: 14px 16px;
    border-top: 1px solid var(--acid);
  }

  h2 {
    margin: 0 0 10px;
    font-size: 10.5px;
    font-weight: 400;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .file.muted {
    opacity: 0.55;
  }

  .file-head {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--rule);
  }

  .path {
    flex: 1;
    min-width: 0;
    color: var(--bright);
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .counts {
    font-size: 11.5px;
  }

  .add {
    color: var(--acid-text);
  }

  .del {
    color: var(--red);
  }

  .state {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11.5px;
    color: var(--dim);
  }

  .summary {
    margin: 0;
    padding: 10px 14px;
    font-family: var(--font);
    color: var(--text);
  }

  .finding {
    margin: 0 14px 12px;
    padding: 4px 0 4px 14px;
    border-left: 1px solid var(--faint);
  }

  .sev-bug,
  .sev-security {
    border-left-color: var(--red);
  }

  .sev-performance {
    border-left-color: var(--amber);
  }

  .sev-suggestion {
    border-left-color: var(--acid);
  }

  .finding-head {
    display: flex;
    align-items: baseline;
    gap: 10px;
    flex-wrap: wrap;
  }

  .finding-head strong {
    font-family: var(--font);
    font-weight: 500;
    color: var(--bright);
  }

  .badge {
    font-size: 10px;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--dim);
  }

  .sev-bug .badge,
  .sev-security .badge {
    color: var(--red);
  }

  .sev-performance .badge {
    color: var(--amber);
  }

  .where {
    font-size: 11.5px;
    color: var(--faint);
  }

  .explanation {
    margin-top: 6px;
    font-size: 13.5px;
    color: var(--dim);
  }

  .suggested {
    display: grid;
    gap: 8px;
    margin-top: 10px;
    justify-items: start;
  }

  .suggested > span {
    font-size: 10.5px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .suggested :global(pre),
  .fix :global(pre) {
    width: 100%;
  }

  .fix {
    margin-top: 10px;
  }

  .fix-actions {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: 10px;
    margin-top: 8px;
  }

  .label {
    margin-right: auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--faint);
  }

  .label.ok {
    color: var(--acid-text);
  }

  .toggle {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding: 8px 14px;
    font-size: 11.5px;
    color: var(--dim);
    border-top: 1px solid var(--rule);
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .toggle:hover {
    background: var(--hover);
    color: var(--bright);
  }

  .chevron {
    display: inline-flex;
    transition: transform var(--t) var(--ease);
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 0 14px 10px;
    padding: 2px 0 2px 12px;
    border-left: 1px solid var(--red);
    color: var(--red);
    font-size: 12.5px;
  }
</style>
