<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Square from "@lucide/svelte/icons/square";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import WandSparkles from "@lucide/svelte/icons/wand-sparkles";
  import X from "@lucide/svelte/icons/x";
  import { t, tx } from "../lib/i18n";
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
      notify((error as Error).message ?? String(error));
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
    <div class="error"><CircleAlert size={16} /> {review.error}</div>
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
      {#if file.error}<div class="error"><CircleAlert size={15} /> {file.error}</div>{/if}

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
    gap: 14px;
  }

  header {
    display: flex;
    align-items: center;
    gap: 16px;
  }

  header > div:first-child {
    flex: 1;
    min-width: 0;
  }

  h1 {
    margin: 0;
    font-size: 20px;
    font-family: var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
  }

  header p {
    margin: 2px 0 0;
    color: var(--muted);
    font-size: 13px;
  }

  .progress {
    display: grid;
    gap: 6px;
    font-size: 12px;
    color: var(--muted);
    min-width: 180px;
  }

  .bar {
    height: 6px;
    border-radius: 3px;
    background: var(--border);
    overflow: hidden;
  }

  .bar span {
    display: block;
    height: 100%;
    background: var(--gradient);
    transition: width 0.3s;
  }

  section {
    border: 1px solid var(--border-soft);
    border-radius: var(--radius);
    background: var(--surface);
    overflow: hidden;
  }

  .overview {
    padding: 14px 16px;
    border-color: color-mix(in srgb, var(--accent) 35%, var(--border));
  }

  h2 {
    margin: 0 0 8px;
    font-size: 14px;
  }

  .file.muted {
    opacity: 0.6;
  }

  .file-head {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border-soft);
  }

  .path {
    flex: 1;
    min-width: 0;
    font-family: var(--mono);
    font-size: 13px;
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .counts {
    font-family: var(--mono);
    font-size: 12px;
  }

  .add {
    color: var(--ok);
  }

  .del {
    color: var(--err);
  }

  .state {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--muted);
  }

  .summary {
    margin: 0;
    padding: 10px 14px;
    color: var(--text);
  }

  .finding {
    margin: 0 14px 10px;
    padding: 10px 12px;
    border-radius: var(--radius-sm);
    background: var(--bg);
    border-left: 3px solid var(--faint);
  }

  .sev-bug,
  .sev-security {
    border-left-color: var(--err);
  }

  .sev-performance {
    border-left-color: var(--warn);
  }

  .sev-suggestion {
    border-left-color: var(--accent);
  }

  .finding-head {
    display: flex;
    align-items: baseline;
    gap: 8px;
    flex-wrap: wrap;
  }

  .badge {
    padding: 0 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: var(--surface-2);
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.3px;
  }

  .sev-bug .badge,
  .sev-security .badge {
    background: var(--err-soft);
    color: var(--err);
  }

  .where {
    font-size: 12px;
    color: var(--faint);
    font-family: var(--mono);
  }

  .explanation {
    margin-top: 6px;
    font-size: 13.5px;
    color: var(--muted);
  }

  .suggested {
    display: grid;
    gap: 8px;
    margin-top: 10px;
    justify-items: start;
  }

  .suggested > span {
    font-size: 12px;
    font-weight: 600;
    color: var(--muted);
  }

  .suggested :global(pre),
  .fix :global(pre) {
    width: 100%;
    border-radius: var(--radius-sm);
  }

  .fix {
    margin-top: 10px;
  }

  .fix-actions {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: 8px;
    margin-top: 8px;
  }

  .label {
    margin-right: auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: var(--faint);
  }

  .label.ok {
    color: var(--ok);
  }

  .toggle {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding: 8px 14px;
    font-size: 12.5px;
    color: var(--muted);
    border-top: 1px solid var(--border-soft);
  }

  .chevron {
    display: inline-flex;
    transition: transform 0.15s;
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .error {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    margin: 0 14px 10px;
    padding: 9px 12px;
    border-radius: var(--radius-sm);
    background: var(--err-soft);
    color: var(--err);
    font-size: 13px;
  }
</style>
