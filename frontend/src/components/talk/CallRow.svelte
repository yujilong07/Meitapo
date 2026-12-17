<!-- A tool call as a row of the timeline: what the model did, to what, how it ended, who
     allowed it, and its output. While it waits for the user, the same row is the request,
     with the change or the command in full and the buttons; afterwards it is the record. -->
<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import ClipboardCheck from "@lucide/svelte/icons/clipboard-check";
  import FilePen from "@lucide/svelte/icons/file-pen";
  import FilePlus from "@lucide/svelte/icons/file-plus";
  import FileSearch from "@lucide/svelte/icons/file-search";
  import FileText from "@lucide/svelte/icons/file-text";
  import FolderOpen from "@lucide/svelte/icons/folder-open";
  import FolderTree from "@lucide/svelte/icons/folder-tree";
  import Globe from "@lucide/svelte/icons/globe";
  import KeyRound from "@lucide/svelte/icons/key-round";
  import Link from "@lucide/svelte/icons/link";
  import ListChecks from "@lucide/svelte/icons/list-checks";
  import Play from "@lucide/svelte/icons/play";
  import Plug from "@lucide/svelte/icons/plug";
  import Search from "@lucide/svelte/icons/search";
  import Shield from "@lucide/svelte/icons/shield";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import ShieldCheck from "@lucide/svelte/icons/shield-check";
  import ShieldOff from "@lucide/svelte/icons/shield-off";
  import SquareTerminal from "@lucide/svelte/icons/square-terminal";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import Webhook from "@lucide/svelte/icons/webhook";
  import type { Component } from "svelte";
  import { lang, t, tf, tn, toolText, tx } from "../../lib/i18n";
  import { hunks } from "../../lib/format";
  import { app, decide, editContract, notify, undoChange } from "../../lib/store.svelte";
  import type { ToolCall } from "../../lib/types";
  import Out from "./Out.svelte";
  import Row from "./Row.svelte";

  let { call }: { call: ToolCall } = $props();
  let busy = $state(false);

  const icons: Record<string, Component> = {
    list_dir: FolderOpen,
    project_outline: FolderTree,
    read_file: FileText,
    find_files: FileSearch,
    search_files: Search,
    write_file: FilePlus,
    edit_file: FilePen,
    run_command: SquareTerminal,
    trial_run: Play,
    web_search: Globe,
    read_page: Link,
    update_plan: ListChecks,
    task_contract: ClipboardCheck,
    hook: Webhook,
  };

  // A tool of an MCP server the user added (agent/mcp.py): mcp__SERVER__TOOL.
  const mcp = $derived(call.name.startsWith("mcp__"));
  const tool = $derived(mcp ? "mcp" : call.name);
  const args = $derived.by((): Record<string, unknown> => {
    try {
      const parsed = JSON.parse(call.arguments || "{}");
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  });
  const str = (v: unknown) => (typeof v === "string" ? v : "");

  const awaiting = $derived(call.status === "awaiting");
  const asksAccess = $derived(awaiting && call.access?.status === "pending");
  const denied = $derived(call.access?.status === "denied");

  // what the model did, in the tense of where it is
  const phase = $derived(
    asksAccess || awaiting
      ? "ask"
      : call.status === "running"
        ? "run"
        : call.command?.status === "stopped" || call.command?.status === "interrupted"
          ? "stopped"
          : call.status === "rejected"
            ? "no"
            : call.status === "error" && !call.command
              ? "fail"
              : "done",
  );
  const verb = $derived.by(() => {
    if (asksAccess) return t("act.access.ask");
    if (denied) return t("act.access.no");
    const key = (p: string) => `act.${tool}.${p}`;
    const word = (p: string) => (tx(key(p)) !== key(p) ? tx(key(p)) : null);
    if (call.change?.new_file && phase !== "run") return word(`new.${phase}`) ?? word(phase) ?? toolText(call.name);
    return word(phase) ?? word("done") ?? toolText(call.name);
  });

  const target = $derived.by(() => {
    if (asksAccess || denied) return call.access?.folder ?? "";
    if (mcp) return call.mcp ? `${call.mcp.server} · ${call.mcp.tool}` : call.name.slice(5).replace("__", " · ");
    if (call.command) return awaiting ? "" : call.command.command; // asked: shown whole below, with its folder
    if (call.change) return call.change.path;
    if (call.web) return call.web.target;
    const text = str(args.text) || str(args.pattern);
    if (text) return `${text} · ${str(args.path) || "~"}`;
    return str(args.path) || str(args.query) || str(args.url) || str(args.command);
  });

  const seconds = (s: number | null | undefined) =>
    s == null ? "" : tf("act.seconds", { s: s.toLocaleString(lang, { maximumFractionDigits: 1 }) });

  const counts = $derived(call.counts ?? {});

  // The task's contract (agent/contract.py): its items, and whether a change was asked.
  const contract = $derived.by((): string[] | null => {
    if (call.name !== "task_contract" || call.status !== "done") return null;
    try {
      const items = JSON.parse(call.detail?.done_when ?? "[]");
      return Array.isArray(items) ? items.map(String) : [];
    } catch {
      return [];
    }
  });
  // It may be changed while its task works, or waits for the user's approval (the review
  // judges it at the end; the core refuses once the task is over).
  // Only the latest task's contract: an earlier task's is a record.
  const latestTask = $derived.by(() => {
    const messages = app.current?.messages ?? [];
    const since = messages.findLastIndex((m) => m.role === "user");
    return messages.slice(since + 1).some((m) => m.tool_calls.some((c) => c.id === call.id));
  });
  const contractOpen = $derived(
    !!contract &&
      latestTask &&
      app.tasks.some((task) => task.chat_id === app.current?.id && ["running", "checking", "waiting"].includes(task.stage)),
  );
  let editing = $state(false);
  let draft = $state("");
  let draftChanges = $state(true);
  function startEdit() {
    draft = (contract ?? []).join("\n");
    draftChanges = call.detail?.changes !== "no";
    editing = true;
  }
  const draftItems = $derived(draft.split("\n").map((line) => line.trim()).filter(Boolean));
  async function saveEdit() {
    await act(() => editContract(call.id, draftChanges, draftItems));
    editing = false;
  }
  const result = $derived.by((): string => {
    if (asksAccess) return "";
    if (denied) return t("act.no.you");
    if (call.detail?.stopped_by === "slept") return t("act.stopped.slept");
    const c = call.command;
    if (c?.status === "stopped") return [t("act.stopped"), seconds(c.seconds)].filter(Boolean).join(" · ");
    if (c?.status === "interrupted") return t("act.interrupted");
    if (c?.status === "rejected") return c.rules.length ? t("act.no.rule") : t("act.no.you");
    if (call.status === "rejected") return t("act.no.you");
    if (call.status === "running" || awaiting) return "";
    if (c && call.name === "trial_run") return [t(c.exit_code === 0 ? "act.trial.ok" : "act.trial.bad"), seconds(c.seconds)].filter(Boolean).join(" · ");
    if (c?.status === "timeout") return t("act.timeout");
    if (c && call.name === "hook" && call.detail?.skipped) return tx(`act.hook.skipped.${call.detail.skipped}`);
    if (c && call.name === "hook") return [t(c.exit_code === 0 ? "act.hook.ok" : "act.hook.bad"), seconds(c.seconds)].filter(Boolean).join(" · ");
    if (c) return [tf("act.exit", { code: String(c.exit_code ?? "?") }), seconds(c.seconds)].filter(Boolean).join(" · ");
    if (call.change) return "";
    if (call.status === "error") return t("act.failed");
    if (call.name === "read_file" && counts.lines != null) {
      const whole = (counts.from ?? 1) <= 1 && (counts.to ?? counts.lines) >= counts.lines;
      return whole ? tn("act.lines", counts.lines) : tf("act.lines.part", { from: String(counts.from), to: String(counts.to), of: String(counts.lines) });
    }
    if (call.name === "list_dir" && counts.entries != null) return counts.entries ? tn("act.entries", counts.entries) : t("act.empty");
    if (call.name === "find_files" && counts.found != null) return counts.found ? tn("act.files", counts.found) + (counts.more ? "+" : "") : t("act.nothing");
    if (call.name === "search_files" && counts.found != null)
      return counts.found ? `${tn("act.matches", counts.found)}${counts.more ? "+" : ""} ${tn("act.in_files", counts.files ?? 1)}` : t("act.nothing");
    if (mcp) return t("act.mcp.result");
    if (contract) return call.detail?.changes === "no" ? t("act.contract.question") : tn("act.contract.items", contract.length);
    return "";
  });

  const tone = $derived.by(() => {
    if (awaiting) return "wait" as const;
    if (call.status === "running") return "run" as const;
    if (call.status === "rejected" || call.status === "error") return "bad" as const;
    if (call.command?.status === "timeout" || (call.command && call.command.exit_code !== 0 && call.command.status === "done")) return "bad" as const;
    return "" as const;
  });

  // what the row shows under it
  const output = $derived.by((): { text: string; end?: boolean; kind?: "diff"; path?: string } | null => {
    if (asksAccess) return null;
    if (call.change) {
      return { text: hunks(call.change.diff), kind: "diff", path: call.change.path };
    }
    if (call.command) return { text: call.command.output, end: true };
    if (call.status === "rejected") return null;
    const lines = call.output.split("\n");
    if (call.status === "error") return { text: call.output };
    if (call.name === "read_file") return { text: lines.slice(1).filter((l) => !l.startsWith("[more: ")).join("\n") };
    if (call.name === "list_dir") return { text: lines.slice(1).join("\n") };
    if ((call.name === "find_files" || call.name === "search_files") && !counts.found) return null;
    if (call.name === "update_plan" || contract) return null;
    return { text: call.output };
  });

  // Anything under the line: output, arguments, or who allowed it (the brief view folds it).
  const more = $derived(
    awaiting || !!output || !!contract?.length || !!call.command || !!call.access || !!call.approved || !!call.mcp?.allowed || (mcp && Object.keys(args).length > 0),
  );
  const mcpArgs = $derived(mcp && Object.keys(args).length ? JSON.stringify(args, null, 2) : "");
  const suggest = $derived(call.command?.suggest ?? []);
  const scope = (folder: string | undefined) => (folder ? tf("tool.rule.here", { folder }) : t("tool.rule.everywhere"));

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

<Row {tone} icon={asksAccess || denied ? KeyRound : mcp ? Plug : (icons[call.name] ?? FileText)} {verb} {target} {result} {more}>
  {#snippet tail()}
    {#if call.change && call.status !== "rejected"}
      {#if call.change.status === "undone"}<span>{t("act.undone")}</span>{/if}
      <span class="plus">+{call.change.added}</span>{#if call.change.removed}<span class="minus">−{call.change.removed}</span>{/if}
    {/if}
  {/snippet}

  <!-- who let it happen -->
  {#if !awaiting}
    <div class="aside">
      {#if call.name === "hook"}
        <span class="ok"><Shield size={11} />{tx(`act.by.hook.${call.detail?.event}`)}</span>
        {#if call.detail?.match}<code>{call.detail.match}</code>{/if}
      {/if}
      {#if call.access && call.access.status !== "pending" && !denied}
        <span class="ok"><KeyRound size={11} />{tf(`act.access.${call.access.status}`, { folder: call.access.folder })}</span>
      {/if}
      {#if call.command?.status === "rejected" && call.command.rules.length}
        <span class="no"><Shield size={11} />{t("act.by.rule.no")}</span><code>{call.command.rules[0]}</code>
      {:else if call.command?.rules.length}
        <span class="ok"><Shield size={11} />{t(call.approved === "always" ? "act.by.rule.kept" : "act.by.rule")}</span>
        {#each call.command.rules as rule (rule)}<code>{rule}</code>{/each}
      {:else if call.mcp?.allowed && !call.approved}
        <span class="ok"><Shield size={11} />{t("act.by.tool")}</span>
      {:else if call.approved && call.approved !== "always"}
        <span class="ok"><Check size={11} />{t(`act.by.${call.approved}`)}</span>
      {:else if call.approved === "always" && mcp}
        <span class="ok"><Shield size={11} />{t("act.by.tool.kept")}</span>
      {/if}
      {#if call.command?.risks.length || call.change?.risks.length}
        {@const risks = call.command?.risks ?? call.change?.risks ?? []}
        <span class="risk"><CircleAlert size={11} />{t("guard.asked")}: {risks.map((risk) => tx(`guard.${risk}`)).join(", ")}</span>
      {/if}
      {#if call.command?.sandbox === "on"}
        <span class="ok"><ShieldCheck size={11} />{t("act.sandbox.on")}</span>
      {:else if call.command?.sandbox === "off"}
        <span class="where"><ShieldOff size={11} />{t("act.sandbox.off")}: {tx(`note.${call.command.sandbox_code}`)}</span>
      {/if}
      {#if call.command && call.name !== "trial_run"}<span class="where">{tf("act.in", { folder: call.command.cwd })}</span>{/if}
      {#if call.name === "trial_run"}<span>{t("act.trial.where")}</span>{/if}
      {#if call.change?.status === "applied"}
        <button class="undo" disabled={busy} onclick={() => act(() => undoChange(call.change!.id))}><Undo2 size={11} />{t("tool.undo")}</button>
      {/if}
    </div>
  {/if}

  {#if asksAccess}
    <div class="atext">{t("act.access.why")}</div>
  {:else if awaiting && call.command}
    <pre class="cmd"><span>{call.command.cwd} $</span> {call.command.command}</pre>
  {/if}
  {#if editing}
    <div class="contract-edit">
      <textarea rows={Math.max(3, draftItems.length + 1)} bind:value={draft} aria-label={t("act.contract.edit.hint")}></textarea>
      <div class="hint">{t("act.contract.edit.hint")}</div>
      <label><input type="checkbox" bind:checked={draftChanges} />{t("act.contract.edit.changes")}</label>
      <div class="askrow">
        <button class="btn small card-btn" disabled={busy} onclick={() => (editing = false)}>{t("act.contract.edit.cancel")}</button>
        <button class="btn small primary" disabled={busy || !draftItems.length || draftItems.length > 6} onclick={saveEdit}>{t("act.contract.edit.save")}</button>
      </div>
    </div>
  {:else if contract?.length}
    <ol class="contract">{#each contract as item, i (`${i}`)}<li>{item}</li>{/each}</ol>
    {#if contractOpen || call.detail?.edited === "yes"}
      <div class="aside">
        {#if call.detail?.edited === "yes"}<span>{t("act.contract.edited")}</span>{/if}
        {#if contractOpen}<button class="undo" disabled={busy} onclick={startEdit}>{t("act.contract.edit")}</button>{/if}
      </div>
    {/if}
  {/if}
  {#if mcpArgs}<Out text={mcpArgs} open={awaiting} />{/if}
  {#if output}<Out text={output.text} kind={output.kind} path={output.path} end={output.end} open={awaiting} />{/if}

  {#if awaiting && !asksAccess && suggest.length}
    <div class="always">
      <span>{t("tool.rule.offer")}</span>
      {#each suggest as rule, i (`${i}`)}<span><code>{rule}</code> {scope(call.command?.scopes?.[i])}</span>{/each}
    </div>
  {/if}

  {#if asksAccess}
    <div class="askrow">
      <button class="btn small card-btn" disabled={busy} onclick={() => act(() => decide(call.id, "reject"))}>{t("tool.access.deny")}</button>
      <button class="btn small card-btn" disabled={busy} onclick={() => act(() => decide(call.id, "approve"))}>{t("tool.access.once")}</button>
      {#if call.access?.allow_always}
        <button class="btn small primary" disabled={busy} onclick={() => act(() => decide(call.id, "always"))}>{t("tool.access.always")}</button>
      {/if}
    </div>
  {:else if awaiting}
    <div class="askrow">
      <button class="btn small card-btn" disabled={busy} onclick={() => act(() => decide(call.id, "reject"))}>{t("tool.reject")}</button>
      <button class="btn small card-btn" title={t("tool.allow_all.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "always"))}>{t("tool.allow_all")}</button>
      {#if call.mcp}
        <button class="btn small card-btn" title={t("tool.mcp.always.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "rule"))}>{t("tool.mcp.always")}</button>
      {/if}
      {#if suggest.length}
        <button class="btn small card-btn" title={t("tool.rule.hint")} disabled={busy} onclick={() => act(() => decide(call.id, "rule"))}>{t("tool.rule.always")}</button>
      {/if}
      <button class="btn small primary" disabled={busy} onclick={() => act(() => decide(call.id, "approve"))}>
        {call.command ? t("tool.run") : t("tool.approve")}
      </button>
    </div>
  {/if}
</Row>

<style>
  .risk {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    color: var(--orange);
  }

  .where {
    color: var(--tertiary);
  }

  .aside > :global(* + .where)::before {
    content: "· ";
  }

  .undo {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 0 6px;
    border-radius: 5px;
    color: var(--accent);
    font-size: 12px;
  }

  .undo:hover:not(:disabled) {
    background: var(--accent-soft);
  }

  .cmd {
    margin: 6px 0 0;
    padding: 8px 11px;
    border-radius: 8px;
    background: var(--card);
    border: 1px solid var(--separator);
    font: 12px/1.6 var(--mono);
    color: var(--label);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .cmd span {
    color: var(--tertiary);
  }

  .always {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
    margin-top: 10px;
    padding: 8px 10px;
    border-radius: var(--r-m);
    background: var(--card);
    font-size: 12.5px;
    color: var(--secondary);
  }

  .always code {
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--fill);
    font: 12px var(--mono);
    color: var(--label);
  }

  .contract {
    margin: 6px 0 0;
    padding: 8px 11px 8px 30px;
    border-radius: 8px;
    background: var(--card);
    border: 1px solid var(--separator);
    font-size: 13px;
    line-height: 1.55;
    color: var(--label);
  }

  .contract-edit {
    margin-top: 6px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 13px;
    color: var(--secondary);
  }

  .contract-edit textarea {
    width: 100%;
    box-sizing: border-box;
    padding: 8px 11px;
    border-radius: 8px;
    border: 1px solid var(--separator);
    background: var(--card);
    color: var(--label);
    font: 13px/1.55 inherit;
    resize: vertical;
  }

  .contract-edit label {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--label);
  }

  .askrow {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 10px;
  }

  .askrow :global(.card-btn) {
    background: var(--card);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
  }
</style>
