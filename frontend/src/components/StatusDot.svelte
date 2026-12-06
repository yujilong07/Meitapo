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
    border-radius: 50%;
    background: var(--tertiary);
    transition: background-color var(--t) var(--ease);
  }

  .ready {
    background: var(--green);
  }

  .loading,
  .measuring,
  .installing,
  .detecting {
    background: var(--accent);
    animation: live 1.6s ease-out infinite;
  }

  .error,
  .offline {
    background: var(--red);
  }
</style>
