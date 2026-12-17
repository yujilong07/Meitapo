<!-- What a request's commands last showed (lib/feed.ts outcomeOf): the facts under the model's closing words,
     which can say more than the commands did. Only the commands whose last run ended with an error. -->
<script lang="ts">
  import TriangleAlert from "@lucide/svelte/icons/triangle-alert";
  import type { Outcome } from "../../lib/feed";
  import { t, tf } from "../../lib/i18n";

  let { outcome }: { outcome: Outcome } = $props();
  const failed = $derived(outcome.failed.length + outcome.more);
</script>

<div class="card out">
  <div class="h">
    <span class="ic"><TriangleAlert size={16} /></span>
    <span class="tt">
      <b>{t("outcome.title")}</b>
      <span>{tf("outcome.sub", { n: String(failed), of: String(outcome.commands) })}</span>
    </span>
  </div>
  <div class="list">
    {#each outcome.failed as f (f.command)}
      <div class="item">
        <div class="line">
          <code class="cmd" title={f.command}>{f.command}</code>
          <span class="code">{f.code === null ? t("outcome.stopped") : tf("outcome.exit", { n: String(f.code) })}</span>
        </div>
        {#if f.tail}<div class="tail" title={f.tail}>{f.tail}</div>{/if}
      </div>
    {/each}
    {#if outcome.more}<div class="more">{tf("outcome.more", { n: String(outcome.more) })}</div>{/if}
  </div>
</div>

<style>
  .card {
    margin: 6px 0 14px;
    padding: 14px 16px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  .h {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  .ic {
    flex: none;
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border-radius: 8px;
    background: var(--red-soft);
    color: var(--red);
  }

  .tt {
    flex: 1;
    min-width: 0;
  }

  .tt b {
    display: block;
    font-weight: 600;
  }

  .tt span {
    font-size: 12px;
    color: var(--secondary);
  }

  .list {
    margin-top: 8px;
  }

  .item {
    padding: 6px 0;
    border-top: 1px solid var(--separator);
  }

  .line {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 12px;
  }

  .cmd {
    flex: 1;
    min-width: 0;
    font: 12.5px var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .code {
    flex: none;
    color: var(--red);
    font: 12px var(--mono);
  }

  .tail {
    margin-top: 2px;
    font: 12px var(--mono);
    color: var(--secondary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .more {
    padding-top: 6px;
    border-top: 1px solid var(--separator);
    font-size: 12px;
    color: var(--secondary);
  }
</style>
