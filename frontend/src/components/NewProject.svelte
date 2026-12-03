<script lang="ts">
  import FolderGit2 from "@lucide/svelte/icons/folder-git-2";
  import FolderPlus from "@lucide/svelte/icons/folder-plus";
  import { t } from "../lib/i18n";
  import { app, createProject, notify, pickFolder } from "../lib/store.svelte";

  let folder = $state("");
  let name = $state("");
  let busy = $state(false);

  async function pick() {
    const chosen = await pickFolder(folder).catch((error) => (notify(error.message ?? String(error)), null));
    if (chosen) folder = chosen;
  }

  async function create() {
    busy = true;
    try {
      await createProject(folder.trim(), name.trim());
    } catch (error) {
      notify((error as Error).message ?? String(error));
    } finally {
      busy = false;
    }
  }
</script>

<div class="form">
  <span class="cap">MEITAPO · {t("nav.projects")}</span>
  <h1>{t("project.form.title")}</h1>
  <p class="lead">{t("project.form.text")}</p>

  <label class="field">
    <span>{t("project.form.folder")}</span>
    <div class="row">
      <input bind:value={folder} placeholder="~/projects/shop" spellcheck="false" />
      {#if app.canPickFolder}
        <button class="btn ghost" onclick={pick}><FolderGit2 size={16} /> {t("project.form.pick")}</button>
      {/if}
    </div>
  </label>

  <label class="field">
    <span>{t("project.form.name")} <small>· {t("project.form.name.hint")}</small></span>
    <input bind:value={name} spellcheck="false" placeholder={folder.split("/").filter(Boolean).at(-1) ?? ""} />
  </label>

  <div class="actions">
    <button class="btn primary" disabled={!folder.trim() || busy} onclick={create}>
      <FolderPlus size={16} /> {t("project.form.create")}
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

  .field small {
    font-size: inherit;
    letter-spacing: 0.04em;
    text-transform: none;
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

  .actions {
    display: flex;
    justify-content: flex-end;
  }
</style>
