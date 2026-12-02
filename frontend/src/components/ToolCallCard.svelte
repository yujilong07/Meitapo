<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import FileSearch from "@lucide/svelte/icons/file-search";
  import FileText from "@lucide/svelte/icons/file-text";
  import FolderLock from "@lucide/svelte/icons/folder-lock";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import Globe from "@lucide/svelte/icons/globe";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Play from "@lucide/svelte/icons/play";
  import Newspaper from "@lucide/svelte/icons/newspaper";
  import Search from "@lucide/svelte/icons/search";
  import SquareTerminal from "@lucide/svelte/icons/square-terminal";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import X from "@lucide/svelte/icons/x";
  import { t, toolText } from "../lib/i18n";
  import { decide, notify, undoChange } from "../lib/store.svelte";
  import type { ToolCall } from "../lib/types";

  let { call }: { call: ToolCall } = $props();
  let open = $state(false);
  let busy = $state(false);

  const icons = {
    list_dir: FolderOpen,
    read_file: FileText,
    find_files: FileSearch,
    search_files: Search,
    write_file: Pencil,
    edit_file: Pencil,
    run_command: SquareTerminal,
    trial_run: Play,
    web_search: Globe,
    read_page: Newspaper,
  };
  const Icon = $derived(icons[call.name as keyof typeof icons] ?? FileText);
  const awaiting = $derived(call.status === "awaiting");
  // An access request is shown while it waits; afterwards the card is about the action itself.
  const askingAccess = $derived(awaiting && call.access?.status === "pending");

  const subject = $derived.by(() => {
    try {
      const args = JSON.parse(call.arguments || "{}");
      if (args.command) return "";
      if (args.query) return `"${args.query}"`;
      if (args.url) return args.start ? `${args.url} · ${args.start}+` : args.url;
      if (args.pattern) return `${args.pattern} · ${args.path ?? ""}`;
      if (args.text) return `"${args.text}" · ${args.path ?? ""}`;
      return args.path ?? "";
    } catch {
      return "";
    }
  });

  const diffLines = $derived(
    (call.change?.diff ?? "")
      .split("\n")
      .filter((line) => line && !line.startsWith("---") && !line.startsWith("+++"))
      .map((line) => ({
        text: line,
        kind: line.startsWith("@@") ? "hunk" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "ctx",
      })),
  );

  const expandable = $derived(!call.change && !call.command && !!call.output);

  async function act(action: () => Promise<void>) {
    busy = true;
    try {
      await action();
    } catch (error) {
      notify((error as Error).message ?? String(error));
    } finally {
      busy = false;
    }
  }
</script>

