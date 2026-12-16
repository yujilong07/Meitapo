<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import CircleDot from "@lucide/svelte/icons/circle-dot";
  import CircleCheck from "@lucide/svelte/icons/circle-check";
  import FileCode2 from "@lucide/svelte/icons/file-code-2";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import ShieldAlert from "@lucide/svelte/icons/shield-alert";
  import Square from "@lucide/svelte/icons/square";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import WandSparkles from "@lucide/svelte/icons/wand-sparkles";
  import X from "@lucide/svelte/icons/x";
  import { refusalText, t, tf, tn, tx } from "../lib/i18n";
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
              {#if file.state !== "done"}{fileState(file)}{:else if !file.findings.length}<Check size={13} /> {t("review.file.clean")}{:else}{tn("review.findings", severityCount(file))}{/if}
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
                <button class="btn ghost small" onclick={() => (app.overlay = { kind: "issue", review: review.id, finding: finding.id })}>
                  <CircleDot size={14} /> {t("review.issue")}
                </button>
                <button class="btn ghost small" onclick={() => (app.overlay = { kind: "issue", review: review.id, finding: finding.id, target: "jira" })}>
                  <CircleDot size={14} /> {t("review.jira")}
                </button>
              </div>
              {#if text(finding, "text")}
                <div class="markdown explanation">{@html renderMarkdown(text(finding, "text"))}</div>
              {/if}

              {#if finding.change}
                <div class="fix"><DiffBlock diff={finding.change.diff} path={file.path} maxHeight={240} /></div>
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
                    path={file.path}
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
            {#if openDiffs[file.path]}<div class="diff" id={fileId(file.path) + "-diff"}><DiffBlock diff={file.patch} path={file.path} maxHeight={560} focusLine={focusLines[file.path] ?? null} /></div>{/if}
          {/if}
        </section>
      {/each}
    </main>
  </div>
</div>

<style>
  /* the review in the look of the window: rounded cards on the page, soft tags, no bars */
  .page { max-width: 1240px; margin: 0 auto; padding: 24px 28px 44px; display: flex; flex-direction: column; gap: 14px; }
  .hero, .stat, .overview, .file-index, .file-card {
    border-radius: var(--r-l); border: 1px solid var(--separator); background: var(--card); box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
  }
  .hero { position: relative; display: flex; align-items: center; justify-content: space-between; gap: 20px; overflow: hidden; padding: 18px 20px; }
  .hero-main { min-width: 0; display: flex; align-items: center; gap: 14px; }
  .hero-icon { flex: none; display: grid; place-items: center; width: 42px; height: 42px; border-radius: 12px; color: var(--accent); background: var(--accent-soft); }
  .hero-icon.ok { color: var(--green); background: var(--green-soft); }
  .hero-copy { min-width: 0; }
  .eyebrow { color: var(--secondary); font-size: 12px; }
  .eyebrow span { padding: 0 4px; color: var(--tertiary); }
  h1 { margin: 3px 0 0; color: var(--label); font-size: 18px; font-weight: 700; letter-spacing: -0.02em; overflow-wrap: anywhere; }
  .hero-copy p { margin: 4px 0 0; color: var(--secondary); font-size: 12.5px; }
  .hero-action { flex: none; }
  .progress { position: absolute; inset: auto 0 0; height: 3px; background: var(--fill); }
  .progress span { display: block; height: 100%; background: var(--accent); transition: width var(--t-slow) var(--ease); }
  .stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
  .stat { min-width: 0; display: flex; flex-direction: column; gap: 4px; padding: 12px 14px; }
  .stat > span { color: var(--secondary); font-size: 12px; }
  .stat strong { color: var(--label); font-size: 20px; font-weight: 700; letter-spacing: -0.02em; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .stat small { color: var(--tertiary); font-size: 12px; font-weight: 500; }
  .stat.alert strong { color: var(--red); }
  .stat strong i { font-size: 15px; font-style: normal; }
  .add { color: var(--green); }
  .del { color: var(--red); }
  .overview { padding: 14px 16px; }
  .section-title { margin-bottom: 6px; }
  .overview .eyebrow { font-weight: 600; }
  .markdown { line-height: 1.55; }
  .markdown :global(p:first-child) { margin-top: 0; }
  .markdown :global(p:last-child) { margin-bottom: 0; }
  .filters { display: flex; align-items: center; gap: 12px; }
  .filter-label { flex: none; color: var(--secondary); font-size: 12px; }
  .filter-list { display: flex; flex-wrap: wrap; gap: 6px; }
  .filter { display: inline-flex; align-items: center; gap: 7px; height: 28px; padding: 0 12px; border-radius: 14px; background: var(--fill); color: var(--secondary); font-size: 12px; font-weight: 500; transition: background-color var(--t-fast), color var(--t-fast); }
  .filter:hover { background: var(--fill-2); color: var(--label); }
  .filter.on { background: var(--accent); color: var(--on-accent); }
  .filter span { min-width: 18px; padding: 0 5px; border-radius: 9px; background: var(--fill); text-align: center; font-size: 11px; font-variant-numeric: tabular-nums; }
  .filter.on span { background: color-mix(in srgb, var(--on-accent) 22%, transparent); color: var(--on-accent); }
  .review-layout { display: grid; grid-template-columns: 220px minmax(0, 1fr); align-items: start; gap: 14px; }
  .file-index { position: sticky; top: 10px; min-width: 0; max-height: min(68vh, 700px); overflow: auto; }
  .index-title { position: sticky; top: 0; z-index: 1; display: flex; align-items: center; gap: 8px; padding: 11px 12px 8px; background: var(--card); color: var(--secondary); font-size: 12px; font-weight: 600; }
  .index-title span { flex: 1; }
  .index-title small { color: var(--tertiary); font-weight: 500; }
  .file-index nav { padding: 0 6px 6px; }
  .file-link { width: 100%; min-width: 0; display: flex; align-items: center; gap: 7px; height: 30px; padding: 0 7px; border-radius: var(--r-s); color: var(--secondary); text-align: left; font-size: 12px; transition: background-color var(--t-fast), color var(--t-fast); }
  .file-link:hover, .file-link.active { background: var(--hover); color: var(--label); }
  .file-link.active { background: var(--selected); }
  .file-link.muted { opacity: .5; }
  .file-link-name { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-family: var(--mono); font-size: 11.5px; }
  .file-dot { flex: none; width: 15px; height: 15px; display: grid; place-items: center; color: var(--tertiary); }
  .file-dot.has-findings { color: var(--orange); }
  .file-dot.failed { color: var(--red); }
  .file-count { flex: none; min-width: 18px; padding: 0 5px; border-radius: 9px; background: var(--fill); color: var(--secondary); text-align: center; font-size: 11px; }
  .files { min-width: 0; display: flex; flex-direction: column; gap: 10px; }
  .file-card { min-width: 0; scroll-margin-top: 12px; overflow: hidden; animation: rise var(--t-slow) var(--ease) both; }
  .file-card.muted { opacity: .62; }
  .file-head { min-width: 0; display: flex; align-items: center; gap: 9px; padding: 11px 14px; border-bottom: 1px solid var(--separator); color: var(--tertiary); }
  .file-card.muted .file-head { border-bottom: 0; }
  .path { flex: 1; min-width: 0; color: var(--label); font: 600 12px var(--mono); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .counts { flex: none; display: flex; gap: 7px; font: 11.5px var(--mono); }
  .counts i { font-style: normal; }
  .state { flex: none; display: inline-flex; align-items: center; gap: 5px; color: var(--secondary); font-size: 12px; }
  .summary { margin: 0; padding: 11px 14px; border-bottom: 1px solid var(--separator); color: var(--label); font-size: 12.5px; line-height: 1.55; }
  .finding { margin: 0; padding: 12px 14px 14px; border-bottom: 1px solid var(--separator); scroll-margin-top: 18px; }
  .finding:last-of-type { border-bottom: 0; }
  .finding-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .finding-head strong { flex: 1; min-width: 150px; color: var(--label); font-size: 13px; font-weight: 600; }
  /* the severity as a soft tag in its colour */
  .badge { flex: none; display: inline-block; height: 20px; line-height: 20px; padding: 0 8px; border-radius: 10px; background: var(--fill); color: var(--secondary); font-size: 11px; font-weight: 600; }
  .sev-bug .badge, .sev-security .badge { background: var(--red-soft); color: var(--red); }
  .sev-performance .badge { background: var(--orange-soft); color: var(--orange); }
  .sev-style .badge { background: var(--purple-soft); color: var(--purple); }
  .sev-suggestion .badge { background: var(--accent-soft); color: var(--accent); }
  .badge::first-letter { text-transform: uppercase; }
  .line-link { display: inline-flex; align-items: center; gap: 2px; height: 22px; padding: 0 7px; border-radius: 11px; color: var(--tertiary); font: 11px var(--mono); transition: background-color var(--t-fast), color var(--t-fast); }
  .line-link:hover { background: var(--accent-soft); color: var(--accent); }
  .explanation { margin-top: 6px; color: var(--secondary); font-size: 12.5px; line-height: 1.6; }
  .suggested { display: grid; gap: 8px; margin-top: 10px; justify-items: start; }
  .suggested > span, .approval-hint { color: var(--tertiary); font-size: 12px; }
  .suggested :global(pre), .fix :global(pre) { width: 100%; }
  .fix { margin-top: 10px; }
  .fix-actions { display: flex; justify-content: flex-end; align-items: center; gap: 7px; margin-top: 8px; }
  .approval-hint { flex: 1; }
  .label { margin-right: auto; display: inline-flex; align-items: center; gap: 6px; color: var(--tertiary); font-size: 12px; }
  .label.ok { color: var(--green); }
  .toggle { display: flex; align-items: center; gap: 6px; width: 100%; padding: 9px 14px; border-top: 1px solid var(--separator); color: var(--secondary); font-size: 12px; text-align: left; transition: background-color var(--t-fast), color var(--t-fast); }
  .toggle:hover { background: var(--hover); color: var(--label); }
  .chevron { display: inline-flex; transition: transform var(--t) var(--ease); }
  .chevron.open { transform: rotate(90deg); }
  .diff { padding: 0 10px 10px; }
  .error { display: flex; align-items: flex-start; gap: 8px; padding: 10px 13px; border-radius: var(--r-m); background: var(--red-soft); color: var(--red); font-size: 12.5px; line-height: 1.45; }
  .file-error { margin: 10px 14px; }
  .empty { display: flex; justify-content: center; align-items: center; gap: 8px; min-height: 120px; padding: 24px; border-radius: var(--r-l); border: 1px dashed var(--separator-2); color: var(--secondary); text-align: center; font-size: 13px; }
  .page :global(.spin) { animation: spin 1.2s linear infinite; }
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
