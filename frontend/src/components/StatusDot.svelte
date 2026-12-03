<script lang="ts">
  import { app } from "../lib/store.svelte";

  const phase = $derived(app.connected ? (app.runtime?.phase ?? "detecting") : "offline");
</script>

<span class="dot {phase}" aria-hidden="true"></span>

<style>
  .dot {
    width: 7px;
    height: 7px;
    flex: none;
    background: var(--faint);
    transition: background var(--t) var(--ease);
  }

  .ready {
    background: var(--acid);
  }

  .loading,
  .measuring,
  .installing,
  .detecting {
    background: var(--amber);
    animation: pulse 1.2s var(--ease) infinite;
  }

  .error,
  .offline {
    background: var(--red);
  }
</style>
