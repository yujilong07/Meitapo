<!-- The preview of what the model built in a project, in a sheet (decision 101). The user does not have to type
     the command: the sheet offers the one that served the project before, or the one its files declare, or its
     static site (an index.html); when there is none, the model reads the project and offers one (decision 103).
     The user can change it. When the server answers with an error (or does not start), the sheet says so and
     offers a task that fixes it, with the address, the answer and the output (decision 105).
     The press of "Start" is the approval: a static site is served by Meitapo
     itself and nothing of the project runs; a command runs in the project's folder, in the sandbox when there is
     one. The page opens in a window of its own, apart from the app; closing that window stops the preview.
     After the start the sheet shows the state, the address and the output, and can stop it. -->
<script lang="ts">
  import { ApiError } from "../../lib/api";
  import { noteText, refusalText, t, tf, tx } from "../../lib/i18n";
  import { showTask } from "../../lib/nav.svelte";
  import {
    app,
    fixPreview,
    guessPreviewCommand,
    notify,
    openPreview,
    previewLog,
    previewOffer,
    previewReport,
    startPreview,
    stopPreview,
  } from "../../lib/store.svelte";
  import type { PreviewFault, PreviewOffer, PreviewReport, PreviewSample } from "../../lib/types";
  import Segmented from "../ui/Segmented.svelte";
  import Sheet from "../ui/Sheet.svelte";

  type Kind = "static" | "command";

  let { project, onclose }: { project: string; onclose: () => void } = $props();

  let offer = $state<PreviewOffer | null>(null);
  let kind = $state<Kind>("command");
  let command = $state("");
  let error = $state("");
  let busy = $state(false);
  let again = $state(false); // the form is shown again after a preview that is over
  let log = $state("");
  let faults = $state<PreviewFault[]>([]); // what the server answered wrongly
  let fixing = $state(false);
  let guessing = $state(false); // the model is reading the project's files
  let guessed = $state<{ command: string; risks: string[] } | null>(null); // what it answered
  let guessError = $state("");

  const current = $derived(app.previews.find((p) => p.project_id === project) ?? null);
  const live = $derived(current !== null && (current.state === "starting" || current.state === "running"));
  const showStatus = $derived(current !== null && (live || !again));
  const kinds = $derived<Kind[]>(offer?.has_page ? ["static", "command"] : ["command"]);
  const canStart = $derived(offer !== null && !busy && (kind === "static" ? offer.has_page : command.trim() !== ""));
  const sandboxWords = $derived(
    offer === null ? "" : offer.sandbox === "on" ? t("preview.sandbox.on") : `${t("preview.sandbox.off")} ${offer.sandbox_code ? noteText({ code: offer.sandbox_code, message: "" }) : ""}`.trim(),
  );

  // The one line that says the command runs with a sample in place of the real secret files (decision 119).
  function sampleWords(list: PreviewSample[], key: "offer" | "running"): string {
    if (!list.length) return "";
    const shown = list.slice(0, 3).map((found) => `${found.file} → ${found.sample || t("preview.samples.empty")}`);
    if (list.length > 3) shown.push(tf("preview.samples.more", { count: String(list.length - 3) }));
    return tf(`preview.samples.${key}`, { files: shown.join(", ") });
  }

  function failed(e: unknown) {
    if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
    else notify(e);
  }

  $effect(() => {
    const id = project;
    previewOffer(id)
      .then((found) => {
        if (id !== project) return;
        offer = found;
        const says = found.suggestion;
        kind = says.kind === "static" ? "static" : "command";
        command = says.kind === "command" ? says.command : "";
        if (says.kind === "none" && !current) void guess(false); // nothing declares a command: the model looks
      })
      .catch(failed);
  });

  // The output of what runs: now, and every two seconds while it starts or runs.
  $effect(() => {
    const id = current?.id;
    const going = live;
    log = "";
    faults = [];
    if (!id) return;
    let alive = true;
    const pull = () =>
      previewLog(id)
        .then((found) => {
          if (!alive) return;
          log = found.log;
          faults = found.faults;
        })
        .catch(() => {});
    void pull();
    if (!going) return () => (alive = false);
    const timer = setInterval(pull, 2000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  });

  // What the model reads out of the files takes its place only in an empty field: what the user typed stays.
  async function guess(asked: boolean) {
    if (guessing) return;
    const id = project;
    guessing = true;
    guessError = "";
    guessed = null;
    const before = command;
    try {
      const found = await guessPreviewCommand(id, asked);
      if (id !== project) return;
      guessed = found;
      if (found.command && command === before) command = found.command;
    } catch (e) {
      if (e instanceof ApiError) guessError = refusalText(e.code, e.params, e.message);
      else notify(e);
    } finally {
      guessing = false;
    }
  }

  // Where the command in the field came from, while it is as offered.
  const origin = $derived.by(() => {
    const says = offer?.suggestion;
    if (says?.kind === "command" && command === says.command)
      return {
        words: says.source === "worked" ? t("preview.command.worked") : tf("preview.command.source", { source: says.source }),
        risks: says.risks,
      };
    if (guessed?.command && command === guessed.command) return { words: t("preview.command.model"), risks: guessed.risks };
    return null;
  });

  async function start() {
    if (!canStart) return;
    busy = true;
    error = "";
    try {
      const view = await startPreview(project, kind, kind === "command" ? command.trim() : "");
      if (!app.previews.some((p) => p.id === view.id)) app.previews = [view, ...app.previews]; // the event may come after the answer
      again = false;
    } catch (e) {
      failed(e);
    } finally {
      busy = false;
    }
  }

  // What the task that fixes the preview says: the user sees it as their own request in the chat.
  function request(report: PreviewReport): string {
    const how = report.command ? tf("preview.fix.command", { command: report.command }) : t("preview.fix.static");
    const wrong = report.faults.length
      ? report.faults.map((f) => tf("preview.fix.fault", { method: f.method, path: f.path, status: String(f.status) })).join("\n")
      : reason;
    // What the server answered and printed is written by the project's code: all of it goes in the block that
    // says it is data, and cannot close that block.
    const answers = report.faults.filter((f) => f.answer).map((f) => `${f.method} ${f.path} ${f.status}: ${f.answer}`);
    const said = [...answers, report.log].filter(Boolean).join("\n");
    const output = said ? `\n\n${t("preview.fix.output")}\n\`\`\`\n${said.replaceAll("```", "'''")}\n\`\`\`` : "";
    return `${tf("preview.fix.request", { folder: report.folder })}\n${how}\n${wrong}${output}\n\n${t("preview.fix.goal")}`;
  }

  async function fix() {
    if (!current || fixing) return;
    const id = current.id;
    fixing = true;
    error = "";
    try {
      const chat = await fixPreview(id, request(await previewReport(id)));
      showTask(chat, project);
      onclose();
    } catch (e) {
      failed(e);
    } finally {
      fixing = false;
    }
  }

  // The same command (or the same folder of pages) started anew: what a fix changed is then what is served.
  async function restart() {
    if (!current) return;
    const { kind: was, command: line } = current;
    await act(() => startPreview(project, was, line));
  }

  // The form again, filled with what was run: a command that failed is no longer offered by itself.
  function startOver() {
    if (current) {
      kind = current.kind;
      if (current.kind === "command") command = current.command;
    }
    again = true;
  }

  async function act(run: () => Promise<unknown>) {
    error = "";
    try {
      await run();
    } catch (e) {
      failed(e);
    }
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void start();
    }
  }

  const reason = $derived.by(() => {
    if (current === null || current.state !== "failed") return "";
    if (current.reason === "exited")
      return current.exit_code === null ? t("preview.reason.exited_unknown") : tf("preview.reason.exited", { code: String(current.exit_code) });
    return current.reason ? tx(`preview.reason.${current.reason}`) : "";
  });
</script>

<Sheet title={t("preview.title")} text={showStatus ? undefined : t("preview.text")} wide {onclose}>
  {#if error}<div class="err" role="alert">{error}</div>{/if}

  {#if showStatus && current}
    <div class="status" role="status" data-state={current.state}>
      <span class="dot {current.state}" aria-hidden="true"></span>
      <b>{t(`preview.state.${current.state}`)}</b>
      <span class="where">{current.folder}</span>
    </div>
    {#if current.command}<code class="cmd">{current.command}</code>{/if}
    {#if current.samples.length}<p class="hint samples">{sampleWords(current.samples, "running")}</p>{/if}
    {#if reason}<p class="hint warn">{reason}</p>{/if}
    {#if current.state === "ended"}
      <p class="hint">{tf("preview.ended", { code: current.exit_code === null ? "?" : String(current.exit_code) })}</p>
    {/if}
    {#if current.url}
      <div class="lbl">{t("preview.address")}</div>
      <code class="url">{current.url}</code>
      {#if current.state === "running" && !current.window}<p class="hint">{t("preview.no_window")}</p>{/if}
    {/if}
    {#if faults.length || current.state === "failed"}
      <div class="fault" role="alert">
        <div class="what">
          <b>
            {faults.length ? tf("preview.problem", { path: faults[0].path, status: String(faults[0].status) }) : t("preview.problem.failed")}
            {#if faults.length > 1}{tf("preview.problem.more", { count: String(faults.length - 1) })}{/if}
          </b>
          <span>{t(live ? "preview.fix.hint" : "preview.fix.hint.stopped")}</span>
        </div>
        <button class="btn primary" disabled={fixing} onclick={fix}>{fixing ? t("preview.fix.busy") : t("preview.fix")}</button>
      </div>
    {/if}
    <div class="lbl">{t("preview.log")}</div>
    <pre class="log" aria-label={t("preview.log")}>{log || t("preview.log.empty")}</pre>
  {:else if offer}
    <div class="folder">{offer.folder}</div>
    {#if kinds.length > 1}
      <div class="kinds">
        <Segmented options={kinds} value={kind} label={(v) => t(`preview.kind.${v}`)} onpick={(v) => (kind = v)} name={t("preview.title")} />
      </div>
    {/if}
    {#if kind === "static"}
      <p class="hint">{tf("preview.static.note", { folder: offer.folder })}</p>
    {:else}
      <div class="row">
        <label class="lbl" for="preview-command">{t("preview.command.label")}</label>
        <button class="btn small" disabled={guessing} onclick={() => guess(true)}>{t("preview.guess")}</button>
      </div>
      <input
        id="preview-command"
        class="inp mono"
        bind:value={command}
        autocomplete="off"
        spellcheck="false"
        placeholder={t("preview.command.placeholder")}
        onkeydown={keydown}
      />
      {#if guessing}
        <p class="hint guessing" role="status">{t("preview.guessing")}</p>
      {:else if guessError}
        <p class="hint warn">{guessError}</p>
      {:else if guessed && !guessed.command}
        <p class="hint warn">{t("preview.guess.none")}</p>
      {/if}
      {#if origin}
        <p class="hint origin">{origin.words}</p>
        {#if origin.risks.length}
          <p class="hint warn">{tf("preview.command.risks", { risks: origin.risks.map((risk) => tx(`guard.${risk}`)).join(", ") })}</p>
        {/if}
      {/if}
      <p class="hint">{t("preview.command.hint")}</p>
      <p class="hint" class:warn={offer.sandbox !== "on"}>{sandboxWords}</p>
      {#if offer.samples.length}<p class="hint samples">{sampleWords(offer.samples, "offer")}</p>{/if}
    {/if}
    <p class="plan">
      {kind === "static"
        ? tf("preview.plan.static", { entry: offer.suggestion.entry || "index.html", folder: offer.folder })
        : tf("preview.plan.command", { command: command.trim() || "…", folder: offer.folder })}
    </p>
    <p class="hint">{t("preview.untrusted")}</p>
  {/if}

  <div class="footer">
    <span class="sp"></span>
    {#if showStatus && current}
      {#if live}
        <button class="btn" onclick={() => act(() => stopPreview(current.id))}>{t("preview.stop")}</button>
      {:else}
        <button class="btn" onclick={startOver}>{t("preview.again")}</button>
      {/if}
      {#if current.state === "running"}
        <button class="btn" onclick={restart}>{t("preview.restart")}</button>
        <button class="btn" onclick={() => act(() => openPreview(current.id))}>{t("preview.window")}</button>
      {/if}
      <button class="btn" class:primary={!faults.length && current.state !== "failed"} onclick={onclose}>{t("preview.close")}</button>
    {:else}
      <button class="btn" onclick={onclose}>{t("sheet.cancel")}</button>
      <button class="btn primary" disabled={!canStart} onclick={start}>{busy ? t("preview.starting") : t("preview.start")}</button>
    {/if}
  </div>
</Sheet>

<style>
  .where {
    color: var(--secondary);
    font-size: 12.5px;
    font-family: var(--mono);
  }

  .fault {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 12px 0 4px;
    padding: 10px 12px;
    border-radius: var(--r-s);
    background: var(--fill);
  }

  .fault .what {
    display: flex;
    flex-direction: column;
    gap: 3px;
    flex: 1;
    min-width: 0;
    font-size: 13px;
  }

  .fault b {
    color: var(--orange);
    word-break: break-word;
  }

  .fault span {
    color: var(--secondary);
  }

  .fault button {
    flex: none;
  }

  .row {
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 4px;
  }

  .guessing {
    animation: pulse 1.6s ease-in-out infinite;
  }

  @keyframes pulse {
    50% {
      opacity: 0.45;
    }
  }

  .folder {
    margin-top: 10px;
    color: var(--secondary);
    font-size: 12.5px;
    font-family: var(--mono);
  }

  .kinds {
    margin: 8px 0 4px;
  }

  .hint {
    color: var(--secondary);
    font-size: 13px;
    margin: 8px 0 0;
  }

  .hint.warn {
    color: var(--orange);
  }

  .plan {
    font-size: 13px;
    margin: 12px 0 0;
    padding: 9px 12px;
    border-radius: var(--r-s);
    background: var(--fill);
  }

  .status {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 12px 0 6px;
  }

  .dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: var(--secondary);
  }

  .dot.running {
    background: var(--green);
  }

  .dot.starting {
    background: var(--orange);
  }

  .dot.failed {
    background: var(--red);
  }

  .cmd,
  .url {
    display: block;
    font-family: var(--mono);
    font-size: 12.5px;
    word-break: break-all;
    user-select: all;
  }

  .log {
    margin: 6px 0 0;
    padding: 8px 10px;
    max-height: 220px;
    overflow: auto;
    border-radius: var(--r-s);
    border: 1px solid var(--separator);
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    white-space: pre-wrap;
    word-break: break-all;
  }
</style>
