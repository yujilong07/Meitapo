<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { t, tf, tx } from "../lib/i18n";
  import type { Message } from "../lib/types";

  // The supervisor's verdict on a task's work (core: agent/supervisor.py). What blocks is
  // shown at once; everything the reviewer went through folds under it.
  let { message }: { message: Message } = $props();

  type Requirement = { requirement: string; status: "done" | "partial" | "missing" | "wrong"; where: string };
  type Claim = { claim: string; label: "confirmed" | "wrong" | "unconfirmed"; evidence: string };
  type Finding = { severity: "P0" | "P1" | "P2" | "P3"; file: string; line: number; problem: string; fix: string };
  type Form = { requirements: Requirement[]; claims: Claim[]; findings: Finding[]; unseen: string[]; blocking: boolean };

  const form = $derived.by((): Form | null => {
    try {
      return message.detail?.review ? (JSON.parse(message.detail.review) as Form) : null;
    } catch {
      return null;
    }
  });
  const round = $derived(message.detail?.round ?? "");
  const blockingFindings = $derived(form?.findings.filter((f) => f.severity !== "P3") ?? []);
  const unmet = $derived(form?.requirements.filter((r) => r.status !== "done") ?? []);
  const wrong = $derived(form?.claims.filter((c) => c.label === "wrong") ?? []);
  const met = $derived(form?.requirements.filter((r) => r.status === "done").length ?? 0);
  let open = $state(false);
</script>

{#if !form}
  <div class="review failed">
    <span class="cap">{t("supervisor.title")}</span>
    <span>{t("supervisor.failed")}</span>
  </div>
{:else}
  <div class="review" class:blocking={form.blocking}>
    <div class="head">
      <span class="cap">{t("supervisor.title")}{#if round}{" · "}{tf("supervisor.round", { n: round })}{/if}</span>
      <span class="verdict">{form.blocking ? t("supervisor.back") : t("supervisor.pass")}</span>
      {#if form.requirements.length}
        <span class="count">{tf("supervisor.met", { n: String(met), of: String(form.requirements.length) })}</span>
      {/if}
    </div>

    {#if form.blocking}
      <ul>
        {#each unmet as r, i (i)}
          <li><span class="tag is-{r.status}">{tx(`supervisor.status.${r.status}`)}</span> {r.requirement}{#if r.where}{" "}<code>{r.where}</code>{/if}</li>
        {/each}
        {#each blockingFindings as f, i (i)}
          <li><span class="tag sev">{f.severity}</span> <code>{f.file}:{f.line}</code> {f.problem}{#if f.fix}{" "}<span class="fix">→ {f.fix}</span>{/if}</li>
        {/each}
        {#each wrong as c, i (i)}
          <li><span class="tag is-wrong">{t("supervisor.claim.wrong")}</span> «{c.claim}»{" — "}{c.evidence}</li>
        {/each}
      </ul>
    {/if}
    {#if form.unseen.length}
      <p class="faint">{tf("supervisor.unseen", { files: form.unseen.join(", ") })}</p>
    {/if}

    {#if form.requirements.length || form.claims.length || form.findings.length}
      <button class="more" onclick={() => (open = !open)} aria-expanded={open}>
        <span class="chev" class:open><ChevronRight size={12} /></span> {t("supervisor.all")}
      </button>
      {#if open}
        <ul class="all">
          {#each form.requirements as r, i (i)}
            <li><span class="tag is-{r.status}">{tx(`supervisor.status.${r.status}`)}</span> {r.requirement}{#if r.where}{" "}<code>{r.where}</code>{/if}</li>
          {/each}
          {#each form.claims as c, i (i)}
            <li><span class="tag is-{c.label}">{tx(`supervisor.claim.${c.label}`)}</span> «{c.claim}»{#if c.evidence}{" — "}{c.evidence}{/if}</li>
          {/each}
          {#each form.findings as f, i (i)}
            <li><span class="tag sev">{f.severity}</span> <code>{f.file}:{f.line}</code> {f.problem}{#if f.fix}{" "}<span class="fix">→ {f.fix}</span>{/if}</li>
          {/each}
        </ul>
      {/if}
    {/if}
  </div>
{/if}

<style>
  .review {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin: 0 0 14px 90px;
    padding: 2px 0 2px 14px;
    border-left: 1px solid var(--acid);
    font-size: 13px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  .review.blocking,
  .review.failed {
    border-left-color: var(--amber);
  }

  .head {
    display: flex;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
  }

  .cap {
    font-family: var(--mono);
    font-size: 10.5px;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--acid);
  }

  .blocking .cap,
  .failed .cap {
    color: var(--amber);
  }

  .verdict {
    color: var(--bright);
  }

  .count,
  .faint {
    margin: 0;
    color: var(--faint);
    font-size: 12px;
  }

  ul {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin: 0;
    padding: 0;
    list-style: none;
  }

  li {
    line-height: 1.5;
  }

  .tag {
    display: inline-block;
    min-width: 22px;
    margin-right: 4px;
    padding: 0 5px;
    border: 1px solid var(--rule-2);
    font-family: var(--mono);
    font-size: 10.5px;
    color: var(--dim);
    text-align: center;
  }

  .tag.is-done,
  .tag.is-confirmed {
    border-color: var(--acid);
    color: var(--acid);
  }

  .tag.is-partial,
  .tag.is-unconfirmed,
  .tag.sev {
    border-color: var(--amber);
    color: var(--amber);
  }

  .tag.is-missing,
  .tag.is-wrong {
    border-color: var(--red);
    color: var(--red);
  }

  code {
    font-family: var(--mono);
    font-size: 12px;
    color: var(--dim);
  }

  .fix {
    color: var(--dim);
  }

  .more {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    width: fit-content;
    padding: 0;
    border: 0;
    background: none;
    color: var(--faint);
    font: inherit;
    font-size: 12px;
    cursor: pointer;
  }

  .more:hover {
    color: var(--bright);
  }

  .chev {
    display: inline-flex;
    transition: transform var(--t-fast) var(--ease);
  }

  .chev.open {
    transform: rotate(90deg);
  }

  .all {
    padding-top: 2px;
    border-top: 1px solid var(--rule);
  }
</style>
