<!-- The preview of what the model built in a project, in a sheet (decision 101). It offers what the project says
     it starts with (a start command from its Procfile or package.json) or its static site (an index.html), and
     the user can write the command. The press of "Start" is the approval: a static site is served by Meitapo
     itself and nothing of the project runs; a command runs in the project's folder, in the sandbox when there is
     one. The page opens in a window of its own, apart from the app; closing that window stops the preview.
     After the start the sheet shows the state, the address and the output, and can stop it. -->
<script lang="ts">
  import { ApiError } from "../../lib/api";
  import { noteText, refusalText, t, tf, tx } from "../../lib/i18n";
  import { app, notify, openPreview, previewLog, previewOffer, startPreview, stopPreview } from "../../lib/store.svelte";
  import type { PreviewOffer } from "../../lib/types";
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

  const current = $derived(app.previews.find((p) => p.project_id === project) ?? null);
  const live = $derived(current !== null && (current.state === "starting" || current.state === "running"));
  const showStatus = $derived(current !== null && (live || !again));
  const kinds = $derived<Kind[]>(offer?.has_page ? ["static", "command"] : ["command"]);
  const canStart = $derived(offer !== null && !busy && (kind === "static" ? offer.has_page : command.trim() !== ""));
  const sandboxWords = $derived(
    offer === null ? "" : offer.sandbox === "on" ? t("preview.sandbox.on") : `${t("preview.sandbox.off")} ${offer.sandbox_code ? noteText({ code: offer.sandbox_code, message: "" }) : ""}`.trim(),
  );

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
      })
      .catch(failed);
  });

  // The output of what runs: now, and every two seconds while it starts or runs.
  $effect(() => {
    const id = current?.id;
    const going = live;
    if (!id) {
      log = "";
      return;
    }
    let alive = true;
    const pull = () =>
      previewLog(id)
        .then((text) => {
          if (alive) log = text;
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
    {#if reason}<p class="hint warn">{reason}</p>{/if}
    {#if current.state === "ended"}
      <p class="hint">{tf("preview.ended", { code: current.exit_code === null ? "?" : String(current.exit_code) })}</p>
    {/if}
    {#if current.url}
      <div class="lbl">{t("preview.address")}</div>
      <code class="url">{current.url}</code>
      {#if current.state === "running" && !current.window}<p class="hint">{t("preview.no_window")}</p>{/if}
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
      {#if offer.suggestion.kind === "none"}<p class="hint">{t("preview.none")}</p>{/if}
      <label class="lbl" for="preview-command">{t("preview.command.label")}</label>
      <input
        id="preview-command"
        class="inp mono"
        bind:value={command}
        autocomplete="off"
        spellcheck="false"
        placeholder="npm run dev"
        onkeydown={keydown}
      />
      <p class="hint">{t("preview.command.hint")}</p>
      {#if offer.suggestion.kind === "command" && command === offer.suggestion.command}
        <p class="hint">{tf("preview.command.source", { source: offer.suggestion.source })}</p>
      {/if}
      <p class="hint" class:warn={offer.sandbox !== "on"}>{sandboxWords}</p>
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
        <button class="btn" onclick={() => (again = true)}>{t("preview.again")}</button>
      {/if}
      {#if current.state === "running"}
        <button class="btn" onclick={() => act(() => openPreview(current.id))}>{t("preview.window")}</button>
      {/if}
      <button class="btn primary" onclick={onclose}>{t("preview.close")}</button>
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
