<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import FolderTree from "@lucide/svelte/icons/folder-tree";
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import FileSearch from "@lucide/svelte/icons/file-search";
  import FileText from "@lucide/svelte/icons/file-text";
  import FolderLock from "@lucide/svelte/icons/folder-lock";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import Globe from "@lucide/svelte/icons/globe";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Pencil from "@lucide/svelte/icons/pencil";
  import Plug from "@lucide/svelte/icons/plug";
  import Play from "@lucide/svelte/icons/play";
  import Newspaper from "@lucide/svelte/icons/newspaper";
  import Search from "@lucide/svelte/icons/search";
  import SquareTerminal from "@lucide/svelte/icons/square-terminal";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import X from "@lucide/svelte/icons/x";
  import { t, tf, toolText } from "../lib/i18n";
  import { decide, notify, undoChange } from "../lib/store.svelte";
  import type { ToolCall } from "../lib/types";

  let { call }: { call: ToolCall } = $props();
  let open = $state(false);
  let busy = $state(false);

  const icons = {
    list_dir: FolderOpen,
    project_outline: FolderTree,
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
  // A tool of an MCP server the user added (agent/mcp.py): mcp__SERVER__TOOL.
  const isMcp = $derived(call.name.startsWith("mcp__"));
  const Icon = $derived(isMcp ? Plug : (icons[call.name as keyof typeof icons] ?? FileText));
  const mcpArgs = $derived.by(() => {
    try {
      return JSON.stringify(JSON.parse(call.arguments || "{}"), null, 2);
    } catch {
      return call.arguments;
    }
  });
  const awaiting = $derived(call.status === "awaiting");
  // An access request is shown while it waits; afterwards the card is about the action itself.
  const askingAccess = $derived(awaiting && call.access?.status === "pending");

  const subject = $derived.by(() => {
    if (isMcp) return call.mcp ? `${call.mcp.server} · ${call.mcp.tool}` : call.name.slice(5).replace("__", " · ");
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
  // "Always allow" keeps these rules (agent/permissions.py); none for a command no rule may allow.
  const suggest = $derived(call.command?.suggest ?? []);
  const scopeText = (folder: string | undefined) =>
    folder ? tf("tool.rule.here", { folder }) : t("tool.rule.everywhere");

  async function act(action: () => Promise<void>) {
    busy = true;
    try {
      await action();
    } catch (error) {
      notify(error);
    } finally {
      busy = false;
    }
  }
</script>

<div class="call status-{call.status}">
  <button class="head" onclick={() => (open = !open)} disabled={!expandable}>
    <span class="icon"><Icon size={13} /></span>
    <span class="what">{isMcp ? t("tool.mcp") : toolText(call.name)}</span>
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

  {#if call.mcp && mcpArgs && mcpArgs !== "{}"}
    <pre class="command">{mcpArgs}</pre>
  {/if}

  {#if call.change}
    <pre class="diff">{#each diffLines as line}<span class={line.kind}>{line.text}
</span>{/each}</pre>
  {/if}

  {#if expandable && open}
    <pre class="output">{call.output}</pre>
  {/if}

  {#if awaiting && !askingAccess && suggest.length}
    <div class="offer">
      <span>{t("tool.rule.offer")}</span>
      {#each suggest as rule, i (`${i}`)}
        <span class="offered"><code>{rule}</code> <span class="scope">{scopeText(call.command?.scopes?.[i])}</span></span>
      {/each}
    </div>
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
      {#if call.mcp}
        <button class="btn ghost small" title={t("tool.mcp.always.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "rule"))}>
          {t("tool.mcp.always")}
        </button>
      {/if}
      {#if suggest.length}
        <button class="btn ghost small" title={t("tool.rule.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "rule"))}>
          {t("tool.rule.always")}
        </button>
      {/if}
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
      {:else if call.command.status === "rejected" && call.command.rules?.length}
        <span class="label"><X size={14} /> {t("tool.rule.denied")} <code>{call.command.rules[0]}</code></span>
      {:else if call.command.status === "rejected"}
        <span class="label"><X size={14} /> {t("tool.command.rejected")}</span>
      {:else}
        <span class="label" class:ok={call.command.exit_code === 0} class:warn={call.command.exit_code !== 0}>
          {t("tool.command.exit")}: {call.command.exit_code}
        </span>
      {/if}
      {#if call.command.status !== "rejected" && call.command.rules?.length}
        <span class="by-rule">{t("tool.rule.allowed")} {#each call.command.rules as rule (rule)}<code>{rule}</code>{/each}</span>
      {/if}
    </div>
  {:else if call.mcp && call.mcp.status !== "pending"}
    <div class="actions">
      {#if call.mcp.status === "running"}
        <span class="label"><LoaderCircle class="spin" size={14} /> {t("tool.command.running")}</span>
      {:else if call.mcp.status === "rejected"}
        <span class="label"><X size={14} /> {t("tool.command.rejected")}</span>
      {:else if call.mcp.status === "error"}
        <span class="label warn"><CircleAlert size={14} /> {t("tool.mcp.failed")}</span>
      {:else}
        <span class="label ok"><Check size={14} /> {t("tool.mcp.done")}</span>
      {/if}
      {#if call.mcp.allowed}<span class="by-rule">{t("tool.mcp.allowed")}</span>{/if}
    </div>
  {:else if call.access?.status === "denied"}
    <div class="actions"><span class="label"><X size={14} /> {t("tool.access.denied")}</span></div>
  {:else if call.access?.status === "always"}
    <div class="actions"><span class="label ok"><Check size={14} /> {t("tool.access.granted_always")}</span></div>
  {/if}
</div>

<style>
  .call {
    margin: 10px 0;
    border: 1px solid var(--rule);
    background: var(--panel);
    animation: rise var(--t) var(--ease) both;
    transition: border-color var(--t) var(--ease);
  }

  .call.status-awaiting {
    border-color: var(--acid);
    box-shadow: inset 2px 0 0 var(--acid);
  }

  .call.status-error {
    border-color: color-mix(in srgb, var(--red) 55%, var(--rule));
  }

  .head {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 7px 12px;
    text-align: left;
    font-size: 12px;
    transition: background var(--t-fast) var(--ease);
  }

  .head:not(:disabled):hover {
    background: var(--hover);
  }

  .head:disabled {
    cursor: default;
  }

  .icon {
    display: inline-flex;
    color: var(--dim);
  }

  .status-running .icon,
  .status-awaiting .icon {
    color: var(--acid-text);
  }

  .what {
    color: var(--text);
    white-space: nowrap;
  }

  .subject {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--dim);
  }

  .counts {
    display: inline-flex;
    gap: 8px;
  }

  .counts em {
    font-style: normal;
    color: var(--dim);
  }

  .add {
    color: var(--acid-text);
  }

  .del {
    color: var(--red);
  }

  .state {
    display: inline-flex;
    color: var(--faint);
  }

  .status-running .state {
    color: var(--acid-text);
  }

  .status-error .state {
    color: var(--red);
  }

  .chevron {
    display: inline-flex;
    transition: transform var(--t) var(--ease);
  }

  .chevron.open {
    transform: rotate(90deg);
  }

  .access {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 12px;
    border-top: 1px solid var(--rule);
    font-family: var(--font);
    font-size: 13.5px;
    color: var(--dim);
  }

  .access code {
    font-family: var(--mono);
    font-size: 12px;
    color: var(--bright);
  }

  pre {
    margin: 0;
    padding: 10px 12px;
    max-height: 320px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.6;
    background: var(--void);
    border-top: 1px solid var(--rule);
    white-space: pre;
    animation: fade var(--t) var(--ease) both;
  }

  .command {
    white-space: pre-wrap;
    color: var(--bright);
  }

  .prompt {
    color: var(--faint);
  }

  .output {
    white-space: pre-wrap;
    color: var(--dim);
  }

  .diff span {
    display: block;
    padding: 0 12px;
    margin: 0 -12px;
    color: var(--dim);
  }

  .diff .add {
    color: var(--text);
    background: color-mix(in srgb, var(--acid) 7%, transparent);
    box-shadow: inset 1px 0 0 var(--acid);
  }

  .diff .del {
    color: var(--dim);
    background: color-mix(in srgb, var(--red) 7%, transparent);
    box-shadow: inset 1px 0 0 var(--red);
  }

  .diff .hunk {
    color: var(--faint);
  }

  .actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: 10px;
    padding: 8px 10px 8px 12px;
    border-top: 1px solid var(--rule);
    font-size: 12px;
  }

  .ask {
    margin-right: auto;
    font-size: 10.5px;
    letter-spacing: 0.16em;
    text-transform: uppercase;
    color: var(--acid-text);
  }

  .label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    margin-right: auto;
    color: var(--faint);
  }

  .label.ok {
    color: var(--acid-text);
  }

  .label.warn {
    color: var(--amber);
  }

  .actions code {
    margin-left: 6px;
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--bright);
  }

  .by-rule {
    color: var(--faint);
  }

  .offer {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 8px;
    padding: 7px 12px;
    border-top: 1px solid var(--rule);
    font-size: 12px;
    color: var(--dim);
  }

  .offer code {
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--bright);
  }

  .offer .scope {
    color: var(--faint);
  }
</style>
