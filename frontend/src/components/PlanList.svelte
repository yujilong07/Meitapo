<script lang="ts">
  import { t, tf } from "../lib/i18n";
  import type { PlanStep } from "../lib/types";

  // The model's checklist for a task (agent/plan.py): every step with its status.
  let { steps, caption }: { steps: PlanStep[]; caption: string } = $props();

  const done = $derived(steps.filter((s) => s.status === "done").length);
  const marks = { pending: "[ ]", in_progress: "[>]", done: "[x]" } as const;
</script>

<div class="plan">
  <div class="head">
    <span class="cap">{caption}</span>
    <span class="count">{tf("plan.count", { done: String(done), total: String(steps.length) })}</span>
  </div>
  <ol>
    {#each steps as step, k (k)}
      <li class={step.status} title={t(`plan.status.${step.status}`)}>
        <span class="mark" aria-hidden="true">{marks[step.status]}</span>
        <span class="text">{step.step}</span>
      </li>
    {/each}
  </ol>
</div>

<style>
  .plan {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin: 4px 0;
    padding: 2px 0 2px 14px;
    border-left: 1px solid var(--rule-2);
    font-size: 13px;
  }

  .head {
    display: flex;
    align-items: baseline;
    gap: 12px;
  }

  .cap {
    font-family: var(--mono);
    font-size: 10.5px;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--dim);
  }

  .count {
    font-family: var(--mono);
    font-size: 11px;
    color: var(--faint);
  }

  ol {
    display: flex;
    flex-direction: column;
    gap: 3px;
    margin: 0;
    padding: 0;
    list-style: none;
  }

  li {
    display: flex;
    gap: 8px;
    line-height: 1.45;
    color: var(--dim);
  }

  .mark {
    flex: none;
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--faint);
  }

  li.in_progress,
  li.in_progress .mark {
    color: var(--acid);
  }

  li.done .text {
    color: var(--faint);
    text-decoration: line-through;
    text-decoration-color: var(--rule-2);
  }
</style>
