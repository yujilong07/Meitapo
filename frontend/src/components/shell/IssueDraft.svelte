<!-- A GitHub issue drafted from a task, in a sheet. The model wrote the draft from the task's request and
     the user reads and edits it. Creating is the approval: only then the core runs gh, and the sheet
     shows what gh the core used, whether Meitapo installed it, and the address of the new issue. -->
<script lang="ts">
  import { ApiError } from "../../lib/api";
  import { refusalText, t, tf } from "../../lib/i18n";
  import { createIssue, draftFeatureIssue, draftFindingIssue, draftIssue, githubStatus, notify } from "../../lib/store.svelte";
  import type { GithubStatus, IssueDraft, IssueMade } from "../../lib/types";
  import Sheet from "../ui/Sheet.svelte";

  // The draft comes from a task, from a feature (its title and description), or from one review finding.
  let {
    task,
    feature,
    review,
    finding,
    onclose,
  }: { task?: string; feature?: string; review?: string; finding?: string; onclose: () => void } = $props();

  const source = $derived(
    task ? `task:${task}` : feature ? `feature:${feature}` : `finding:${review ?? ""}:${finding ?? ""}`,
  );

  let draft = $state<IssueDraft | null>(null); // as the model wrote it; the repository comes with it
  let title = $state("");
  let body = $state("");
  let status = $state<GithubStatus | null>(null);
  let loaded = $state(false);
  let busy = $state(false);
  let error = $state("");
  let made = $state<IssueMade | null>(null);

  const canCreate = $derived(
    draft !== null && !busy && made === null && title.trim() !== "" && status !== null && status.logged_in !== false,
  );

  function failed(e: unknown) {
    if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
    else notify(e);
  }

  // The draft and gh's state, once for this source.
  $effect(() => {
    const id = source;
    loaded = false;
    error = "";
    githubStatus()
      .then((found) => {
        if (id === source) status = found;
      })
      .catch(failed);
    (task ? draftIssue(task) : feature ? draftFeatureIssue(feature) : draftFindingIssue(review ?? "", finding ?? ""))
      .then((found) => {
        if (id !== source) return;
        draft = found;
        title = found.title;
        body = found.body;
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

  async function create() {
    if (!canCreate || !draft) return;
    busy = true;
    error = "";
    try {
      made = await createIssue(draft.scope, title, body);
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
</script>

<Sheet title={t("issue.title")} text={t("issue.text")} wide {onclose}>
  {#if error}<div class="err" role="alert">{error}</div>{/if}
  {#if !loaded}<p class="hint">{t("issue.drafting")}</p>{/if}

  {#if draft}
    <div class="where">{t("issue.repo")}: <span class="repo">{draft.repo}</span></div>
    <label class="lbl" for="issue-title">{t("issue.field.title")}</label>
    <input
      id="issue-title"
      class="inp"
      bind:value={title}
      disabled={made !== null}
      autocomplete="off"
      onkeydown={keydown}
    />
    <label class="lbl" for="issue-body">{t("issue.field.body")}</label>
    <textarea
      id="issue-body"
      class="inp mono body"
      rows="12"
      bind:value={body}
      disabled={made !== null}
      spellcheck="false"
      onkeydown={keydown}
    ></textarea>
  {/if}

  {#if status}<p class="hint">{ghLine(status)}</p>{/if}

  {#if made}
    <div class="made" role="status">
      <div>{t("issue.made")}</div>
      <code class="url">{made.url}</code>
      {#if made.installed}
        <p class="hint">
          {tf("issue.installed", {
            version: made.installed.version,
            source: made.installed.source,
            path: made.installed.path,
          })}
        </p>
      {/if}
    </div>
  {/if}

  <div class="footer">
    <span class="sp"></span>
    {#if made}
      <button class="btn primary" onclick={onclose}>{t("issue.close")}</button>
    {:else}
      <button class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button class="btn primary" disabled={!canCreate} onclick={create}>
        {busy ? t("issue.creating") : t("issue.create")}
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
    min-height: 200px;
    resize: vertical;
  }

  .hint {
    color: var(--secondary);
    font-size: 13px;
    margin: 10px 0 0;
  }

  .made {
    margin-top: 14px;
    padding: 10px 12px;
    border-radius: var(--r-s);
    background: var(--fill);
    font-size: 13px;
    display: grid;
    gap: 6px;
  }

  .url {
    font-family: var(--mono);
    word-break: break-all;
    user-select: all;
  }
</style>
