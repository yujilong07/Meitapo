<!-- A new code review, in a sheet: the repository (the project's folder when opened from a
     project), what to review, and the base for a branch or a commit. -->
<script lang="ts">
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import { ApiError } from "../lib/api";
  import { refusalText, t, tx } from "../lib/i18n";
  import { reveal, reviewKey } from "../lib/nav.svelte";
  import { app, notify, pickFolder, startReview } from "../lib/store.svelte";
  import type { ReviewMode } from "../lib/types";
  import Sheet from "./ui/Sheet.svelte";

  let { folder: start = "", onclose }: { folder?: string; onclose: () => void } = $props();

  // svelte-ignore state_referenced_locally
  let folder = $state(start);
  let mode = $state<ReviewMode>("working");
  let base = $state("");
  let busy = $state(false);
  let error = $state("");
  const ready = $derived(app.runtime?.phase === "ready");
  const modes: ReviewMode[] = ["working", "branch", "commit"];

  async function pick() {
    const chosen = await pickFolder(folder).catch((e) => (notify(e), null));
    if (chosen) folder = chosen;
  }

  async function begin(event: SubmitEvent) {
    event.preventDefault();
    busy = true;
    error = "";
    try {
      const review = await startReview(folder.trim(), mode, mode === "working" ? "" : base);
      onclose();
      // listed at once (the core's event follows), so the review opens where it lives
      const { id, repo, target, status, created } = review;
      app.reviews = [...app.reviews.filter((r) => r.id !== id), { id, repo, target, status, created, files: review.files.length, findings: 0 }];
      await reveal(reviewKey(review.id));
    } catch (e) {
      if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
      else notify(e);
    } finally {
      busy = false;
    }
  }
</script>

<Sheet title={t("review.form.title")} text={t("review.form.text")} {onclose}>
  <form onsubmit={begin}>
    <label class="lbl" for="rf">{t("review.form.folder")}</label>
    <div class="line">
      <input id="rf" class="inp mono" class:bad={!!error} bind:value={folder} placeholder="~/projects/shop" spellcheck="false" />
      {#if app.canPickFolder}
        <button type="button" class="btn" onclick={pick}><FolderOpen size={15} />{t("review.form.pick")}</button>
      {/if}
    </div>
    {#if error}<div class="err" role="alert">{error}</div>{/if}

    <span class="lbl">{t("review.form.what")}</span>
    <div class="choice" role="radiogroup">
      {#each modes as m (m)}
        <button type="button" role="radio" aria-checked={mode === m} class:on={mode === m} onclick={() => (mode = m)}>
          <span class="rd"></span>
          <span><b>{tx(`review.mode.${m}`)}</b><span>{tx(`review.mode.${m}.hint`)}</span></span>
        </button>
      {/each}
    </div>

    {#if mode !== "working"}
      <label class="lbl" for="rb">{mode === "branch" ? t("review.form.base.branch") : t("review.form.base.commit")}</label>
      <input id="rb" class="inp mono" bind:value={base} placeholder={mode === "branch" ? "main" : "HEAD"} spellcheck="false" />
    {/if}

    {#if !ready}<p class="note">{t("review.form.notready")}</p>{/if}
    <div class="footer">
      <span class="sp"></span>
      <button type="button" class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button type="submit" class="btn primary" disabled={!ready || !folder.trim() || busy}>{t("review.form.start")}</button>
    </div>
  </form>
</Sheet>

<style>
  .line {
    display: flex;
    gap: 8px;
  }

  .choice {
    display: grid;
    gap: 6px;
  }

  .choice button {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    width: 100%;
    padding: 10px 12px;
    border-radius: var(--r-m);
    border: 1px solid var(--separator);
    text-align: left;
    transition:
      border-color var(--t),
      background-color var(--t);
  }

  .choice button.on {
    border-color: var(--accent);
    background: var(--accent-soft);
  }

  .rd {
    flex: none;
    width: 16px;
    height: 16px;
    margin-top: 1px;
    border-radius: 50%;
    border: 1.5px solid var(--tertiary);
    transition: border var(--t) var(--ease);
  }

  .on .rd {
    border: 5px solid var(--accent);
  }

  .choice b {
    display: block;
    font-weight: 600;
  }

  .choice span span {
    color: var(--secondary);
    font-size: 12px;
  }
</style>
