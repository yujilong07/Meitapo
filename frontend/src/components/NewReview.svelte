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
    const chosen = await pickFolder(folder).catch((error) => (notify(error.message ?? String(error)), null));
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
  <span class="cap">MEITAPO · {t("nav.reviews")}</span>
  <h1>{t("review.form.title")}</h1>
  <p class="lead">{t("review.form.text")}</p>

  <label class="field">
    <span>{t("review.form.folder")}</span>
    <div class="row">
      <input bind:value={folder} placeholder="~/Документи/project" spellcheck="false" />
      {#if app.canPickFolder}
        <button class="btn ghost" onclick={pick}><FolderGit2 size={16} /> {t("review.form.pick")}</button>
      {/if}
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
    padding: 10vh 28px 28px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  h1 {
    margin: 14px 0 8px;
    font: 300 28px/1.2 var(--font);
    letter-spacing: -0.01em;
    color: var(--bright);
  }

  .lead {
    margin: 0 0 28px;
    color: var(--dim);
  }

  .field {
    display: grid;
    gap: 8px;
    margin-bottom: 22px;
  }

  .field > span {
    font-size: 10.5px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .row {
    display: flex;
    gap: 8px;
  }

  input {
    flex: 1;
    padding: 9px 12px;
    border: 1px solid var(--rule-2);
    background: var(--void);
    color: var(--bright);
    transition: border-color var(--t-fast) var(--ease);
  }

  input:focus {
    outline: none;
    border-color: var(--acid);
  }

  .modes {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    border: 1px solid var(--rule-2);
  }

  .mode {
    display: grid;
    align-content: start;
    gap: 4px;
    padding: 12px;
    text-align: left;
    box-shadow: inset 0 0 0 transparent;
    transition:
      background var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .mode + .mode {
    border-left: 1px solid var(--rule-2);
  }

  .mode strong {
    font-weight: 500;
    color: var(--text);
  }

  .mode:hover {
    background: var(--hover);
  }

  .mode.selected {
    background: var(--raise);
    box-shadow: inset 0 2px 0 var(--acid);
  }

  .mode.selected strong {
    color: var(--bright);
  }

  .mode small {
    font-family: var(--font);
    color: var(--dim);
    font-size: 12px;
    line-height: 1.4;
  }

  .actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 14px;
  }

  .hint {
    color: var(--faint);
    font-size: 12px;
  }
</style>
