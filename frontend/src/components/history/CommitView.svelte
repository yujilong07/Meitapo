<!-- One commit, or what is not committed yet: who and when, the message, and each file it changed with its
     diff. A parent opens that commit. -->
<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Copy from "@lucide/svelte/icons/copy";
  import Maximize from "@lucide/svelte/icons/maximize-2";
  import { untrack } from "svelte";
  import { DRAW_LINES, FILE_MARK, counted, patchLines } from "../../lib/diff";
  import { lang, t, tf, tn } from "../../lib/i18n";
  import type { GitDetail, GitPull } from "../../lib/types";
  import DiffBlock from "../DiffBlock.svelte";
  import Explanation from "./Explanation.svelte";
  import PullCard from "./PullCard.svelte";
  import Refs from "./Refs.svelte";

  let {
    project,
    detail,
    pulls,
    onopen,
    onread,
  }: {
    project: string;
    detail: GitDetail;
    pulls: GitPull[]; // the ones it ends or was merged by
    onopen: (hash: string) => void;
    onread: (path: string) => void;
  } = $props();

  const full = new Intl.DateTimeFormat(lang, { dateStyle: "long", timeStyle: "short" });
  const subject = $derived(detail.message.split("\n")[0]);
  const body = $derived(detail.message.slice(subject.length).trim());
  const additions = $derived(detail.files.reduce((sum, f) => sum + f.additions, 0));
  const deletions = $derived(detail.files.reduce((sum, f) => sum + f.deletions, 0));

  // A small commit opens all its files; what the user opened or closed stays when it is read again.
  const few = untrack(() => detail.files.length <= 3 && detail.files.reduce((sum, f) => sum + patchLines(f), 0) <= DRAW_LINES);
  let toggled = $state<Record<string, boolean>>({});
  const open = (path: string) => toggled[path] ?? few;

  let copied = $state(false);
  function copy() {
    navigator.clipboard.writeText(detail.hash);
    copied = true;
    setTimeout(() => (copied = false), 1500);
  }
</script>

