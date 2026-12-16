<!-- A commit's changes over the whole window: its files on the left, their diffs one after another on the
     right, in one column or the old beside the new. Escape goes back to the commit. -->
<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import { onMount, tick, untrack } from "svelte";
  import { look, setLook } from "../../lib/appearance.svelte";
  import { DRAW_LINES, FILE_MARK, counted, patchLines } from "../../lib/diff";
  import { t, tf, tn } from "../../lib/i18n";
  import { notify } from "../../lib/store.svelte";
  import type { GitDetail } from "../../lib/types";
  import DiffBlock from "../DiffBlock.svelte";
  import Segmented from "../ui/Segmented.svelte";

  let { detail, start, onclose }: { detail: GitDetail; start: string; onclose: () => void } = $props();

  let current = $state(untrack(() => start)); // the file chosen on the left
  let diffs: HTMLElement | undefined = $state();
  let wanted = $state<Record<string, boolean>>({}); // files asked for past the limit

  // The files drawn at once: in order, as long as they fit. The others wait to be asked for, so a large
  // commit does not hold up the window.
  const within = $derived.by(() => {
    const paths = new Set<string>();
    let left = DRAW_LINES;
    for (const file of detail.files) {
      const lines = patchLines(file);
      if (lines > left) continue;
      left -= lines;
      paths.add(file.path);
    }
    return paths;
  });
  const drawn = (path: string) => within.has(path) || !!wanted[path];

  // a folder git lists whole (a repository inside this one) ends in a slash
  const bare = (path: string) => path.replace(/\/$/, "");
  const name = (path: string) => bare(path).slice(bare(path).lastIndexOf("/") + 1);
  const folder = (path: string) => bare(path).slice(0, bare(path).length - name(path).length);
  const title = $derived(detail.hash ? detail.message.split("\n")[0] : t("history.uncommitted"));

  async function go(path: string) {
    current = path;
    wanted[path] = true;
    await tick();
    diffs?.querySelector(`[data-path="${CSS.escape(path)}"]`)?.scrollIntoView({ block: "start" });
  }
  onMount(() => go(start));

  // the list marks the file being read
  function follow() {
    if (!diffs || diffs.scrollTop + diffs.clientHeight >= diffs.scrollHeight - 2) return; // at the end: the one chosen
    const top = diffs.getBoundingClientRect().top + 40;
    let found = detail.files[0].path;
    for (const section of diffs.querySelectorAll<HTMLElement>("section")) {
      if (section.getBoundingClientRect().top > top) break;
      found = section.dataset.path ?? found;
    }
    current = found;
  }

  function keydown(event: KeyboardEvent) {
    const listed = (event.target as HTMLElement).closest("nav");
    const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
    if (event.key === "Escape") onclose();
    else if (listed && step) {
      const at = detail.files.findIndex((f) => f.path === current);
      const next = detail.files[at + step];
      if (next) go(next.path);
    } else return;
    event.preventDefault(); // the history behind leaves the key alone
  }
</script>

<svelte:window onkeydown={keydown} />

<div class="reader">
  <header>
    <button class="btn ghost small" onclick={onclose}><ArrowLeft size={14} />{t("history.to_commit")}</button>
    <h2 {title}>{title}</h2>
    <div class="mode">
      <Segmented
        options={["unified", "split"] as const}
        value={look.diff_view}
        label={(view) => t(`diff.${view}`)}
        onpick={(view) => setLook("diff_view", view).catch(notify)}
      />
    </div>
  </header>
  <div class="body">
    <nav>
      {#each detail.files as file (file.path)}
        <button class:on={file.path === current} title={file.path} onclick={() => go(file.path)}>
          <span class="mark {file.status}">{FILE_MARK[file.status]}</span>
          <span class="names"><span class="name">{name(file.path)}</span><span class="dir">{folder(file.path)}</span></span>
          {#if counted(file)}<span class="add">+{file.additions}</span><span class="del">−{file.deletions}</span>{/if}
        </button>
      {/each}
    </nav>
    <div class="diffs" bind:this={diffs} onscroll={follow}>
      {#each detail.files as file (file.path)}
        <section data-path={file.path}>
          <h4>
            <span class="mark {file.status}">{FILE_MARK[file.status]}</span>
            <span class="path">{file.old_path ? `${file.old_path} → ${file.path}` : file.path}</span>
          </h4>
          {#if file.patch && !drawn(file.path)}
            <button class="btn link small draw" onclick={() => (wanted[file.path] = true)}>{tn("act.more", patchLines(file))}</button>
          {:else if file.patch}
            <DiffBlock diff={file.patch} path={file.path} split={look.diff_view === "split"} wrap maxHeight={null} />
          {:else}
            <p class="none">{file.binary ? t("history.binary") : file.omitted ? t("history.omitted") : t("history.no_text")}</p>
          {/if}
          {#if file.truncated}<p class="none">{tf("history.truncated", { n: String(file.patch.split("\n").length) })}</p>{/if}
        </section>
      {/each}
    </div>
  </div>
</div>

<style>
  .reader {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  header {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--separator);
  }

  h2 {
    flex: 1;
    min-width: 0;
    margin: 0;
    overflow: hidden;
    font-size: 14px;
    font-weight: 650;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .body {
    display: grid;
    flex: 1;
    grid-template-columns: 240px minmax(0, 1fr);
    min-height: 0;
  }

  nav {
    overflow: auto;
    padding: 8px;
    border-right: 1px solid var(--separator);
  }

  nav button {
    display: flex;
    align-items: center;
    gap: 7px;
    width: 100%;
    padding: 4px 6px;
    border-radius: var(--r-s);
    text-align: left;
    font-size: 12px;
  }

  nav button:hover {
    background: var(--hover);
  }

  nav button.on {
    background: var(--accent-soft);
  }

  .names {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-width: 0;
  }

  .name,
  .dir {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .dir {
    color: var(--tertiary);
    font-size: 11px;
  }

  .diffs {
    overflow: auto;
    padding: 0 16px 24px;
  }

  section {
    padding-top: 4px;
  }

  h4 {
    position: sticky;
    top: 0;
    z-index: 1;
    display: flex;
    align-items: center;
    gap: 7px;
    margin: 0;
    padding: 8px 0 6px;
    background: var(--window);
    font: 500 12.5px/1.4 var(--mono);
    overflow-wrap: anywhere;
  }

  .path {
    min-width: 0;
  }

  .mark {
    flex: none;
    width: 17px;
    border-radius: 4px;
    font: 600 11px/17px var(--mono);
    text-align: center;
  }

  .mark.added {
    background: var(--green-soft);
    color: var(--green);
  }

  .mark.modified,
  .mark.renamed {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .mark.deleted {
    background: var(--red-soft);
    color: var(--red);
  }

  .add {
    color: var(--green);
    font-family: var(--mono);
    font-size: 11px;
  }

  .del {
    color: var(--red);
    font-family: var(--mono);
    font-size: 11px;
  }

  .draw {
    margin-bottom: 8px;
  }

  .none {
    margin: 4px 0 8px;
    color: var(--tertiary);
    font-size: 12px;
  }
</style>
