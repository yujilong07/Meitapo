<!-- An on/off switch: green when on, the knob slides across. -->
<script lang="ts">
  interface Props {
    on: boolean;
    label: string; // what it turns on, for screen readers
    onchange: (on: boolean) => void;
    disabled?: boolean;
  }

  let { on, label, onchange, disabled = false }: Props = $props();
</script>

<button class="switch" class:on role="switch" aria-checked={on} aria-label={label} {disabled} onclick={() => onchange(!on)}></button>

<style>
  .switch {
    position: relative;
    flex: none;
    width: 38px;
    height: 22px;
    border-radius: 11px;
    background: var(--fill-2);
    transition: background-color var(--t) var(--ease-out);
  }

  .switch::after {
    content: "";
    position: absolute;
    top: 2px;
    left: 2px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: #fff;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);
    transition: transform var(--t-slow) var(--ease);
  }

  .switch.on {
    background: var(--green);
  }

  .switch.on::after {
    transform: translateX(16px);
  }

  .switch:disabled {
    opacity: 0.45;
  }
</style>