<article>
  {#if detail.hash}
    <h3>{subject}</h3>
    {#if body}<p class="body">{body}</p>{/if}
    <dl>
      <dt>{t("history.author")}</dt>
      <dd>{detail.author} <span class="faint">&lt;{detail.email}&gt; · {full.format(detail.when * 1000)}</span></dd>
      {#if detail.committer}
        <dt>{t("history.committer")}</dt>
        <dd>{detail.committer} <span class="faint">· {full.format(detail.committed * 1000)}</span></dd>
      {/if}
      <dt>{t("history.commit")}</dt>
      <dd class="row">
        <code>{detail.hash.slice(0, 12)}</code>
        <button class="btn link small" onclick={copy}><Copy size={12} />{copied ? t("message.copied") : t("message.copy")}</button>
      </dd>
      {#if detail.parents.length}
        <dt>{detail.parents.length > 1 ? t("history.merged") : t("history.parent")}</dt>
        <dd class="row">
          {#each detail.parents as parent (parent)}
            <button class="parent" onclick={() => onopen(parent)}><code>{parent.slice(0, 8)}</code></button>
          {/each}
        </dd>
      {/if}
      {#if detail.refs.length}
        <dt>{t("history.refs")}</dt>
        <dd class="row"><Refs refs={detail.refs} /></dd>
      {/if}
    </dl>
  {:else}
    <h3>{t("history.uncommitted")}</h3>
    <p class="body">{t("history.uncommitted.text")}</p>
  {/if}

  {#each pulls as pull (pull.number)}<PullCard {pull} />{/each}

  {#if detail.files.length}<Explanation {project} {detail} />{/if}

  <div class="total">
    <span class="cap">{tn("history.files", detail.files.length + detail.more_files)}</span>
    <span class="add">+{additions}</span><span class="del">−{deletions}</span>
    {#if detail.parents.length > 1}<span class="faint">{t("history.merge.note")}</span>{/if}
    <span class="sp"></span>
    {#if detail.files.length}
      <button class="btn ghost small read" onclick={() => onread(detail.files[0].path)}><Maximize size={13} />{t("history.read")}</button>
    {/if}
  </div>
  <ul>
    {#each detail.files as file (file.path)}
      <li>
        <div class="line">
        <button class="file" aria-expanded={open(file.path)} onclick={() => (toggled[file.path] = !open(file.path))}>
          <span class="chevron" class:open={open(file.path)}><ChevronRight size={13} /></span>
          <span class="mark {file.status}" title={t(`history.status.${file.status}`)}>{FILE_MARK[file.status]}</span>
          <span class="path">{#if file.old_path}<span class="faint">{file.old_path} → </span>{/if}{file.path}</span>
          {#if counted(file)}<span class="add">+{file.additions}</span><span class="del">−{file.deletions}</span>{/if}
        </button>
        <button class="open" title={t("history.read_file")} aria-label={t("history.read_file")} onclick={() => onread(file.path)}><Maximize size={12} /></button>
        </div>
        {#if open(file.path)}
          {#if file.patch}
            <DiffBlock diff={file.patch} path={file.path} maxHeight={420} />
          {:else}
            <p class="none">{file.binary ? t("history.binary") : file.omitted ? t("history.omitted") : t("history.no_text")}</p>
          {/if}
          {#if file.truncated}<p class="none">{tf("history.truncated", { n: String(file.patch ? file.patch.split("\n").length : 0) })}</p>{/if}
        {/if}
      </li>
    {/each}
  </ul>
  {#if detail.more_files}<p class="none">{tn("history.more_files", detail.more_files)}</p>{/if}
</article>

<style>
  article {
    padding: 18px 20px 24px;
  }

  h3 {
    margin: 0;
    font-size: 16px;
    font-weight: 650;
    line-height: 1.35;
    overflow-wrap: anywhere;
  }

  .body {
    margin: 8px 0 0;
    color: var(--secondary);
    font-size: 13px;
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  dl {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 6px 14px;
    margin: 16px 0 0;
    font-size: 12.5px;
  }

  dt {
    color: var(--tertiary);
  }

  dd {
    margin: 0;
    overflow-wrap: anywhere;
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }

  .parent {
    padding: 1px 6px;
    border-radius: 6px;
    background: var(--fill);
  }

  .parent:hover {
    background: var(--fill-2);
  }

  .total {
    display: flex;
    align-items: baseline;
    gap: 8px;
    margin: 18px 0 6px;
    font-size: 12px;
  }

  ul {
    margin: 0;
    padding: 0;
    list-style: none;
  }

  li {
    margin-bottom: 4px;
  }

  .line {
    display: flex;
    align-items: center;
    gap: 2px;
  }

  .sp {
    flex: 1;
  }

  .open {
    display: grid;
    flex: none;
    place-items: center;
    width: 26px;
    height: 26px;
    border-radius: var(--r-s);
    color: var(--tertiary);
  }

  .open:hover {
    background: var(--hover);
    color: var(--label);
  }

  .file {
    display: flex;
    align-items: center;
    gap: 7px;
    flex: 1;
    min-width: 0;
    min-height: 28px;
    padding: 2px 6px;
    border-radius: var(--r-s);
    text-align: left;
    font-size: 12px;
  }

  .file:hover {
    background: var(--hover);
  }

  .chevron {
    display: flex;
    color: var(--tertiary);
    transition: transform var(--t) var(--ease);
  }

  .chevron.open {
    transform: rotate(90deg);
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

  .path {
    flex: 1;
    min-width: 0;
    font-family: var(--mono);
    overflow-wrap: anywhere;
  }

  .add {
    color: var(--green);
    font-family: var(--mono);
    font-size: 11.5px;
  }

  .del {
    color: var(--red);
    font-family: var(--mono);
    font-size: 11.5px;
  }

  .none {
    margin: 2px 0 8px 30px;
    color: var(--tertiary);
    font-size: 12px;
  }
</style>
