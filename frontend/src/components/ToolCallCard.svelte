<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import FileText from "@lucide/svelte/icons/file-text";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Search from "@lucide/svelte/icons/search";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import X from "@lucide/svelte/icons/x";
  import { t, toolText } from "../lib/i18n";
  import { decide, notify, undoChange } from "../lib/store.svelte";
  import type { ToolCall } from "../lib/types";

  let { call }: { call: ToolCall } = $props();
  let open = $state(false);
  let busy = $state(false);

  const icons = { list_dir: FolderOpen, read_file: FileText, search_files: Search, write_file: Pencil, edit_file: Pencil };
  const Icon = $derived(icons[call.name as keyof typeof icons] ?? FileText);

  const subject = $derived.by(() => {
    try {
      const args = JSON.parse(call.arguments || "{}");
      return args.path ? (args.text ? `"${args.text}" · ${args.path}` : args.path) : "";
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
  <button class="head" onclick={() => (open = !open)} disabled={!!call.change}>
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
      {:else if !call.change}<span class="chevron" class:open><ChevronRight size={14} /></span>{/if}
    </span>
  </button>

  {#if call.change}
    <pre class="diff">{#each diffLines as line}<span class={line.kind}>{line.text}
</span>{/each}</pre>
    <div class="actions">
      {#if call.status === "awaiting"}
        <span class="ask">{t("tool.awaiting")}</span>
        <button class="btn ghost small" disabled={busy} onclick={() => act(() => decide(call.id, false))}>
          <X size={14} /> {t("tool.reject")}
        </button>
        <button class="btn primary small" disabled={busy} onclick={() => act(() => decide(call.id, true))}>
          <Check size={14} /> {t("tool.approve")}
        </button>
      {:else if call.change.status === "applied"}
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
  {:else if open && call.output}
    <pre class="output">{call.output}</pre>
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

  :global(.btn.small) {
    padding: 6px 12px;
    font-size: 13px;
    border-radius: 9px;
  }
</style>
