<script lang="ts">
  import { app } from "../lib/store.svelte";

  const phase = $derived(app.connected ? (app.runtime?.phase ?? "detecting") : "offline");
</script>

<span class="dot {phase}" aria-hidden="true"></span>

<style>
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex: none;
    background: var(--faint);
  }

  .ready {
    background: var(--ok);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
  }

  .loading,
  .measuring,
  .installing,
  .detecting {
    background: var(--warn);
    animation: blink 1.2s ease-in-out infinite;
  }

  .error,
  .offline {
    background: var(--err);
  }

  @keyframes blink {
    50% {
      opacity: 0.35;
    }
  }
</style>
