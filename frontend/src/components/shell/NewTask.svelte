<!-- A new task, in a sheet: what to do, in which project (or none), with reasoning or not.
     While the model works on something else, the task joins the queue and the sheet says so. -->
<script lang="ts">
  import Brain from "@lucide/svelte/icons/brain";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Folder from "@lucide/svelte/icons/folder";
  import { t, tf } from "../../lib/i18n";
  import { listed, placeOfKey, placeProject, startTask } from "../../lib/nav.svelte";
  import { app, notify, setThinking, splitProject } from "../../lib/store.svelte";
  import Sheet from "../ui/Sheet.svelte";

  // `text`: the request again, when the sheet repeats an earlier one (the work pane's menu).
  let { onclose, text: repeat = "" }: { onclose: () => void; text?: string } = $props();

  // svelte-ignore state_referenced_locally
  let text = $state(repeat);
  // svelte-ignore state_referenced_locally
  let where = $state(placeProject()?.id ?? placeOfKey(app.sel)?.id ?? "");
  let busy = $state(false);
  let split = $state(false); // in a project: the request becomes features, none started

  const ready = $derived(app.runtime?.phase === "ready");
  const thinking = $derived(app.settings?.thinking ?? false);
  const running = $derived(listed().find((item) => item.group === "work" || item.group === "wait") ?? null);

  async function begin(event?: Event) {
    event?.preventDefault();
    const value = text.trim();
    if (!value || !ready || busy) return;
    busy = true;
    try {
      if (split && where) await splitProject(where, value);
      else await startTask(value, where || null);
      onclose();
    } catch (error) {
      notify(error);
    } finally {
      busy = false;
    }
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) begin(event);
  }
</script>

<Sheet title={t("task.new.title")} text={t("task.new.text")} {onclose}>
  <form onsubmit={begin}>
    <textarea class="inp request" rows="4" bind:value={text} placeholder={t("task.new.hint")} onkeydown={keydown} aria-label={t("task.new.title")}></textarea>
    <div class="footer">
      <span class="popup">
        <Folder size={14} />
        <select bind:value={where} aria-label={t("task.new.where")}>
          {#each app.projects as project (project.id)}<option value={project.id}>{project.name}</option>{/each}
          <option value="">{t("place.loose")}</option>
        </select>
        <ChevronDown size={12} />
      </span>
      <button type="button" class="pill" class:on={thinking} title={t("settings.thinking.desc")} onclick={() => setThinking(!thinking).catch(notify)}>
        <Brain size={14} />{t("composer.thinking")}
      </button>
      {#if where}
        <button type="button" class="pill" class:on={split} aria-pressed={split} title={t("task.new.split.hint")} onclick={() => (split = !split)}>
          {t("task.new.split")}
        </button>
      {/if}
    </div>
    {#if split && where}
      <p class="note">{t("task.new.split.hint")}</p>
    {/if}
    {#if running}
      <p class="note">{tf("task.new.busy", { title: running.title })}</p>
    {:else if !ready}
      <p class="note">{t("review.form.notready")}</p>
    {/if}
    <div class="footer">
      <span class="faint keys">Ctrl Enter</span>
      <span class="sp"></span>
      <button type="button" class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button type="submit" class="btn primary" disabled={!text.trim() || !ready || busy}>
        {split && where ? t("task.new.split.go") : running ? t("task.new.queue") : t("task.new.start")}
      </button>
    </div>
  </form>
</Sheet>

<style>
  .request {
    margin-top: 14px;
    font-size: 14px;
  }

  .popup {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 28px;
    padding: 0 10px;
    border-radius: var(--r-s);
    background: var(--fill);
    color: var(--secondary);
    font-size: 12.5px;
  }

  .popup:hover {
    background: var(--fill-2);
  }

  select {
    border: 0;
    border-radius: 0;
    background: none;
    outline: 0;
    appearance: none;
    -webkit-appearance: none;
    padding-right: 2px;
    color: var(--label);
  }

  option {
    background: var(--card);
    color: var(--label);
  }

  .pill {
    display: flex;
    align-items: center;
    gap: 5px;
    height: 28px;
    padding: 0 10px;
    border-radius: 14px;
    background: var(--fill);
    color: var(--secondary);
    font-size: 12px;
    transition:
      background-color var(--t),
      color var(--t);
  }

  .pill:hover {
    background: var(--fill-2);
  }

  .pill.on {
    background: var(--accent-soft);
    color: var(--accent);
  }

  .keys {
    font-size: 11.5px;
  }
</style>
