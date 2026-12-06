<!-- A new project, in a sheet: its folder (typed, or picked in the window's dialog) and an
     optional name. What the core refuses (a home folder, a file, a secret) is said under
     the folder, where it can be fixed. -->
<script lang="ts">
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import { ApiError } from "../lib/api";
  import { refusalText, t } from "../lib/i18n";
  import { go } from "../lib/nav.svelte";
  import { app, createProject, notify, pickFolder } from "../lib/store.svelte";
  import Sheet from "./ui/Sheet.svelte";

  let { onclose }: { onclose: () => void } = $props();

  let folder = $state("");
  let name = $state("");
  let busy = $state(false);
  let error = $state("");

  async function pick() {
    const chosen = await pickFolder(folder).catch((e) => (notify(e), null));
    if (chosen) folder = chosen;
  }

  async function create(event: SubmitEvent) {
    event.preventDefault();
    busy = true;
    error = "";
    try {
      const project = await createProject(folder.trim(), name.trim());
      onclose();
      await go(project.id);
    } catch (e) {
      if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
      else notify(e);
    } finally {
      busy = false;
    }
  }
</script>

<Sheet title={t("project.form.title")} text={t("project.form.text")} {onclose}>
  <form onsubmit={create}>
    <label class="lbl" for="pf">{t("project.form.folder")}</label>
    <div class="line">
      <input id="pf" class="inp mono" class:bad={!!error} bind:value={folder} placeholder="~/projects/shop" spellcheck="false" />
      {#if app.canPickFolder}
        <button type="button" class="btn" onclick={pick}><FolderOpen size={15} />{t("project.form.pick")}</button>
      {/if}
    </div>
    {#if error}<div class="err" role="alert">{error}</div>{/if}

    <label class="lbl" for="pn">{t("project.form.name")} <small>· {t("project.form.name.hint")}</small></label>
    <input id="pn" class="inp" bind:value={name} spellcheck="false" placeholder={folder.split("/").filter(Boolean).at(-1) ?? ""} />

    <div class="footer">
      <span class="sp"></span>
      <button type="button" class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button type="submit" class="btn primary" disabled={!folder.trim() || busy}>{t("project.form.create")}</button>
    </div>
  </form>
</Sheet>

<style>
  .line {
    display: flex;
    gap: 8px;
  }
</style>
