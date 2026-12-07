<!-- A segmented control: equal parts, and a thumb that slides to the chosen one. The thumb is
     placed by its index (the parts are equal), so nothing is measured and the first paint is
     already right; it moves only when the choice changes. -->
<script lang="ts" generics="T extends string | number">
  interface Props {
    options: readonly T[];
    value: T | undefined;
    label: (value: T) => string;
    onpick: (value: T) => void;
    name?: string; // what is chosen, for screen readers
  }

  let { options, value, label, onpick, name }: Props = $props();
  const at = $derived(value === undefined ? -1 : options.indexOf(value));
</script>

<div class="seg" role="radiogroup" aria-label={name} style:--n={options.length}>
  {#if at >= 0}
    <span class="thumb" aria-hidden="true" style:transform="translateX({at * 100}%)"></span>
  {/if}
  {#each options as option (option)}
    <button type="button" role="radio" aria-checked={option === value} class:on={option === value} onclick={() => onpick(option)}>
      <span>{label(option)}</span>
    </button>
  {/each}
</div>

<style>
  .seg {
    position: relative;
    display: inline-grid;
    grid-auto-flow: column;
    grid-auto-columns: 1fr;
    padding: 2px;
    border-radius: 8px;
    background: var(--fill);
  }

  .thumb {
    position: absolute;
    top: 2px;
    bottom: 2px;
    left: 2px;
    width: calc((100% - 4px) / var(--n));
    border-radius: 6px;
    background: var(--thumb);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12);
    transition: transform var(--t-slow) var(--ease);
  }

  button {
    position: relative;
    padding: 3px 14px;
    font-size: 12px;
    font-weight: 500;
    text-align: center;
    white-space: nowrap;
    color: var(--secondary);
    transition: color var(--t);
  }

  button:hover {
    color: var(--label);
  }

  button.on {
    color: var(--label);
  }

  /* the words are kept lower case to fit in sentences; a control starts with a capital */
  button span {
    display: inline-block;
  }

  button span::first-letter {
    text-transform: uppercase;
  }
</style>
