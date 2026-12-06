<!-- The model's checklist for a task (agent/plan.py): every step with its state. -->
<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import { t, tf } from "../../lib/i18n";
  import type { PlanStep } from "../../lib/types";

  let { steps, carried = false }: { steps: PlanStep[]; carried?: boolean } = $props();

  const done = $derived(steps.filter((s) => s.status === "done").length);
</script>

<div class="plan">
  <h5>{carried ? t("plan.carried") : t("plan.caption")}<span>{tf("plan.count", { done: String(done), total: String(steps.length) })}</span></h5>
  {#each steps as step, k (k)}
    <div class="item {step.status}" title={t(`plan.status.${step.status}`)}>
      <span class="box">{#if step.status === "done"}<Check size={10} strokeWidth={3} />{/if}</span>
      <span>{step.step}</span>
    </div>
  {/each}
</div>

<style>
  .plan {
    margin: 4px 0 14px;
    padding: 10px 12px;
    border: 1px solid var(--separator);
    border-radius: var(--r-m);
    animation: rise var(--t-slow) var(--ease) both;
  }

  h5 {
    display: flex;
    justify-content: space-between;
    margin: 0 0 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
  }

  h5 span {
    font-weight: 400;
    color: var(--tertiary);
  }

  .item {
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 3px 0;
    font-size: 13px;
  }

  .box {
    flex: none;
    display: grid;
    place-items: center;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    border: 1.5px solid var(--tertiary);
    transition:
      background-color var(--t) var(--ease),
      border-color var(--t) var(--ease);
  }

  .done .box {
    background: var(--green);
    border-color: var(--green);
    color: #fff;
  }

  .in_progress .box {
    border-color: var(--accent);
    border-top-color: transparent;
    animation: spin 1s linear infinite;
  }

  .done span:last-child {
    color: var(--secondary);
    text-decoration: line-through;
    text-decoration-color: var(--fill-2);
  }

  .in_progress span:last-child {
    color: var(--accent);
  }
</style>
