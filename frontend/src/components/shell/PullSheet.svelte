<!-- A pull request drafted from a task or a feature, in a sheet. The model wrote the title and the description from
     the request and the diff; the user reads them, ticks the files, and presses create. That press is the approval
     for all of it: a branch made from where the user is, one commit of the ticked files, the push to the remote,
     and the pull request. The sheet says in one line what will happen, and afterwards shows the address.
     A tick under the files asks Meitapo to merge it once the checks pass (decision 99): off at first. -->
<script lang="ts">
  import { ApiError } from "../../lib/api";
  import { refusalText, t, tf } from "../../lib/i18n";
  import { createPull, draftFeaturePull, draftTaskPull, githubStatus, notify } from "../../lib/store.svelte";
  import type { GithubStatus, IssueMade, MergeMethod, PullDraft, PullMade } from "../../lib/types";
  import Segmented from "../ui/Segmented.svelte";
  import Sheet from "../ui/Sheet.svelte";

  const METHODS: readonly MergeMethod[] = ["squash", "merge", "rebase"];

  let { task, feature, onclose }: { task?: string; feature?: string; onclose: () => void } = $props();

  const source = $derived(task ? `task:${task}` : `feature:${feature ?? ""}`);

  let draft = $state<PullDraft | null>(null);
  let title = $state("");
  let body = $state("");
  let branch = $state("");
  let base = $state("");
  let ticked = $state<string[]>([]); // the files that go into the commit
  let github = $state<GithubStatus | null>(null);
  let loaded = $state(false);
  let busy = $state(false);
  let error = $state("");
  let made = $state<PullMade | null>(null);
  let autoMerge = $state(false); // Meitapo merges it when the checks pass: the user's tick, never on by itself
  let method = $state<MergeMethod>("squash");

  const resume = $derived(draft?.resume === true);
  const nothing = $derived(draft !== null && !resume && draft.files.length === 0);
  const canCreate = $derived(
    draft !== null &&
      !busy &&
      made === null &&
      title.trim() !== "" &&
      branch.trim() !== "" &&
      base.trim() !== "" &&
      (resume || ticked.length > 0) &&
      github !== null &&
      github.logged_in !== false &&
      draft.repo_code === "",
  );

  function failed(e: unknown) {
    if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
    else notify(e);
  }

  $effect(() => {
    const id = source;
    loaded = false;
    error = "";
    githubStatus()
      .then((found) => {
        if (id === source) github = found;
      })
      .catch(failed);
    (task ? draftTaskPull(task) : draftFeaturePull(feature ?? ""))
      .then((found) => {
        if (id !== source) return;
        draft = found;
        title = found.title;
        body = found.body;
        branch = found.branch;
        base = found.base;
        ticked = found.files.filter((f) => f.selected).map((f) => f.path);
        if (found.repo_code) error = refusalText(found.repo_code, {}, found.repo_code);
      })
      .catch(failed)
      .finally(() => {
        if (id === source) loaded = true;
      });
  });

  function ghLine(s: GithubStatus): string {
    if (!s.available) return tf("issue.gh.install", { version: s.pinned_version });
    if (s.logged_in === false) return t("issue.gh.logged_out");
    const line = tf("issue.gh.ready", {
      version: s.version || "—",
      where: t(s.source === "meitapo" ? "issue.gh.app" : "issue.gh.system"),
    });
    return s.logged_in === null ? `${line} ${t("issue.gh.unknown")}` : line;
  }

  function toggle(path: string) {
    ticked = ticked.includes(path) ? ticked.filter((p) => p !== path) : [...ticked, path];
  }

  async function create() {
    if (!canCreate || !draft) return;
    busy = true;
    error = "";
    try {
      made = await createPull(draft.scope, {
        title,
        body,
        branch: branch.trim(),
        base: base.trim(),
        files: resume ? [] : ticked,
        auto_merge: autoMerge,
        merge_method: method,
      });
    } catch (e) {
      failed(e);
    } finally {
      busy = false;
    }
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void create();
    }
  }

  type Installed = IssueMade["installed"];
  const installed = $derived<Installed>(made?.installed ?? null);
</script>

