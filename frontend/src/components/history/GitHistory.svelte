<!-- A project's git history over the whole window: the graph of commits on the left, the one chosen on the
     right. Branch, message and file filters; arrows move through the commits, Escape goes back. -->
<script lang="ts">
  import { untrack } from "svelte";
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import FileSearch from "@lucide/svelte/icons/file-search";
  import GitBranch from "@lucide/svelte/icons/git-branch";
  import GitPullRequest from "@lucide/svelte/icons/git-pull-request";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import Search from "@lucide/svelte/icons/search";
  import { ApiError } from "../../lib/api";
  import { ROW, graphWidth, laneColor, lines, x, y } from "../../lib/graph";
  import { lang, refusalText, t, tn } from "../../lib/i18n";
  import { gitDetail, gitHistory, gitPulls } from "../../lib/store.svelte";
  import type { GitDetail, GitHistory, GitPull, GitPulls, Project } from "../../lib/types";
  import CommitView from "./CommitView.svelte";
  import DiffReader from "./DiffReader.svelte";
  import PullChip from "./PullChip.svelte";
  import PullList from "./PullList.svelte";
  import Refs from "./Refs.svelte";

  const PAGE = 300;
  let { project, onclose }: { project: Project; onclose: () => void } = $props();

  let branch = $state("");
  let search = $state("");
  let path = $state("");
  let limit = $state(PAGE);
  let log = $state.raw<GitHistory | null>(null);
  let failed = $state<string | null>(null);
  let loading = $state(true);
  let chosen = $state<string | null>(null); // a commit's hash; "": what is not committed
  let detail = $state.raw<GitDetail | null>(null);
  let unread = $state<string | null>(null); // why the chosen one cannot be read; the list stays
  let reading = $state<string | null>(null); // the file the chosen one's changes are read from, over the window
  let list: HTMLElement | undefined = $state();
  let pulls = $state.raw<GitPulls | null>(null);
  let pullsNote = $state<string | null>(null); // why there is no list of them
  let listed = $state(false); // the list of pull requests is open
  let pullsButton: HTMLElement | undefined = $state();
  const id = $derived(project.id); // the project object is new each time the projects are told
  // the reader is over the window only while there is something to read; then the keys are its own
  const reader = $derived(reading !== null && !!detail?.files.length);

  const filtered = $derived(!!(branch || search.trim() || path.trim()));
  const top = $derived(log && log.uncommitted && !filtered ? 1 : 0); // the uncommitted changes' row
  const rows = $derived(log ? [...(top ? [""] : []), ...log.commits.map((c) => c.hash)] : []);
  const width = $derived(log ? graphWidth(log.lanes) : 0);
  const paths = $derived(log?.lanes ? lines(log, top) : []);
  const head = $derived(log?.commits.findIndex((c) => c.refs.some((r) => r.current)) ?? -1);

  const short = new Intl.DateTimeFormat(lang, { day: "numeric", month: "short" });
  const long = new Intl.DateTimeFormat(lang, { day: "2-digit", month: "2-digit", year: "numeric" });
  const clock = new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit" });
  function stamp(seconds: number): string {
    const at = new Date(seconds * 1000);
    const now = new Date();
    if (at.toDateString() === now.toDateString()) return clock.format(at);
    return at.getFullYear() === now.getFullYear() ? short.format(at) : long.format(at);
  }

  const said = (error: unknown) =>
    error instanceof ApiError ? refusalText(error.code, error.params, error.message) : String(error);

  let asked = 0; // the newest request: an older answer that comes late is dropped
  let filters = ""; // of the last answer
  let linked: string | null = null; // a commit opened by a parent's link, which may not be listed
  async function load() {
    const mine = ++asked;
    const filter = JSON.stringify([project.id, branch, search.trim(), path.trim()]);
    loading = true;
    try {
      const found = await gitHistory(project.id, { branch, search: search.trim(), path: path.trim(), limit });
      if (mine !== asked) return;
      log = found;
      failed = null;
      if (filter !== filters) linked = null;
      filters = filter;
      const changes = found.uncommitted > 0 && !filtered; // their row is in the list
      const kept = chosen === "" ? changes : chosen !== null && (chosen === linked || found.commits.some((c) => c.hash === chosen));
      // the commit shown stays; what is not committed is read again, as it changes under the window
      if (!kept) await show(changes ? "" : (found.commits[0]?.hash ?? null));
      else if (chosen === "" || unread) await show(chosen);
    } catch (error) {
      if (mine !== asked) return;
      log = null;
      detail = reading = null;
      failed = said(error);
    } finally {
      if (mine === asked) loading = false;
    }
  }

  let shown = 0;
  async function show(hash: string | null) {
    const mine = ++shown;
    if (hash !== chosen) detail = reading = null;
    chosen = hash;
    unread = null;
    if (hash === null) return;
    try {
      const found = await gitDetail(project.id, hash);
      if (mine !== shown) return;
      detail = found;
      if (!found.files.length) reading = null; // committed since: nothing left to read
    } catch (error) {
      if (mine !== shown) return;
      detail = reading = null;
      unread = said(error);
    }
  }

  function follow(hash: string) {
    linked = hash;
    void show(hash);
  }

  // Asked of GitHub when the history opens and on "Read again", not each time the window is come back to.
  let askedPulls = 0;
  async function loadPulls() {
    const mine = ++askedPulls;
    try {
      const found = await gitPulls(project.id);
      if (mine !== askedPulls) return;
      pulls = found;
      pullsNote = null;
    } catch (error) {
      if (mine !== askedPulls) return;
      pulls = null;
      // not a repository on GitHub: there is nothing to show, and nothing to say
      const none = error instanceof ApiError && ["github.no_remote", "github.not_ready", "github.not_repo"].includes(error.code);
      pullsNote = none ? null : said(error);
    }
  }
  $effect(() => {
    void id;
    untrack(() => {
      pulls = pullsNote = null;
      listed = false;
      void loadPulls();
    });
  });

  // each commit's: those whose branch ends at it, and those it merged
  const marks = $derived.by(() => {
    const found = new Map<string, GitPull[]>();
    for (const pull of pulls?.pulls ?? [])
      for (const hash of new Set([pull.head, pull.merge])) if (hash) found.set(hash, [...(found.get(hash) ?? []), pull]);
    return found;
  });
  const open = $derived(pulls?.pulls.filter((pull) => pull.state === "open" || pull.state === "draft").length ?? 0);

  function pick(hash: string) {
    listed = false;
    // a filter may leave its row out, or show no commit at all: the choice is shown without it
    if (filtered && !rows.includes(hash)) {
      branch = search = path = "";
      filters = JSON.stringify([project.id, "", "", ""]); // so that the next read keeps the commit chosen here
    }
    follow(hash);
    list?.querySelector(`[data-row="${hash}"]`)?.scrollIntoView({ block: "nearest" });
  }

  // A filter is read a moment after the typing stops.
  $effect(() => {
    void [project.id, branch, search, path, limit];
    // not a dependency: each answer replaces the log, and would ask for the next one
    const later = setTimeout(load, untrack(() => log) ? 250 : 0);
    return () => clearTimeout(later);
  });

  function move(by: number) {
    const at = rows.indexOf(chosen ?? "\0");
    const next = rows[Math.max(0, Math.min(rows.length - 1, at + by))];
    if (next === undefined) return;
    void show(next);
    list?.querySelector(`[data-row="${next}"]`)?.scrollIntoView({ block: "nearest" });
  }

  function keydown(event: KeyboardEvent) {
    if (reader || event.defaultPrevented) return; // the reader takes the keys
    // in a field the arrows move the caret, in the commit's pane they scroll its diff
    const taken = !!(event.target as HTMLElement).closest("input, select, textarea, .side, .pulls");
    if (event.key === "Escape" && listed) listed = false;
    else if (event.key === "Escape") onclose();
    else if (!taken && event.key === "ArrowDown") move(1);
    else if (!taken && event.key === "ArrowUp") move(-1);
    else return;
    event.preventDefault();
  }
