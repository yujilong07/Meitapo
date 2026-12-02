<script lang="ts">
  import FolderGit2 from "@lucide/svelte/icons/folder-git-2";
  import ScanSearch from "@lucide/svelte/icons/scan-search";
  import { t, tx } from "../lib/i18n";
  import { app, notify, pickFolder, startReview } from "../lib/store.svelte";
  import type { ReviewMode } from "../lib/types";

  let folder = $state("");
  let mode = $state<ReviewMode>("working");
  let base = $state("");
  let busy = $state(false);
  const ready = $derived(app.runtime?.phase === "ready");
  const modes: ReviewMode[] = ["working", "branch", "commit"];

  async function pick() {
    const chosen = await pickFolder();
    if (chosen) folder = chosen;
  }

  async function start() {
    busy = true;
    try {
      await startReview(folder, mode, mode === "working" ? "" : base);
    } catch (error) {
      notify((error as Error).message ?? String(error));
    } finally {
      busy = false;
    }
  }
</script>

<div class="form">
  <div class="logo"><ScanSearch size={26} /></div>
  <h1>{t("review.form.title")}</h1>
  <p class="lead">{t("review.form.text")}</p>

  <label class="field">
    <span>{t("review.form.folder")}</span>
    <div class="row">
      <input bind:value={folder} placeholder="~/Документи/project" spellcheck="false" />
      <button class="btn ghost" onclick={pick}><FolderGit2 size={16} /> {t("review.form.pick")}</button>
    </div>
  </label>

  <div class="field">
    <span>{t("review.form.what")}</span>
    <div class="modes" role="radiogroup">
      {#each modes as m}
        <button class="mode" class:selected={mode === m} role="radio" aria-checked={mode === m} onclick={() => (mode = m)}>
          <strong>{tx(`review.mode.${m}`)}</strong>
          <small>{tx(`review.mode.${m}.hint`)}</small>
        </button>
      {/each}
    </div>
  </div>

  {#if mode !== "working"}
    <label class="field">
      <span>{mode === "branch" ? t("review.form.base.branch") : t("review.form.base.commit")}</span>
      <input bind:value={base} placeholder={mode === "branch" ? "main" : "HEAD"} spellcheck="false" />
    </label>
  {/if}

  <div class="actions">
    {#if !ready}<span class="hint">{t("review.form.notready")}</span>{/if}
    <button class="btn primary" disabled={!ready || !folder.trim() || busy} onclick={start}>
      <ScanSearch size={16} /> {t("review.form.start")}
    </button>
  </div>
</div>

<style>
  .form {
    max-width: 640px;
    margin: 0 auto;
    padding: 9vh 28px 28px;
  }

  .logo {
    display: inline-grid;
    place-items: center;
    width: 54px;
    height: 54px;
    border-radius: 16px;
    background: var(--gradient);
    color: var(--on-accent);
  }

  h1 {
    margin: 16px 0 6px;
    font-size: 24px;
  }

  .lead {
    margin: 0 0 26px;
    color: var(--muted);
  }

  .field {
    display: grid;
    gap: 8px;
    margin-bottom: 20px;
  }

  .field > span {
    font-size: 13px;
    font-weight: 600;
    color: var(--muted);
  }

  .row {
    display: flex;
    gap: 8px;
  }

  input {
    flex: 1;
    padding: 10px 12px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font: inherit;
    font-family: var(--mono);
    font-size: 13px;
  }

  input:focus {
    outline: none;
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }

  .modes {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 8px;
  }

  .mode {
    display: grid;
    gap: 4px;
    padding: 12px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    text-align: left;
  }

  .mode:hover {
    background: var(--surface);
  }

  .mode.selected {
    border-color: var(--accent);
    background: var(--accent-soft);
  }

  .mode small {
    color: var(--muted);
    font-size: 12px;
    line-height: 1.35;
  }

  .actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 12px;
  }

  .hint {
    color: var(--faint);
    font-size: 13px;
  }
</style>
