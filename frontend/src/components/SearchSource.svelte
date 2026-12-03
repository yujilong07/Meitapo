<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import Globe from "@lucide/svelte/icons/globe";
  import KeyRound from "@lucide/svelte/icons/key-round";
  import X from "@lucide/svelte/icons/x";
  import { t } from "../lib/i18n";
  import { app, notify, setSearchKey } from "../lib/store.svelte";

  // The key itself never comes back from the core: only whether one is set.
  const keySet = $derived(app.settings?.search_key_set ?? false);
  let editing = $state(false);
  let key = $state("");

  async function save(value: string) {
    try {
      await setSearchKey(value);
      editing = false;
      key = "";
    } catch (error) {
      notify((error as Error).message ?? String(error));
    }
  }
</script>

<section>
  <div class="title">
    <span>{t("search.title")}</span>
    {#if keySet}
      <button class="icon-btn" title={t("search.key.remove")} onclick={() => save("")}><X size={14} /></button>
    {:else}
      <button class="icon-btn" title={t("search.key.add")} onclick={() => (editing = !editing)}>
        <KeyRound size={14} />
      </button>
    {/if}
  </div>
  <div class="source" title={keySet ? t("search.brave.hint") : t("search.free.hint")}>
    <Globe size={14} />
    <span>{keySet ? t("search.brave") : t("search.free")}</span>
  </div>
  {#if editing && !keySet}
    <form
      onsubmit={(event) => {
        event.preventDefault();
        if (key.trim()) save(key);
      }}
    >
      <input type="password" autocomplete="off" placeholder={t("search.key.placeholder")} bind:value={key} />
      <button class="icon-btn" type="submit" title={t("search.key.save")} disabled={!key.trim()}><Check size={14} /></button>
    </form>
    <p class="hint">{t("search.key.hint")}</p>
  {/if}
</section>

<style>
  section {
    padding: 10px 0 8px;
    border-top: 1px solid var(--rule);
  }

  .title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 10px 4px 18px;
    font-size: 10.5px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--faint);
  }

  .source {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 2px 18px;
    color: var(--dim);
  }

  form {
    display: flex;
    gap: 4px;
    padding: 4px 10px 0 18px;
  }

  input {
    flex: 1;
    min-width: 0;
    padding: 4px 8px;
    border: 1px solid var(--rule-2);
    background: var(--void);
    color: var(--text);
    outline: none;
    transition: border-color var(--t-fast) var(--ease);
  }

  input:focus {
    border-color: var(--acid);
  }

  .hint {
    margin: 4px 10px 0 18px;
    font-size: 11px;
    color: var(--faint);
  }
</style>
