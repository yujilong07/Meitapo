<!-- The pull request a commit ends or was merged by: where it is, its checks and review, and its page on GitHub. -->
<script lang="ts">
  import ExternalLink from "@lucide/svelte/icons/external-link";
  import { t, tn } from "../../lib/i18n";
  import type { GitPull } from "../../lib/types";
  import PullChip from "./PullChip.svelte";

  let { pull }: { pull: GitPull } = $props();
</script>

<section>
  <div class="head">
    <PullChip {pull} label={t(`history.pr.state.${pull.state}`)} />
    <strong>{pull.title}</strong>
  </div>
  <p class="faint">#{pull.number} · {pull.branch} → {pull.base}{pull.author ? ` · ${pull.author}` : ""}</p>
  {#if pull.ok + pull.pending + pull.failed.length}
    <p class="checks">
      {#if pull.failed.length}<span class="bad">{tn("history.pr.checks.failed", pull.failed.length)}: {pull.failed.slice(0, 3).join(", ")}</span>{/if}
      {#if pull.pending}<span class="waits">{tn("history.pr.checks.pending", pull.pending)}</span>{/if}
      {#if pull.ok}<span class="good">{tn("history.pr.checks.ok", pull.ok)}</span>{/if}
    </p>
  {/if}
  {#if pull.review}<p class="faint">{t(`history.pr.review.${pull.review}`)}</p>{/if}
  {#if pull.body}
    <details>
      <summary>{t("history.pr.body")}</summary>
      <!-- GitHub's text, shown as it is written: nothing in it is followed or loaded -->
      <p class="body">{pull.body}</p>
    </details>
  {/if}
  {#if pull.url}
    <a class="btn ghost small" href={pull.url} target="_blank" rel="noopener noreferrer"><ExternalLink size={13} />{t("history.pr.link")}</a>
  {/if}
</section>

<style>
  section {
    margin: 12px 0 14px;
    padding: 10px 12px;
    border: 1px solid var(--separator);
    border-radius: var(--r-m);
    font-size: 12.5px;
  }

  .head {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  strong {
    min-width: 0;
    overflow-wrap: anywhere;
    font-size: 13px;
  }

  p {
    margin: 5px 0 0;
    overflow-wrap: anywhere;
  }

  .checks {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
  }

  .good {
    color: var(--green);
  }

  .bad {
    color: var(--red);
  }

  .waits {
    color: var(--orange);
  }

  details {
    margin-top: 6px;
  }

  summary {
    color: var(--secondary);
    cursor: pointer;
  }

  .body {
    max-height: 220px;
    overflow: auto;
    white-space: pre-wrap;
  }

  a {
    margin-top: 8px;
    text-decoration: none;
  }
</style>