<Sheet title={t("pull.title")} text={t("pull.text")} wide {onclose}>
  {#if error}<div class="err" role="alert">{error}</div>{/if}
  {#if !loaded}<p class="hint">{t("issue.drafting")}</p>{/if}

  {#if made}
    <div class="made" role="status">
      <div>{t("pull.made")}</div>
      <code class="url">{made.url}</code>
      {#if made.watch}
        <p class="hint">{t("pull.watching")}</p>
      {:else if autoMerge}
        <p class="hint warn">{t("pull.watch_failed")}</p>
      {/if}
      <p class="hint">{tf("pull.on_branch", { branch: made.branch })}</p>
      {#if installed}
        <p class="hint">{tf("issue.installed", { version: installed.version, source: installed.source, path: installed.path })}</p>
      {/if}
    </div>
  {/if}

  {#if draft}
    <div class="where">{t("issue.repo")}: <span class="repo">{draft.repo}</span></div>
    <label class="lbl" for="pull-title">{t("issue.field.title")}</label>
    <input id="pull-title" class="inp" bind:value={title} disabled={made !== null} autocomplete="off" onkeydown={keydown} />
    <label class="lbl" for="pull-body">{t("pull.field.body")}</label>
    <textarea id="pull-body" class="inp mono body" rows="6" bind:value={body} disabled={made !== null} spellcheck="false" onkeydown={keydown}
    ></textarea>

    <div class="pair">
      <div>
        <label class="lbl" for="pull-branch">{t("pull.branch")}</label>
        <input id="pull-branch" class="inp mono" bind:value={branch} disabled={made !== null || resume} autocomplete="off" spellcheck="false" onkeydown={keydown} />
      </div>
      <div>
        <label class="lbl" for="pull-base">{t("pull.base")}</label>
        <input id="pull-base" class="inp mono" bind:value={base} disabled={made !== null} autocomplete="off" spellcheck="false" onkeydown={keydown} />
      </div>
    </div>

    {#if resume}
      <p class="hint">{tf("pull.resume", { branch: draft.branch })}</p>
    {:else}
      <div class="lbl">{t("pull.files")}</div>
      {#if nothing}
        <p class="hint">{t("pull.nothing")}</p>
      {:else}
        <ul class="files" aria-label={t("pull.files")}>
          {#each draft.files as file (file.path)}
            <li class:secret={file.secret}>
              <label>
                <input
                  type="checkbox"
                  checked={ticked.includes(file.path)}
                  disabled={file.secret || made !== null}
                  onchange={() => toggle(file.path)}
                />
                <span class="state {file.state}">{t(`pull.state.${file.state}`)}</span>
                <span class="path">{file.path}</span>
              </label>
              {#if file.secret}<span class="why">{t("pull.secret")}</span>{/if}
            </li>
          {/each}
        </ul>
      {/if}
      <p class="plan" hidden={made !== null}>
        {tf("pull.plan", { branch: branch || "…", from: draft.current || t("pull.detached"), count: String(ticked.length), base: base || "…" })}
      </p>
    {/if}
  {/if}

  {#if draft}
    <label class="merge" class:off={made !== null}>
      <input type="checkbox" bind:checked={autoMerge} disabled={made !== null} />
      <span>
        <b>{t("pull.merge.label")}</b>
        <small>{t("pull.merge.note")}</small>
      </span>
    </label>
    {#if autoMerge && made === null}
      <div class="method">
        <span class="lbl">{t("pull.merge.method")}</span>
        <Segmented options={METHODS} value={method} label={(v) => t(`pull.method.${v}`)} onpick={(v) => (method = v)} name={t("pull.merge.method")} />
      </div>
    {/if}
  {/if}

  {#if github}<p class="hint">{ghLine(github)}</p>{/if}

  <div class="footer">
    <span class="sp"></span>
    {#if made}
      <button class="btn primary" onclick={onclose}>{t("issue.close")}</button>
    {:else}
      <button class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button class="btn primary" disabled={!canCreate} onclick={create}>
        {busy ? t("issue.creating") : t("pull.create")}
      </button>
    {/if}
  </div>
</Sheet>

<style>
  .where {
    color: var(--secondary);
    font-size: 12.5px;
    margin-bottom: 4px;
  }

  .repo {
    font-family: var(--mono);
    color: var(--primary);
  }

  .body {
    display: block;
    min-height: 110px;
    resize: vertical;
  }

  .pair {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }

  .hint {
    color: var(--secondary);
    font-size: 13px;
    margin: 10px 0 0;
  }

  .plan {
    font-size: 13px;
    margin: 12px 0 0;
    padding: 9px 12px;
    border-radius: var(--r-s);
    background: var(--fill);
  }

  .files {
    list-style: none;
    margin: 6px 0 0;
    padding: 4px 0;
    max-height: 190px;
    overflow: auto;
    border-radius: var(--r-s);
    border: 1px solid var(--separator);
  }

  .files li {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 10px;
    padding: 3px 10px;
  }

  .files label {
    display: flex;
    align-items: baseline;
    gap: 8px;
    min-width: 0;
  }

  .path {
    font-family: var(--mono);
    font-size: 12.5px;
    word-break: break-all;
  }

  .state {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    min-width: 62px;
    color: var(--secondary);
  }

  .state.new {
    color: var(--green);
  }

  .state.deleted {
    color: var(--red);
  }

  .secret .path {
    color: var(--secondary);
    text-decoration: line-through;
  }

  .why {
    font-size: 12px;
    color: var(--orange);
  }

  .merge {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    margin: 14px 0 0;
    padding: 10px 12px;
    border-radius: var(--r-s);
    border: 1px solid var(--separator);
    cursor: pointer;
  }

  .merge.off {
    cursor: default;
    opacity: 0.7;
  }

  .merge input {
    margin-top: 3px;
  }

  .merge span {
    display: grid;
    gap: 2px;
  }

  .merge small {
    color: var(--secondary);
    font-size: 12.5px;
    line-height: 1.4;
  }

  .method {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 8px 0 0;
  }

  .method .lbl {
    margin: 0;
  }

  .made {
    margin: 12px 0 4px;
    padding: 10px 12px;
    border-radius: var(--r-s);
    background: var(--fill);
    font-size: 13px;
    display: grid;
    gap: 6px;
  }

  .hint.warn {
    color: var(--orange);
  }

  .url {
    font-family: var(--mono);
    word-break: break-all;
    user-select: all;
  }
</style>
