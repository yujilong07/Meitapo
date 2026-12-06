<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import FileCode2 from "@lucide/svelte/icons/file-code-2";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import ShieldAlert from "@lucide/svelte/icons/shield-alert";
  import Square from "@lucide/svelte/icons/square";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import WandSparkles from "@lucide/svelte/icons/wand-sparkles";
  import X from "@lucide/svelte/icons/x";
  import { refusalText, t, tf, tx } from "../lib/i18n";
  import { renderMarkdown } from "../lib/markdown";
  import { app, decideFix, notify, proposeFix, stopReview, undoFix } from "../lib/store.svelte";
  import type { FileReview, Finding, Review } from "../lib/types";
  import DiffBlock from "./DiffBlock.svelte";

  type Filter = "all" | "bug" | "performance" | "style" | "suggestion";
  const filters: Filter[] = ["all", "bug", "performance", "style", "suggestion"];
  const review = $derived(app.review!);
  const reviewable = $derived(review.files.filter((file) => !file.skipped));
  const finished = $derived(reviewable.filter((file) => file.state === "done" || file.state === "error").length);
  const reviewed = $derived(reviewable.filter((file) => file.state === "done").length);
  const failedFiles = $derived(reviewable.filter((file) => file.state === "error").length);
  const findings = $derived(review.files.flatMap((file) => file.findings.map((finding) => ({ file, finding }))));
  const issues = $derived(findings.filter(({ finding }) => finding.severity === "bug" || finding.severity === "security"));
  const visibleFiles = $derived(review.files.filter((file) => filter === "all" || file.findings.some((finding) => matches(finding, filter))));
  const mode = $derived(
    review.target.mode === "working"
      ? t("review.mode.working")
      : (tx("review.mode." + review.target.mode) + " " + (review.target.base ?? "")).trim(),
  );

  let filter = $state<Filter>("all");
  let openDiffs = $state<Record<string, boolean>>({});
  let focusLines = $state<Record<string, number>>({});
  let busy = $state<string | null>(null);

  function matches(finding: Finding, selected: Filter): boolean {
    if (selected === "all") return true;
    if (selected === "bug") return finding.severity === "bug" || finding.severity === "security";
    return finding.severity === selected;
  }

  function count(selected: Filter): number {
    return findings.filter(({ finding }) => matches(finding, selected)).length;
  }

  function fileId(path: string): string {
    return "review-file-" + encodeURIComponent(path);
  }

  function goToFile(path: string) {
    filter = "all";
    requestAnimationFrame(() => {
      document.getElementById(fileId(path))?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  function goToFinding(file: FileReview, finding: Finding) {
    filter = "all";
    if (file.patch) {
      openDiffs[file.path] = true;
      if (finding.line) focusLines[file.path] = finding.line;
    }
    requestAnimationFrame(() => {
      const target = file.patch
        ? document.getElementById(fileId(file.path) + "-diff")
        : document.getElementById("review-finding-" + finding.id);
      target?.scrollIntoView({ behavior: "smooth", block: "center" });
    });
  }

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

  /** Tool findings with a code are worded by the UI; model findings are shown as written. */
  function text(finding: Finding, part: "title" | "text"): string {
    const key = "check." + finding.code + "." + part;
    const own = finding.code ? tx(key) : key;
    if (own !== key) return own;
    return part === "title" ? finding.title : finding.explanation;
  }

  const fileState = (file: FileReview) =>
    file.skipped ? t("review.file.skipped") + ": " + tx("review.skip." + file.skipped) : tx("review.file." + file.state);

  function severityCount(file: FileReview): number {
    return filter === "all" ? file.findings.length : file.findings.filter((finding) => matches(finding, filter)).length;
  }

  function isClean(value: Review): boolean {
    return value.status === "done" && reviewable.length > 0 && reviewed === reviewable.length && findings.length === 0 && !value.error;
  }
</script>

<div class="page">
  <section class="hero" class:clean={isClean(review)}>
    <div class="hero-main">
      <span class="hero-icon" class:ok={isClean(review)}>
        {#if review.status === "running"}<LoaderCircle class="spin" size={19} />
        {:else if isClean(review)}<CircleCheck size={19} />
        {:else}<ShieldAlert size={19} />{/if}
      </span>
      <div class="hero-copy">
        <div class="eyebrow">{mode} <span>·</span> {tx("review.status." + review.status)}</div>
        <h1>{review.repo}</h1>
        {#if review.status === "running"}
          <p>{t("review.progress")}: {finished} / {reviewable.length}</p>
        {:else if isClean(review)}
          <p>{t("review.clean.message")}</p>
        {:else if review.status === "done" && failedFiles}
          <p>{tf("review.partial.message", { n: String(failedFiles) })}</p>
        {:else if review.status === "done"}
          <p>{tf("review.result.message", { n: String(findings.length) })}</p>
        {:else if review.status === "stopped"}
          <p>{t("review.stopped.message")}</p>
        {/if}
      </div>
    </div>
    {#if review.status === "running"}
      <div class="hero-action">
        <button class="btn ghost" onclick={() => stopReview()}><Square size={13} fill="currentColor" /> {t("review.stop")}</button>
      </div>
      <div class="progress"><span style:width={reviewable.length ? (100 * finished) / reviewable.length + "%" : "0%"}></span></div>
    {/if}
  </section>

  {#if review.error}
    <div class="error" role="alert" title={review.error}><CircleAlert size={16} /> {refusalText(review.error_code ?? "", {}, review.error)}</div>
  {/if}

  <div class="stats" aria-label={t("review.summary.heading")}>
    <div class="stat"><span>{t("review.summary.files")}</span><strong>{reviewed}<small> / {reviewable.length}</small></strong></div>
    <div class="stat"><span>{t("review.summary.findings")}</span><strong>{findings.length}</strong></div>
    <div class="stat emphasis" class:alert={issues.length > 0}><span>{t("review.summary.issues")}</span><strong>{issues.length}</strong></div>
    <div class="stat"><span>{t("review.summary.changes")}</span><strong><i class="add">+{review.files.reduce((sum, file) => sum + file.additions, 0)}</i><small> / </small><i class="del">−{review.files.reduce((sum, file) => sum + file.deletions, 0)}</i></strong></div>
  </div>

  {#if review.overview}
    <section class="overview">
      <div class="section-title"><span class="eyebrow">{t("review.overview")}</span></div>
      <div class="markdown">{@html renderMarkdown(review.overview)}</div>
    </section>
  {/if}

  <div class="filters" aria-label={t("review.filter.heading")}>
    <span class="filter-label">{t("review.filter.heading")}</span>
    <div class="filter-list" role="group" aria-label={t("review.filter.heading")}>
      {#each filters as option (option)}
        <button class="filter" class:on={filter === option} onclick={() => (filter = option)} aria-pressed={filter === option}>
          {tx("review.filter." + option)} <span>{count(option)}</span>
        </button>
      {/each}
    </div>
  </div>

  <div class="review-layout">
    <aside class="file-index">
      <div class="index-title"><FileCode2 size={15} /> <span>{t("review.files.heading")}</span><small>{review.files.length}</small></div>
      <nav aria-label={t("review.files.heading")}>
        {#each review.files as file (file.path)}
          <button class="file-link" class:active={filter !== "all" && file.findings.some((finding) => matches(finding, filter))} class:muted={!!file.skipped} onclick={() => goToFile(file.path)}>
            <span class="file-dot" class:has-findings={file.findings.length > 0} class:failed={file.state === "error"}>
              {#if file.state === "reviewing"}<LoaderCircle class="spin" size={12} />
              {:else if file.state === "done" && !file.findings.length}<Check size={11} />
              {:else if file.state === "error"}<CircleAlert size={11} />{/if}
            </span>
            <span class="file-link-name" title={file.path}>{file.path}</span>
            {#if file.findings.length}<span class="file-count">{file.findings.length}</span>{/if}
          </button>
        {/each}
      </nav>
    </aside>

    <main class="files">
      {#if !review.files.length}
        <section class="empty">{t("review.empty.files")}</section>
      {:else if !visibleFiles.length}
        <section class="empty"><Check size={17} /> {t("review.empty.filter")}</section>
      {/if}

      {#each visibleFiles as file (file.path)}
        {@const shownFindings = file.findings.filter((finding) => matches(finding, filter))}
        <section class="file-card" id={fileId(file.path)} class:muted={!!file.skipped}>
          <div class="file-head">
            <FileCode2 size={15} />
            <span class="path" title={file.path}>{file.path}</span>
            <span class="counts"><i class="add">+{file.additions}</i> <i class="del">−{file.deletions}</i></span>
            <span class="state">
              {#if file.state === "reviewing"}<LoaderCircle class="spin" size={13} />{/if}
              {#if file.state !== "done"}{fileState(file)}{:else if !file.findings.length}<Check size={13} /> {t("review.file.clean")}{:else}{severityCount(file)} {t("review.findings")}{/if}
            </span>
          </div>

          {#if file.summary}<p class="summary">{file.summary}</p>{/if}
          {#if file.error}<div class="error file-error" role="alert" title={file.error}><CircleAlert size={15} /> {refusalText(file.error_code ?? "", {}, file.error)}</div>{/if}

          {#each shownFindings as finding (finding.id)}
            <article class={"finding sev-" + finding.severity} id={"review-finding-" + finding.id}>
              <div class="finding-head">
                <span class="badge">{tx("review.sev." + finding.severity)}</span>
                <strong>{@html renderMarkdown(text(finding, "title")).replace(/^<p>|<\/p>\s*$/g, "")}</strong>
                {#if finding.line}
                  <button class="line-link" onclick={() => goToFinding(file, finding)}>{t("review.line")} {finding.line} <ChevronRight size={12} /></button>
                {/if}
              </div>
              {#if text(finding, "text")}
                <div class="markdown explanation">{@html renderMarkdown(text(finding, "text"))}</div>
              {/if}

              {#if finding.change}
                <div class="fix"><DiffBlock diff={finding.change.diff} maxHeight={240} /></div>
                <div class="fix-actions">
                  {#if finding.change.status === "pending"}
                    <span class="approval-hint">{t("review.fix.approval")}</span>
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
                    diff={[...finding.old_code.split("\n").map((line) => "-" + line), ...finding.new_code.split("\n").map((line) => "+" + line)].join("\n")}
                    maxHeight={180}
                  />
                  <button class="btn ghost small" disabled={busy === finding.id} onclick={() => act(finding.id, () => proposeFix(finding.id))}>
                    <WandSparkles size={14} /> {t("review.fix.apply")}
                  </button>
                </div>
              {/if}
            </article>
          {/each}

          {#if file.patch}
            <button class="toggle" onclick={() => (openDiffs[file.path] = !openDiffs[file.path])} aria-expanded={!!openDiffs[file.path]}>
              <span class="chevron" class:open={openDiffs[file.path]}><ChevronRight size={14} /></span>
              {t(openDiffs[file.path] ? "review.file.hideDiff" : "review.file.diff")}
            </button>
            {#if openDiffs[file.path]}<div class="diff" id={fileId(file.path) + "-diff"}><DiffBlock diff={file.patch} maxHeight={560} focusLine={focusLines[file.path] ?? null} /></div>{/if}
          {/if}
        </section>
      {/each}
    </main>
  </div>
</div>

<style>
  .page { max-width: 1240px; margin: 0 auto; padding: 24px 28px 44px; display: flex; flex-direction: column; gap: 14px; }
  .hero { position: relative; display: flex; align-items: center; justify-content: space-between; gap: 20px; overflow: hidden; padding: 18px 20px 21px; border: 1px solid var(--rule); background: var(--panel); }
  .hero::before { content: ""; position: absolute; inset: 0 auto 0 0; width: 3px; background: var(--accent); }
  .hero.clean::before { background: var(--green); }
  .hero-main { min-width: 0; display: flex; align-items: center; gap: 14px; }
  .hero-icon { flex: none; display: grid; place-items: center; width: 42px; height: 42px; border-radius: 12px; color: var(--accent); background: var(--accent-soft); }
  .hero-icon.ok { color: var(--green); background: var(--green-soft); }
  .hero-copy { min-width: 0; }
  .eyebrow { color: var(--secondary); font-size: 11.5px; }
  .eyebrow span { padding: 0 4px; color: var(--tertiary); }
  h1 { margin: 3px 0 0; color: var(--label); font-size: 18px; font-weight: 650; letter-spacing: -0.02em; overflow-wrap: anywhere; }
  .hero-copy p { margin: 5px 0 0; color: var(--secondary); font-size: 12.5px; }
  .hero-action { flex: none; }
  .progress { position: absolute; inset: auto 0 0; height: 2px; background: var(--fill); }
  .progress span { display: block; height: 100%; background: var(--accent); transition: width var(--t-slow) var(--ease); }
  .stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
  .stat { min-width: 0; display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 11px 13px; border: 1px solid var(--rule); background: var(--panel); }
  .stat > span { color: var(--secondary); font-size: 11.5px; }
  .stat strong { color: var(--label); font-size: 17px; font-weight: 650; white-space: nowrap; }
  .stat small { color: var(--tertiary); font-size: 11px; font-weight: 450; }
  .stat.alert strong { color: var(--red); }
  .stat strong i { font-size: 13px; font-style: normal; }
  .add { color: var(--green); }
  .del { color: var(--red); }
  .overview { padding: 14px 16px; border: 1px solid var(--rule); border-top: 2px solid var(--accent); background: var(--panel); }
  .section-title { margin-bottom: 7px; }
  .markdown :global(p:first-child) { margin-top: 0; }
  .markdown :global(p:last-child) { margin-bottom: 0; }
  .filters { display: flex; align-items: center; gap: 12px; }
  .filter-label { flex: none; color: var(--secondary); font-size: 11.5px; }
  .filter-list { display: flex; flex-wrap: wrap; gap: 5px; }
  .filter { display: inline-flex; align-items: center; gap: 7px; padding: 5px 9px; border: 1px solid transparent; border-radius: 7px; color: var(--secondary); font-size: 11.5px; transition: background var(--t-fast), color var(--t-fast), border-color var(--t-fast); }
  .filter:hover { background: var(--hover); color: var(--label); }
  .filter.on { border-color: var(--separator); background: var(--panel); color: var(--label); box-shadow: 0 1px 3px rgba(0, 0, 0, .06); }
  .filter span { min-width: 16px; padding: 1px 4px; border-radius: 5px; background: var(--fill); color: var(--tertiary); text-align: center; font-size: 10px; }
  .review-layout { display: grid; grid-template-columns: 220px minmax(0, 1fr); align-items: start; gap: 14px; }
  .file-index { position: sticky; top: 10px; min-width: 0; max-height: min(68vh, 700px); overflow: auto; border: 1px solid var(--rule); background: var(--panel); }
  .index-title { position: sticky; top: 0; z-index: 1; display: flex; align-items: center; gap: 8px; padding: 11px 12px; border-bottom: 1px solid var(--rule); background: var(--panel); color: var(--secondary); font-size: 11.5px; }
  .index-title span { flex: 1; }
  .index-title small { color: var(--tertiary); }
  .file-index nav { padding: 5px; }
  .file-link { width: 100%; min-width: 0; display: flex; align-items: center; gap: 7px; padding: 7px 6px; border-radius: 6px; color: var(--secondary); text-align: left; font-size: 11px; }
  .file-link:hover, .file-link.active { background: var(--hover); color: var(--label); }
  .file-link.muted { opacity: .48; }
  .file-link-name { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  .file-dot { flex: none; width: 15px; height: 15px; display: grid; place-items: center; color: var(--tertiary); }
  .file-dot.has-findings { color: var(--amber); }
  .file-dot.failed { color: var(--red); }
  .file-count { flex: none; min-width: 17px; padding: 1px 4px; border-radius: 5px; background: var(--fill); color: var(--secondary); text-align: center; font-size: 10px; }
  .files { min-width: 0; display: flex; flex-direction: column; gap: 9px; }
  .file-card { min-width: 0; scroll-margin-top: 12px; overflow: hidden; border: 1px solid var(--rule); background: var(--panel); animation: rise var(--t-slow) var(--ease) both; }
  .file-card.muted { opacity: .62; }
  .file-head { min-width: 0; display: flex; align-items: center; gap: 9px; padding: 10px 13px; border-bottom: 1px solid var(--rule); color: var(--tertiary); }
  .path { flex: 1; min-width: 0; color: var(--label); font: 11.5px var(--mono); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .counts { flex: none; display: flex; gap: 7px; font: 11px var(--mono); }
  .counts i { font-style: normal; }
  .state { flex: none; display: inline-flex; align-items: center; gap: 5px; color: var(--secondary); font-size: 11px; }
  .summary { margin: 0; padding: 11px 14px; border-bottom: 1px solid var(--rule); color: var(--text); font-size: 12.5px; line-height: 1.55; }
  .finding { margin: 0; padding: 12px 14px 13px 15px; border-bottom: 1px solid var(--rule); border-left: 2px solid var(--faint); scroll-margin-top: 18px; }
  .finding:last-of-type { border-bottom: 0; }
  .sev-bug, .sev-security { border-left-color: var(--red); }
  .sev-performance { border-left-color: var(--amber); }
  .sev-style { border-left-color: var(--purple); }
  .sev-suggestion { border-left-color: var(--accent); }
  .finding-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .finding-head strong { flex: 1; min-width: 150px; color: var(--label); font-size: 13px; font-weight: 620; }
  .badge { flex: none; padding: 3px 6px; border-radius: 5px; background: var(--fill); color: var(--secondary); font-size: 10px; font-weight: 650; text-transform: uppercase; letter-spacing: .035em; }
  .sev-bug .badge, .sev-security .badge { background: var(--red-soft); color: var(--red); }
  .sev-performance .badge { background: var(--orange-soft); color: var(--orange); }
  .line-link { display: inline-flex; align-items: center; gap: 2px; padding: 3px 5px; border-radius: 5px; color: var(--tertiary); font: 10.5px var(--mono); }
  .line-link:hover { background: var(--fill); color: var(--accent); }
  .explanation { margin-top: 7px; color: var(--secondary); font-size: 12.5px; line-height: 1.6; }
  .suggested { display: grid; gap: 8px; margin-top: 10px; justify-items: start; }
  .suggested > span, .approval-hint { color: var(--tertiary); font-size: 11px; }
  .suggested :global(pre), .fix :global(pre) { width: 100%; }
  .fix { margin-top: 10px; }
  .fix-actions { display: flex; justify-content: flex-end; align-items: center; gap: 7px; margin-top: 8px; }
  .approval-hint { flex: 1; }
  .label { margin-right: auto; display: inline-flex; align-items: center; gap: 6px; color: var(--tertiary); font-size: 11.5px; }
  .label.ok { color: var(--green); }
  .toggle { display: flex; align-items: center; gap: 6px; width: 100%; padding: 8px 13px; border-top: 1px solid var(--rule); color: var(--secondary); font-size: 11px; text-align: left; transition: background var(--t-fast), color var(--t-fast); }
  .toggle:hover { background: var(--hover); color: var(--label); }
  .chevron { display: inline-flex; transition: transform var(--t) var(--ease); }
  .chevron.open { transform: rotate(90deg); }
  .diff { padding: 8px; border-top: 1px solid var(--rule); }
  .error { display: flex; align-items: flex-start; gap: 8px; padding: 10px 13px; border: 1px solid var(--red-soft); background: color-mix(in srgb, var(--red-soft) 42%, var(--panel)); color: var(--red); font-size: 12px; }
  .file-error { margin: 10px 13px; }
  .empty { display: flex; justify-content: center; align-items: center; gap: 8px; min-height: 120px; padding: 24px; border: 1px dashed var(--separator); color: var(--secondary); text-align: center; font-size: 13px; }
  .spin { animation: spin 1.2s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @media (max-width: 820px) {
    .page { padding: 16px 14px 30px; }
    .review-layout { grid-template-columns: 1fr; }
    .file-index { position: static; max-height: 190px; }
    .file-index nav { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
  @media (max-width: 560px) {
    .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .hero { align-items: flex-start; padding: 14px 12px 17px; }
    .hero-icon { width: 36px; height: 36px; }
    .hero-action .btn { padding: 6px 8px; font-size: 11px; }
    .filters { align-items: flex-start; flex-direction: column; gap: 6px; }
    .file-index nav { grid-template-columns: 1fr; }
    .file-head { flex-wrap: wrap; gap: 6px 8px; }
    .path { flex-basis: calc(100% - 30px); }
    .counts { margin-left: 22px; }
    .state { margin-left: auto; }
    .finding-head strong { min-width: 0; }
  }
</style>
