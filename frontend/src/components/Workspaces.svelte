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
    save(folders.map((f) => (f.path === path ? { ...f, access: f.access === "read" ? "write" : "read" } : f)));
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
        {folder.access === "write" ? t("ws.write") : t("ws.read")}
      </button>
      <button class="icon-btn remove" title={t("ws.remove")} onclick={() => remove(folder.path)}><X size={13} /></button>
    </div>
  {:else}
    <button class="empty" onclick={add}>{t("ws.empty")}</button>
  {/each}
</section>

<style>
  section {
    padding: 8px 0 4px;
    border-top: 1px solid var(--border-soft);
  }

  .title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 4px 4px 10px;
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.4px;
    text-transform: uppercase;
    color: var(--faint);
  }

  .folder {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 5px 4px 5px 10px;
    border-radius: var(--radius-sm);
    color: var(--muted);
    font-size: 13px;
  }

  .folder:hover {
    background: var(--surface);
  }

  .name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text);
  }

  .access {
    padding: 1px 8px;
    border-radius: 999px;
    font-size: 11px;
    background: var(--surface-2);
    color: var(--muted);
    white-space: nowrap;
  }

  .access.write {
    background: color-mix(in srgb, var(--warn) 18%, transparent);
    color: var(--warn);
  }

  .remove {
    width: 22px;
    height: 22px;
    opacity: 0;
  }

  .folder:hover .remove {
    opacity: 1;
  }

  .empty {
    display: block;
    width: 100%;
    padding: 6px 10px;
    text-align: left;
    font-size: 12.5px;
    color: var(--faint);
    border-radius: var(--radius-sm);
  }

  .empty:hover {
    background: var(--surface);
    color: var(--muted);
  }
</style>