<div class="call status-{call.status}">
  <button class="head" onclick={() => (open = !open)} disabled={!expandable}>
    <span class="icon"><Icon size={14} /></span>
    <span class="what">{toolText(call.name)}</span>
    <span class="subject">{subject}</span>
    {#if call.change}
      <span class="counts">
        {#if call.change.new_file}<em>{t("tool.new_file")}</em>{/if}
        <span class="add">+{call.change.added}</span>
        <span class="del">−{call.change.removed}</span>
      </span>
    {/if}
    <span class="state">
      {#if call.status === "running"}<LoaderCircle class="spin" size={14} />
      {:else if call.status === "error"}<CircleAlert size={14} />
      {:else if expandable}<span class="chevron" class:open><ChevronRight size={14} /></span>{/if}
    </span>
  </button>

  {#if call.access && (askingAccess || call.access.status === "denied" || call.access.status === "always")}
    <div class="access">
      <FolderLock size={16} />
      <span>{t("tool.access")} <code>{call.access.folder}</code></span>
    </div>
  {/if}

  {#if call.command}
    <pre class="command"><span class="prompt">{call.command.cwd} $</span> {call.command.command}</pre>
    {#if call.command.output}
      <pre class="output">{call.command.output}</pre>
    {/if}
  {/if}

  {#if call.change}
    <pre class="diff">{#each diffLines as line}<span class={line.kind}>{line.text}
</span>{/each}</pre>
  {/if}

  {#if expandable && open}
    <pre class="output">{call.output}</pre>
  {/if}

  {#if askingAccess}
    <div class="actions">
      <span class="ask">{t("tool.awaiting")}</span>
      <button class="btn ghost small" disabled={busy} onclick={() => act(() => decide(call.id, "reject"))}>
        <X size={14} /> {t("tool.access.deny")}
      </button>
      <button class="btn ghost small" disabled={busy} onclick={() => act(() => decide(call.id, "approve"))}>
        {t("tool.access.once")}
      </button>
      {#if call.access?.allow_always}
        <button class="btn primary small" disabled={busy} onclick={() => act(() => decide(call.id, "always"))}>
          <Check size={14} /> {t("tool.access.always")}
        </button>
      {/if}
    </div>
  {:else if awaiting}
    <div class="actions">
      <span class="ask">{t("tool.awaiting")}</span>
      <button class="btn ghost small" disabled={busy} onclick={() => act(() => decide(call.id, "reject"))}>
        <X size={14} /> {t("tool.reject")}
      </button>
      <button class="btn ghost small" title={t("tool.allow_all.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "always"))}>
        {t("tool.allow_all")}
      </button>
      <button class="btn primary small" disabled={busy} onclick={() => act(() => decide(call.id, "approve"))}>
        {#if call.command}<Play size={14} /> {t("tool.run")}{:else}<Check size={14} /> {t("tool.approve")}{/if}
      </button>
    </div>
  {:else if call.change && call.change.status !== "pending"}
    <div class="actions">
      {#if call.change.status === "applied"}
        <span class="label ok"><Check size={14} /> {t("tool.applied")}</span>
        <button class="btn ghost small" disabled={busy} onclick={() => act(() => undoChange(call.change!.id))}>
          <Undo2 size={14} /> {t("tool.undo")}
        </button>
      {:else if call.change.status === "undone"}
        <span class="label"><Undo2 size={14} /> {t("tool.undone")}</span>
      {:else}
        <span class="label"><X size={14} /> {t("tool.rejected")}</span>
      {/if}
    </div>
  {:else if call.command && call.command.status !== "pending"}
    <div class="actions">
      {#if call.command.status === "running"}
        <span class="label"><LoaderCircle class="spin" size={14} /> {t("tool.command.running")}</span>
      {:else if call.command.status === "timeout"}
        <span class="label warn"><CircleAlert size={14} /> {t("tool.command.timeout")}</span>
      {:else if call.command.status === "rejected"}
        <span class="label"><X size={14} /> {t("tool.command.rejected")}</span>
      {:else}
        <span class="label" class:ok={call.command.exit_code === 0} class:warn={call.command.exit_code !== 0}>
          {t("tool.command.exit")}: {call.command.exit_code}
        </span>
      {/if}
    </div>
  {:else if call.access?.status === "denied"}
    <div class="actions"><span class="label"><X size={14} /> {t("tool.access.denied")}</span></div>
  {:else if call.access?.status === "always"}
    <div class="actions"><span class="label ok"><Check size={14} /> {t("tool.access.granted_always")}</span></div>
  {/if}
</div>

<style>
  .call {
    margin: 8px 0;
    border: 1px solid var(--border-soft);
    border-radius: var(--radius);
    background: var(--surface);
    overflow: hidden;
  }

  .call.status-awaiting {
    border-color: color-mix(in srgb, var(--warn) 55%, var(--border));
  }

  .call.status-error {
    border-color: color-mix(in srgb, var(--err) 45%, var(--border));
  }

  .head {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 7px 12px;
    text-align: left;
    font-size: 13px;
  }

  .head:disabled {
    cursor: default;
  }

  .icon {
    display: inline-flex;
    color: var(--accent-text);
  }

  .what {
    font-weight: 600;
    white-space: nowrap;
  }

  .subject {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-family: var(--mono);
    font-size: 12px;
    color: var(--muted);
  }

  .counts {
    display: inline-flex;
    gap: 6px;
    font-family: var(--mono);
    font-size: 12px;
  }

  .counts em {
    font-style: normal;
    color: var(--muted);
    font-family: var(--font);
  }

  .add {
    color: var(--ok);
  }

  .del {
    color: var(--err);
  }

  .state {
    display: inline-flex;
    color: var(--faint);
  }

  .status-error .state {
    color: var(--err);
  }

  .chevron {
    display: inline-flex;
    transition: transform 0.15s;
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .access {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 12px;
    border-top: 1px solid var(--border-soft);
    font-size: 13.5px;
    color: var(--muted);
  }

  .access code {
    font-family: var(--mono);
    font-size: 12.5px;
    color: var(--text);
  }

  pre {
    margin: 0;
    padding: 10px 12px;
    max-height: 320px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12.5px;
    line-height: 1.55;
    background: var(--code-bg);
    border-top: 1px solid var(--border-soft);
    white-space: pre;
  }

  .command {
    white-space: pre-wrap;
  }

  .prompt {
    color: var(--faint);
  }

  .output {
    white-space: pre-wrap;
    color: var(--muted);
  }

  .diff span {
    display: block;
    padding: 0 6px;
    margin: 0 -6px;
  }

  .diff .add {
    background: color-mix(in srgb, var(--ok) 13%, transparent);
  }

  .diff .del {
    background: color-mix(in srgb, var(--err) 12%, transparent);
  }

  .diff .hunk {
    color: var(--accent-text);
    opacity: 0.8;
  }

  .actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 8px;
    padding: 8px 10px;
    border-top: 1px solid var(--border-soft);
    font-size: 13px;
  }

  .ask {
    margin-right: auto;
    color: var(--warn);
    font-weight: 600;
  }

  .label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    margin-right: auto;
    color: var(--faint);
  }

  .label.ok {
    color: var(--ok);
  }

  .label.warn {
    color: var(--warn);
  }

  :global(.btn.small) {
    padding: 6px 12px;
    font-size: 13px;
    border-radius: 9px;
  }
</style>