</script>

<svelte:window onkeydown={keydown} onfocus={load} />

<div class="history">
  <!-- stays as it is under the reader: its scroll and the files opened are there on the way back -->
  <div class="commits" inert={reader}>
  <header>
    <button class="btn ghost small" onclick={onclose}><ArrowLeft size={14} />{t("settings.back")}</button>
    <h2>{t("history.title")} <span class="faint">· {project.name}</span></h2>
    <span class="sp"></span>
    {#if pulls || pullsNote}
      <button class="btn ghost small prs" bind:this={pullsButton} aria-expanded={listed} onclick={() => (listed = !listed)}>
        <GitPullRequest size={13} />{t("history.pulls")}{#if open}<b>{open}</b>{/if}
      </button>
    {/if}
    <label class="field">
      <GitBranch size={13} />
      <select bind:value={branch} aria-label={t("history.branch")}>
        <option value="">{t("history.all_branches")}</option>
        {#each log?.branches ?? [] as b (b.name)}
          <option value={b.name}>{b.current ? `${b.name} ✓` : b.name}</option>
        {/each}
      </select>
      <ChevronDown size={13} />
    </label>
    <label class="field">
      <Search size={13} />
      <input bind:value={search} placeholder={t("history.search")} spellcheck="false" />
    </label>
    <label class="field">
      <FileSearch size={13} />
      <input bind:value={path} placeholder={t("history.path")} spellcheck="false" />
    </label>
    <button class="round" title={t("history.refresh")} aria-label={t("history.refresh")} onclick={() => (load(), loadPulls())}>
      <span class="spin" class:on={loading}><RefreshCw size={15} /></span>
    </button>
  </header>

  {#if failed}
    <p class="empty">{failed}</p>
  {:else if log && !rows.length}
    <p class="empty">{filtered ? t("history.nothing") : t("history.empty")}</p>
  {:else if log}
    <div class="panes">
      <div class="list" bind:this={list}>
        <div class="rows" style:--graph="{width}px">
          {#if width}
            <svg class="graph" width={width} height={rows.length * ROW} aria-hidden="true">
              {#if top && head === 0}
                <path d="M {x(log.commits[0].lane)} {y(0)} L {x(log.commits[0].lane)} {y(1)}" class="pending" />
              {/if}
              {#each paths as line, i (i)}<path d={line.d} style:stroke={line.color} />{/each}
              {#if top}<circle cx={x(head >= 0 ? log.commits[head].lane : 0)} cy={y(0)} r="4.5" class="pending" />{/if}
              {#each log.commits as commit, i (commit.hash)}
                <circle
                  cx={x(commit.lane)}
                  cy={y(i + top)}
                  r={commit.parents.length > 1 ? 4 : 5}
                  class:merge={commit.parents.length > 1}
                  class:head={i === head}
                  style:--lane={laneColor(commit.lane)}
                />
              {/each}
            </svg>
          {/if}
          {#if top}
            <button class="commit" data-row="" class:on={chosen === ""} style:height="{ROW}px" onclick={() => show("")}>
              <span class="subject pending">{t("history.uncommitted")}</span>
              <span class="author faint">{tn("history.files", log.uncommitted)}</span>
              <span class="when"></span>
            </button>
          {/if}
          {#each log.commits as commit (commit.hash)}
            <button class="commit" data-row={commit.hash} class:on={chosen === commit.hash} style:height="{ROW}px" onclick={() => show(commit.hash)}>
              <span class="subject">
                <Refs refs={commit.refs} />
                {#each marks.get(commit.hash) ?? [] as pull (pull.number)}<PullChip {pull} label="#{pull.number}" />{/each}
                <span class="text" class:merge={commit.parents.length > 1} title={commit.subject}>{commit.subject}</span>
              </span>
              <span class="author">{commit.author}</span>
              <span class="when">{stamp(commit.when)}</span>
            </button>
          {/each}
        </div>
        {#if log.more}
          <button class="btn link more" onclick={() => (limit += PAGE)}>{t("history.more")}</button>
        {/if}
      </div>
      <div class="side">
        {#if unread}
          <p class="empty">{unread}</p>
        {:else if detail}
          {#key detail.hash}<CommitView project={project.id} {detail} pulls={marks.get(detail.hash) ?? []} onopen={follow} onread={(file) => (reading = file)} />{/key}
        {/if}
      </div>
    </div>
  {/if}
  </div>
  {#if listed && pullsButton}
    <PullList anchor={pullsButton} found={pulls} note={pullsNote} onpick={pick} onclose={() => (listed = false)} />
  {/if}
  {#if reader && detail}
    <div class="over">
      <DiffReader {detail} start={reading ?? ""} onclose={() => (reading = null)} />
    </div>
  {/if}
</div>

<style>
  .history {
    position: relative;
    height: 100%;
    min-height: 0;
  }

  .commits {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  .over {
    position: absolute;
    inset: 0;
    z-index: 2;
    background: var(--window);
  }

  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--separator);
  }

  h2 {
    margin: 0 0 0 4px;
    font-size: 15px;
    font-weight: 650;
    white-space: nowrap;
  }

  .sp {
    flex: 1;
  }

  .prs b {
    min-width: 16px;
    padding: 0 4px;
    border-radius: 8px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 11px;
    line-height: 16px;
  }

  select {
    max-width: 170px;
    border: none;
    background: none;
    outline: none;
    appearance: none;
    -webkit-appearance: none;
    color: var(--label);
    font-size: 12.5px;
    text-overflow: ellipsis;
  }

  .field {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 8px;
    border-radius: var(--r-s);
    background: var(--fill);
    color: var(--tertiary);
  }

  .field input {
    width: 170px;
    border: none;
    background: none;
    outline: none;
    color: var(--label);
    font-size: 12.5px;
  }

  .field:focus-within {
    box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--accent) 60%, transparent);
  }

  .round {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    color: var(--secondary);
  }

  .round:hover {
    background: var(--hover);
    color: var(--label);
  }

  .spin {
    display: flex;
  }

  .spin.on {
    animation: spin 0.8s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .empty {
    margin: 60px auto;
    max-width: 420px;
    color: var(--secondary);
    text-align: center;
  }

  .panes {
    display: grid;
    flex: 1;
    grid-template-columns: minmax(380px, 1fr) minmax(340px, 45%);
    min-height: 0;
  }

  .list {
    min-width: 0;
    overflow: auto;
    padding: 6px 0 16px;
  }

  .rows {
    position: relative;
  }

  svg {
    position: absolute;
    top: 0;
    left: 0;
    pointer-events: none;
  }

  path {
    fill: none;
    stroke-width: 1.8;
  }

  circle {
    fill: var(--lane);
  }

  circle.merge {
    fill: var(--window);
    stroke: var(--lane);
    stroke-width: 2;
  }

  circle.head {
    stroke: var(--label);
    stroke-width: 2;
  }

  path.pending {
    stroke: var(--tertiary);
    stroke-dasharray: 3 3;
  }

  circle.pending {
    fill: var(--window);
    stroke: var(--tertiary);
    stroke-dasharray: 2.5 2;
    stroke-width: 1.5;
  }

  .commit {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    padding: 0 16px 0 calc(var(--graph) + 8px);
    text-align: left;
    font-size: 13px;
  }

  .commit:hover {
    background: var(--hover);
  }

  .commit.on {
    background: var(--accent-soft);
  }

  .subject {
    display: flex;
    flex: 1;
    align-items: center;
    gap: 6px;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
  }

  .subject.pending {
    color: var(--secondary);
    font-style: italic;
  }

  .text {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .text.merge {
    color: var(--secondary);
  }

  .author {
    flex: none;
    width: 110px;
    overflow: hidden;
    color: var(--secondary);
    font-size: 12px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .when {
    flex: none;
    width: 72px;
    color: var(--tertiary);
    font-size: 12px;
    text-align: right;
    white-space: nowrap;
  }

  .more {
    margin: 8px 16px;
  }

  .side {
    min-width: 0;
    overflow: auto;
    border-left: 1px solid var(--separator);
    background: var(--card);
  }
</style>
