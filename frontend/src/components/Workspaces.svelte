<script lang="ts">
  import Folder from "@lucide/svelte/icons/folder";
  import FolderPlus from "@lucide/svelte/icons/folder-plus";
  import X from "@lucide/svelte/icons/x";
  import { t } from "../lib/i18n";
  import { app, notify, pickFolder, setWorkspaces } from "../lib/store.svelte";
  import type { Workspace } from "../lib/types";

  const folders = $derived(app.settings?.workspaces ?? []);
  const name = (path: string) => path.split("/").filter(Boolean).at(-1) ?? path;

  async function save(next: Workspace[]) {
    try {
      await setWorkspaces(next);
    } catch (error) {
      notify((error as Error).message ?? String(error));
    }
  }

  async function add() {
    const path = await pickFolder();
    if (path && !folders.some((f) => f.path === path)) await save([...folders, { path, access: "read" }]);
  }

  const toggle = (path: string) =>
    save(folders.map((f) => (f.path === path ? { ...f, access: f.access === "read" ? "auto" : "read" } : f)));
  const remove = (path: string) => save(folders.filter((f) => f.path !== path));
</script>

<section>
  <div class="title">
    <span>{t("ws.title")}</span>
    <button class="icon-btn" title={t("ws.add")} onclick={add}><FolderPlus size={15} /></button>
  </div>
  {#each folders as folder (folder.path)}
    <div class="folder" title={folder.path}>
      <Folder size={14} />
      <span class="name">{name(folder.path)}</span>
      <button class="access {folder.access}" title={t("ws.toggle")} onclick={() => toggle(folder.path)}>
        {folder.access === "auto" ? t("ws.auto") : t("ws.read")}
      </button>
      <button class="icon-btn remove" title={t("ws.remove")} onclick={() => remove(folder.path)}><X size={13} /></button>
    </div>
  {:else}
    <button class="empty" onclick={add}>{t("ws.empty")}</button>
  {/each}
</section>

<style>
  section {
    padding: 10px 0 8px;
    border-top: 1px solid var(--rule);
  }

  .title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 10px 4px 18px;
    font-size: 10.5px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .folder {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px 4px 18px;
    color: var(--dim);
    transition: background var(--t-fast) var(--ease);
  }

  .folder:hover {
    background: var(--hover);
  }

  .name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text);
    font-family: var(--font);
  }

  .access {
    padding: 0 6px;
    font-size: 11px;
    border: 1px solid var(--rule-2);
    color: var(--dim);
    white-space: nowrap;
    transition:
      border-color var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .access:hover {
    border-color: var(--dim);
    color: var(--text);
  }

  .access.auto {
    border-color: var(--amber);
    color: var(--amber);
  }

  .remove {
    width: 22px;
    height: 22px;
    opacity: 0;
    transition: opacity var(--t-fast) var(--ease);
  }

  .folder:hover .remove {
    opacity: 1;
  }

  .empty {
    display: block;
    width: 100%;
    padding: 4px 18px;
    text-align: left;
    color: var(--faint);
    transition:
      background var(--t-fast) var(--ease),
      color var(--t-fast) var(--ease);
  }

  .empty:hover {
    background: var(--hover);
    color: var(--text);
  }
</style>
