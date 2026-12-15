<!-- An issue drafted from a task, a feature or a review finding, in a sheet. The model wrote the draft from the
     request and the user reads and edits it. Creating is the approval: only then the core creates the issue
     (GitHub through gh, Jira through its API), and the sheet shows the address of the new issue. -->
<script lang="ts">
  import { ApiError } from "../../lib/api";
  import { refusalText, t, tf } from "../../lib/i18n";
  import {
    createIssue,
    createJiraIssue,
    draftFeatureIssue,
    draftFindingIssue,
    draftIssue,
    githubStatus,
    jiraStatus,
    notify,
  } from "../../lib/store.svelte";
  import type { GithubStatus, IssueDraft, IssueMade, JiraStatus } from "../../lib/types";
  import Sheet from "../ui/Sheet.svelte";

  // The draft comes from a task, from a feature (its title and description), or from one review finding.
  // `target`: GitHub (gh, in the project's repository) or Jira (in the project key the user names).
  let {
    task,
    feature,
    review,
    finding,
    target = "github",
    onclose,
  }: {
    task?: string;
    feature?: string;
    review?: string;
    finding?: string;
    target?: "github" | "jira";
    onclose: () => void;
  } = $props();

  const source = $derived(
    task ? `task:${task}` : feature ? `feature:${feature}` : `finding:${review ?? ""}:${finding ?? ""}`,
  );

  type Made = { url: string; key?: string; installed?: IssueMade["installed"] };

  let draft = $state<IssueDraft | null>(null); // as the model wrote it; the repository comes with it
  let title = $state("");
  let body = $state("");
  let github = $state<GithubStatus | null>(null);
  let jira = $state<JiraStatus | null>(null);
  let project = $state(""); // the Jira project key the issue goes to
  let loaded = $state(false);
  let busy = $state(false);
  let error = $state("");
  let made = $state<Made | null>(null);

  const ready = $derived(
    target === "jira"
      ? jira !== null && jira.configured && project.trim() !== ""
      : github !== null && github.logged_in !== false && draft !== null && draft.repo_code === "",
  );
  const canCreate = $derived(draft !== null && !busy && made === null && title.trim() !== "" && ready);

  function failed(e: unknown) {
    if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
    else notify(e);
  }

  // The draft and the state of the service it goes to, once for this source.
  $effect(() => {
    const id = source;
    loaded = false;
    error = "";
    if (target === "jira") {
      jiraStatus()
        .then((found) => {
          if (id !== source) return;
          jira = found;
          project = found.project;
        })
        .catch(failed);
    } else {
      githubStatus()
        .then((found) => {
          if (id === source) github = found;
        })
        .catch(failed);
    }
    (task ? draftIssue(task) : feature ? draftFeatureIssue(feature) : draftFindingIssue(review ?? "", finding ?? ""))
      .then((found) => {
        if (id !== source) return;
        draft = found;
        title = found.title;
        body = found.body;
        if (target === "github" && found.repo_code) error = refusalText(found.repo_code, {}, found.repo_code);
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
      made = target === "jira" ? await createJiraIssue(title, body, project) : await createIssue(draft.scope, title, body);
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

<Sheet title={t(target === "jira" ? "jira.issue.title" : "issue.title")} text={t(target === "jira" ? "jira.issue.text" : "issue.text")} wide {onclose}>
  {#if error}<div class="err" role="alert">{error}</div>{/if}
  {#if !loaded}<p class="hint">{t("issue.drafting")}</p>{/if}

  {#if draft}
    {#if target === "jira"}
      <label class="lbl" for="jira-project">{t("jira.project")}</label>
      <input
        id="jira-project"
        class="inp mono"
        bind:value={project}
        disabled={made !== null}
        autocomplete="off"
        spellcheck="false"
        onkeydown={keydown}
      />
    {:else}
      <div class="where">{t("issue.repo")}: <span class="repo">{draft.repo}</span></div>
    {/if}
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

  {#if target === "jira" && jira}
    <p class="hint">{jira.configured ? tf("jira.where", { site: jira.site }) : t("jira.not_set")}</p>
  {:else if github}
    <p class="hint">{ghLine(github)}</p>
  {/if}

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
