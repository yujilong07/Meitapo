<!-- The supervisor's verdict on a task's work (core: agent/supervisor.py): a separate
     request that sees the request, the changed files and the executor's summary, never
     its conversation. What blocks is shown at once; the rest folds under it. -->
<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import Shield from "@lucide/svelte/icons/shield";
  import { t, tf, tx } from "../../lib/i18n";
  import type { Message } from "../../lib/types";

  let { message }: { message: Message } = $props();

  type Requirement = { requirement: string; status: "done" | "partial" | "missing" | "wrong" | "not_asked"; where: string };
  type Claim = { claim: string; label: "confirmed" | "wrong" | "unconfirmed"; evidence: string };
  type Finding = { severity: "P0" | "P1" | "P2" | "P3"; file: string; line: number; problem: string; fix: string };
  type Form = { requirements: Requirement[]; claims: Claim[]; findings: Finding[]; unseen: string[]; blocking: boolean; by?: string };

  const form = $derived.by((): Form | null => {
    try {
      return message.detail?.review ? (JSON.parse(message.detail.review) as Form) : null;
    } catch {
      return null;
    }
  });
  const round = $derived(message.detail?.round ?? "");
  // A stronger model reviewed (decision 55); none named: the model itself, with a fresh context.
  const by = $derived(message.detail?.reviewer || form?.by || "");
  const fellBack = $derived(message.detail?.reviewer_failed ?? "");
  const met = $derived(form?.requirements.filter((r) => r.status === "done").length ?? 0);
  const tone = { done: "ok", partial: "part", missing: "no", wrong: "no", not_asked: "", confirmed: "ok", unconfirmed: "", P0: "no", P1: "no", P2: "part", P3: "" } as const;
  let open = $state(false);
  // a verdict that sends the work back shows everything that is wrong at once
  const shownReqs = $derived(open ? (form?.requirements ?? []) : (form?.requirements.filter((r) => form?.blocking && r.status !== "done" && r.status !== "not_asked") ?? []));
  const shownClaims = $derived(open ? (form?.claims ?? []) : (form?.claims.filter((c) => form?.blocking && c.label === "wrong") ?? []));
  const shownFindings = $derived(open ? (form?.findings ?? []) : (form?.findings.filter((f) => form?.blocking && f.severity !== "P3") ?? []));
</script>

<div class="card sv">
  <div class="h">
    <span class="ic"><Shield size={16} /></span>
    <span class="tt">
      <b>{t("supervisor.title")}{#if round}{" · "}{tf("supervisor.round", { n: round })}{/if}</b>
      <span>
        {#if !form}{t("supervisor.failed")}
        {:else if form.requirements.length}{tf("supervisor.met", { n: String(met), of: String(form.requirements.length) })}
        {:else}{t("supervisor.what")}{/if}
      </span>
      <span class="who" title={fellBack}>
        {by ? tf("supervisor.by", { name: by }) : fellBack ? t("supervisor.by.fallback") : t("supervisor.by.self")}
      </span>
    </span>
    {#if form}
      <span class="state" class:ok={!form.blocking} class:bad={form.blocking}>
        {#if !form.blocking}<Check size={12} />{/if}{form.blocking ? t("supervisor.back") : t("supervisor.pass")}
      </span>
    {/if}
  </div>

  {#if form}
    {#if shownReqs.length}
      <div class="subh">{t("supervisor.reqs")}</div>
      {#each shownReqs as r, i (i)}
        <div class="req"><span class="tag {tone[r.status]}">{tx(`supervisor.status.${r.status}`)}</span><span>{r.requirement}{#if r.where}{" "}<code>{r.where}</code>{/if}</span></div>
      {/each}
    {/if}
    {#if shownClaims.length}
      <div class="subh">{t("supervisor.claims")}</div>
      {#each shownClaims as c, i (i)}
        <div class="req"><span class="tag {tone[c.label]}">{tx(`supervisor.claim.${c.label}`)}</span><span>«{c.claim}»{#if c.evidence}<span class="ev">{" — "}{c.evidence}</span>{/if}</span></div>
      {/each}
    {/if}
    {#if shownFindings.length}
      <div class="subh">{t("supervisor.findings")}</div>
      {#each shownFindings as f, i (i)}
        <div class="req"><span class="tag {tone[f.severity]}">{f.severity}</span><span><code>{f.file}:{f.line}</code> {f.problem}{#if f.fix}<span class="ev">{" → "}{f.fix}</span>{/if}</span></div>
      {/each}
    {/if}
    {#if form.unseen.length}
      <div class="subh">{t("supervisor.unseen.h")}</div>
      <div class="ev small">{form.unseen.join(", ")}</div>
    {/if}
    {#if form.requirements.length || form.claims.length || form.findings.length}
      <button class="more" onclick={() => (open = !open)} aria-expanded={open}>
        <span class="chev" class:open><ChevronRight size={12} /></span>{open ? t("supervisor.less") : t("supervisor.all")}
      </button>
    {/if}
  {/if}
</div>

<style>
  .sv {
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
    background: var(--purple-soft);
    color: var(--purple);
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

  .tt .who {
    display: block;
  }

  .state {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    white-space: nowrap;
    color: var(--secondary);
  }

  .state.ok {
    color: var(--green);
  }

  .state.bad {
    color: var(--red);
  }

  .subh {
    margin: 12px 0 4px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--tertiary);
  }

  .req {
    display: grid;
    grid-template-columns: 86px 1fr;
    gap: 10px;
    padding: 5px 0;
    border-top: 1px solid var(--separator);
    font-size: 13px;
    line-height: 1.5;
  }

  .subh + .req {
    border-top: 0;
  }

  .req .tag {
    justify-self: start;
  }

  code {
    padding: 0 5px;
    border-radius: 4px;
    background: var(--fill);
    font: 12px var(--mono);
  }

  .ev {
    color: var(--secondary);
  }

  .small {
    font-size: 12.5px;
  }

  .more {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    margin-top: 10px;
    font-size: 12px;
    color: var(--accent);
  }

  .chev {
    display: inline-flex;
    transition: transform var(--t-fast) var(--ease);
  }

  .chev.open {
    transform: rotate(90deg);
  }
</style>
