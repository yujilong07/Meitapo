<!-- What runs for a project, over the whole window (decision 118): the programs that listen on a port from its
     folder, its containers (docker, podman) and the previews Meitapo started. The list is on the left, the one
     chosen on the right with its address and its output. Looking changes nothing. A container can be started,
     stopped or restarted, and a program asked to end, by the user's press and after a line that says what will
     happen (decision 124); the model has no way to press. The output of a container or a preview can be explained
     by the model, on a press and after the user has seen what goes (decision 125). The list is read again every
     few seconds. -->
<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import ExternalLink from "@lucide/svelte/icons/external-link";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import { ApiError } from "../../lib/api";
  import { lang, noteText, refusalText, t, tf, tx } from "../../lib/i18n";
  import LogExplain from "./LogExplain.svelte";
  import { containerAction, containerLog, previewLog, runningNow, stopProgram } from "../../lib/store.svelte";
  import type { ContainerAction, PreviewView, Project, RunContainer, RunListen, RunProgram, RunningNow } from "../../lib/types";

  const EVERY = 5000; // ms between two reads of the list
  const LOG_EVERY = 3000; // and of the output of the one chosen, while it runs

  let { project, onclose }: { project: Project; onclose: () => void } = $props();

  type Pick = { kind: "preview" | "program" | "container"; key: string };

  const id = $derived(project.id); // the project object is new on every event: its id is what the reads follow
  let found = $state.raw<RunningNow | null>(null);
  let failed = $state("");
  let loading = $state(false);
  let chosen = $state<Pick | null>(null);
  let output = $state("");
  let reading = $state(false); // the output of the one chosen is on its way
  let outputFailed = $state("");

  // The press that is waiting for its line to be read, and what happened to the last one.
  let asking = $state<ContainerAction | null>(null);
  let acting = $state(false);
  let actionFailed = $state("");

  const said = (error: unknown) => (error instanceof ApiError ? refusalText(error.code, error.params, error.message) : String(error));

  const previews = $derived(found?.previews ?? []);
  const programs = $derived(found?.programs ?? []);
  const containers = $derived(found?.containers ?? []);
  const nothing = $derived(found !== null && !previews.length && !programs.length && !containers.length);
  const down = $derived((found?.engines ?? []).filter((engine) => engine.state === "down"));

  const preview = $derived(chosen?.kind === "preview" ? (previews.find((p) => p.id === chosen!.key) ?? null) : null);
  const program = $derived(chosen?.kind === "program" ? (programs.find((p) => String(p.pid) === chosen!.key) ?? null) : null);
  const container = $derived(chosen?.kind === "container" ? (containers.find((c) => `${c.engine}:${c.id}` === chosen!.key) ?? null) : null);

  // What is chosen decides what a press means: a new choice cancels one that waits.
  $effect(() => {
    void chosen;
    asking = null;
    actionFailed = "";
  });

  async function act(kind: "container" | "program") {
    const at = id;
    const [one, what] = [container, program];
    acting = true;
    actionFailed = "";
    try {
      if (kind === "container" && one && asking) await containerAction(at, one.engine, one.id, asking);
      else if (kind === "program" && what) await stopProgram(at, what.pid, what.started);
      asking = null;
    } catch (e) {
      actionFailed = said(e);
      asking = null;
    } finally {
      acting = false;
      void load();
    }
  }

  async function load() {
    const at = id;
    loading = true;
    try {
      const now = await runningNow(at);
      if (at !== id) return;
      found = now;
      failed = "";
      const still = now.previews.some((p) => p.id === chosen?.key) || now.programs.some((p) => String(p.pid) === chosen?.key) || now.containers.some((c) => `${c.engine}:${c.id}` === chosen?.key);
      if (!still) chosen = firstOf(now);
    } catch (e) {
      if (at === id) failed = said(e);
    } finally {
      loading = false;
    }
  }

  function firstOf(now: RunningNow): Pick | null {
    if (now.previews.length) return { kind: "preview", key: now.previews[0].id };
    if (now.containers.length) return { kind: "container", key: `${now.containers[0].engine}:${now.containers[0].id}` };
    if (now.programs.length) return { kind: "program", key: String(now.programs[0].pid) };
    return null;
  }

  // The list: now, and again every few seconds while the window is shown.
  $effect(() => {
    void id;
    found = null;
    chosen = null;
    void load();
    const timer = setInterval(() => {
      if (!document.hidden) void load();
    }, EVERY);
    return () => clearInterval(timer);
  });

  // The output of the one chosen (a program's is not seen: it was not started here). The effect follows plain
  // values only: the objects of the list are new at every read, and with them the output would start over (and
  // blink empty) every few seconds.
  const live = $derived(preview?.state === "running" || preview?.state === "starting" || container?.running === true);
  const wanted = $derived(preview ? `preview:${preview.id}` : container ? `container:${container.engine}:${container.id}` : "");
  $effect(() => {
    const [kind, first, second] = wanted.split(":");
    const going = live;
    const at = id;
    output = "";
    outputFailed = "";
    if (!kind) return;
    let alive = true;
    const pull = async () => {
      reading = true;
      try {
        const text = kind === "preview" ? (await previewLog(first)).log : await containerLog(at, first, second);
        if (alive) (output = text), (outputFailed = "");
      } catch (e) {
        if (alive) outputFailed = said(e);
      } finally {
        if (alive) reading = false;
      }
    };
    void pull();
    if (!going) return () => (alive = false);
    const timer = setInterval(() => {
      if (!document.hidden) void pull();
    }, LOG_EVERY);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  });

  // The output stays at its end while it grows, unless the reader has scrolled up to read.
  function follow(node: HTMLElement, text: string) {
    let atEnd = true;
    const moved = () => (atEnd = node.scrollHeight - node.scrollTop - node.clientHeight < 24);
    node.addEventListener("scroll", moved);
    node.scrollTop = node.scrollHeight;
    return {
      update() {
        if (atEnd) queueMicrotask(() => (node.scrollTop = node.scrollHeight));
      },
      destroy: () => node.removeEventListener("scroll", moved),
    };
  }

  const clock = $derived(new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit" }));
  const dated = $derived(new Intl.DateTimeFormat(lang, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }));
  function stamp(seconds: number): string {
    const at = new Date(seconds * 1000);
    return at.toDateString() === new Date().toDateString() ? clock.format(at) : dated.format(at);
  }

  function ports(listens: RunListen[]): string {
    return listens.map((l) => `:${l.port}`).join(" ");
  }

  function stateText(state: string): string {
    const key = `running.state.${state}`;
    return tx(key) === key ? state : tx(key);
  }

  const where = (folder: string) => (folder === "." ? t("running.root") : folder);
  const mark = (p: PreviewView) => (p.state === "running" ? "on" : p.state === "starting" ? "wait" : "off");
  const markOf = (c: RunContainer) => (c.running ? (c.health === "unhealthy" ? "bad" : c.state === "restarting" ? "wait" : "on") : "off");
  const key = (c: RunContainer) => `${c.engine}:${c.id}`;
</script>

<svelte:window
  onkeydown={(e) => {
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (asking) (asking = null), e.preventDefault(); // the line that waits is answered first
    else onclose();
  }}
  onfocus={load}
/>

<div class="running">
  <header>
    <button class="btn ghost small" onclick={onclose}><ArrowLeft size={14} />{t("settings.back")}</button>
    <h2>{t("running.title")} <span class="faint">· {project.name}</span></h2>
    <span class="sp"></span>
    <button class="round" title={t("running.refresh")} aria-label={t("running.refresh")} onclick={load}>
      <span class="spin" class:on={loading}><RefreshCw size={15} /></span>
    </button>
  </header>

  {#if failed}
    <p class="empty">{failed}</p>
  {:else if found === null}
    <p class="empty faint">…</p>
  {:else}
    <div class="panes" class:alone={nothing}>
      <div class="list">
        {#if nothing}
          <div class="empty">
            <p>{t("running.empty")}</p>
            <p class="faint hint">{t("running.empty.hint")}</p>
          </div>
        {/if}
        {#if previews.length}
          <h3>{t("running.group.previews")}</h3>
          {#each previews as p (p.id)}
            <button class="item" class:on={chosen?.kind === "preview" && chosen.key === p.id} onclick={() => (chosen = { kind: "preview", key: p.id })}>
              <span class="dot {mark(p)}" aria-hidden="true"></span>
              <span class="what">
                <b>{p.title}</b>
                <span class="sub">{p.command || p.folder}</span>
              </span>
              <span class="ports">{p.url ? `:${new URL(p.url).port}` : ""}</span>
            </button>
          {/each}
        {/if}
        {#if programs.length}
          <h3>{t("running.group.programs")}</h3>
          {#each programs as p (p.pid)}
            <button class="item" class:on={chosen?.kind === "program" && chosen.key === String(p.pid)} onclick={() => (chosen = { kind: "program", key: String(p.pid) })}>
              <span class="dot on" aria-hidden="true"></span>
              <span class="what">
                <b>{p.name}</b>
                <span class="sub">{p.command}</span>
              </span>
              <span class="ports" class:warn={p.listens.some((l) => l.public)}>{ports(p.listens)}</span>
            </button>
          {/each}
        {/if}
        {#if containers.length}
          <h3>{t("running.group.containers")}</h3>
          {#each containers as c (key(c))}
            <button class="item" class:on={chosen?.kind === "container" && chosen.key === key(c)} onclick={() => (chosen = { kind: "container", key: key(c) })}>
              <span class="dot {markOf(c)}" aria-hidden="true"></span>
              <span class="what">
                <b>{c.name}</b>
                <span class="sub">{c.image} · {stateText(c.state)}</span>
              </span>
              <span class="ports" class:warn={c.listens.some((l) => l.public)}>{ports(c.listens)}</span>
            </button>
          {/each}
        {/if}
        {#each down as engine (engine.name)}
          <p class="engine">{tf("running.engine.down", { engine: engine.name, detail: engine.detail })}</p>
        {/each}
        {#each found.notes as note (note.code)}
          <p class="engine">{noteText(note)}</p>
        {/each}
      </div>

      {#if !nothing}<div class="side">
        {#if preview}
          {@render title(preview.title, tx(`preview.state.${preview.state}`))}
          <dl>
            <dt>{t("running.folder")}</dt><dd>{preview.folder}</dd>
            {#if preview.command}<dt>{t("running.command")}</dt><dd class="mono">{preview.command}</dd>{/if}
            {#if preview.url}<dt>{t("running.ports")}</dt><dd>{@render link(preview.url, preview.url, false)}</dd>{/if}
            <dt>{t("running.started")}</dt><dd>{stamp(preview.started)}</dd>
          </dl>
          {@render log()}
        {:else if program}
          {@render title(program.name, `PID ${program.pid}`)}
          <dl>
            <dt>{t("running.folder")}</dt><dd>{where(program.folder)}</dd>
            <dt>{t("running.command")}</dt><dd class="mono">{program.command}</dd>
            <dt>{t("running.ports")}</dt>
            <dd>{@render addresses(program.listens)}</dd>
            <dt>{t("running.started")}</dt><dd>{stamp(program.started)}</dd>
          </dl>
          <p class="note faint">{t("running.program.note")}</p>
          {@render actions("program")}
        {:else if container}
          {@render title(container.name, stateText(container.state) + (container.health ? ` · ${tx(`running.health.${container.health}`)}` : ""))}
          <dl>
            <dt>{t("running.image")}</dt><dd class="mono">{container.image}</dd>
            {#if container.service}<dt>{t("running.service")}</dt><dd>{container.service}</dd>{/if}
            <dt>{t("running.engine")}</dt><dd>{container.engine}</dd>
            <dt>{t("running.ports")}</dt>
            <dd>{@render addresses(container.listens)}</dd>
            {#if container.started}<dt>{t("running.started")}</dt><dd>{stamp(container.started)}</dd>{/if}
          </dl>
          {@render actions("container")}
          {@render log()}
        {:else}
          <p class="empty faint">{t("running.pick")}</p>
        {/if}
      </div>{/if}
    </div>
  {/if}
</div>

{#snippet title(name: string, state: string)}
  <div class="title">
    <h3>{name}</h3>
    <span class="state">{state}</span>
  </div>
{/snippet}

{#snippet link(url: string, text: string, open: boolean)}
  <span class="address">
    <span class="mono">{text}</span>
    <a class="btn small" href={url} target="_blank" rel="noopener noreferrer"><ExternalLink size={12} />{t("running.open")}</a>
    {#if open}<span class="public" title={t("running.public.hint")}>{t("running.public")}</span>{/if}
  </span>
{/snippet}

{#snippet addresses(listens: RunListen[])}
  {#if listens.length}
    {#each listens as l (l.port)}<div>{@render link(l.url, l.url, l.public)}</div>{/each}
  {:else}
    <span class="faint">{t("running.no_ports")}</span>
  {/if}
{/snippet}

{#snippet actions(kind: "container" | "program")}
  <div class="act" role="group" aria-label={t("running.act.note")}>
    {#if asking}
      <p class="ask">
        {kind === "container" && container
          ? tf(`running.act.container.${asking}`, { name: container.name })
          : program
            ? tf("running.act.program.stop", { name: program.name, pid: String(program.pid) })
            : ""}
      </p>
      <div class="row">
        <button class="btn small danger-fill" disabled={acting} onclick={() => act(kind)}>{acting ? t("running.act.working") : t(`running.act.${asking}`)}</button>
        <button class="btn small" disabled={acting} onclick={() => (asking = null)}>{t("running.act.cancel")}</button>
      </div>
    {:else}
      <div class="row">
        {#if kind === "program"}
          <button class="btn small" onclick={() => (asking = "stop")}>{t("running.act.stop")}</button>
        {:else if container?.running}
          <button class="btn small" onclick={() => (asking = "stop")}>{t("running.act.stop")}</button>
          <button class="btn small" onclick={() => (asking = "restart")}>{t("running.act.restart")}</button>
        {:else}
          <button class="btn small" onclick={() => (asking = "start")}>{t("running.act.start")}</button>
        {/if}
      </div>
    {/if}
    {#if actionFailed}<p class="note warn">{actionFailed}</p>{/if}
  </div>
{/snippet}

{#snippet log()}
  <h4>{t("running.log")}</h4>
  {#if outputFailed}
    <p class="note warn">{outputFailed}</p>
  {:else}
    <pre class="log" aria-label={t("running.log")} use:follow={output}>{output || (reading ? t("running.log.loading") : t("running.log.empty"))}</pre>
    {#if preview}
      <LogExplain project={id} kind="preview" id={preview.id} name={preview.title} {output} />
    {:else if container}
      <LogExplain project={id} kind="container" id={container.id} name={container.name} {output} />
    {/if}
  {/if}
{/snippet}

<style>
  .running {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 10px 16px;
    border-bottom: 1px solid var(--separator);
  }

  h2 {
    margin: 0 0 0 4px;
    font-size: 15px;
    font-weight: 650;
    white-space: nowrap;
  }

  .sp {
    flex: 1;
  }

  .round {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border-radius: 50%;
    color: var(--secondary);
  }

  .round:hover {
    background: var(--hover);
    color: var(--label);
  }

  .spin {
    display: flex;
  }

  .spin.on {
    animation: spin 0.8s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .panes {
    display: grid;
    flex: 1;
    grid-template-columns: minmax(300px, 40%) minmax(0, 1fr);
    min-height: 0;
  }

  .panes.alone {
    grid-template-columns: minmax(0, 1fr);
  }

  .list {
    min-width: 0;
    overflow: auto;
    padding: 6px 8px 16px;
  }

  .list h3 {
    margin: 14px 8px 4px;
    color: var(--secondary);
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }

  .item {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 10px;
    border-radius: var(--r-s);
    text-align: left;
  }

  .item:hover {
    background: var(--hover);
  }

  .item.on {
    background: var(--accent-soft);
  }

  .what {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-width: 0;
    gap: 1px;
  }

  .what b {
    overflow: hidden;
    font-size: 13px;
    font-weight: 600;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .sub {
    overflow: hidden;
    color: var(--secondary);
    font-family: var(--mono);
    font-size: 11.5px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .ports {
    flex: none;
    color: var(--secondary);
    font-family: var(--mono);
    font-size: 12px;
  }

  .ports.warn {
    color: var(--orange);
  }

  .dot {
    flex: none;
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: var(--tertiary);
  }

  .dot.on {
    background: var(--green);
  }

  .dot.wait {
    background: var(--orange);
  }

  .dot.bad {
    background: var(--red);
  }

  .engine {
    margin: 12px 10px 0;
    color: var(--orange);
    font-size: 12.5px;
    overflow-wrap: anywhere;
  }

  .side {
    min-width: 0;
    overflow: auto;
    padding: 16px 20px 20px;
    border-left: 1px solid var(--separator);
    background: var(--card);
  }

  .title {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 4px 10px;
  }

  .title h3 {
    margin: 0;
    font-size: 16px;
    font-weight: 650;
    overflow-wrap: anywhere;
  }

  .state {
    color: var(--secondary);
    font-size: 12.5px;
  }

  dl {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 6px 14px;
    margin: 14px 0 0;
    font-size: 13px;
  }

  dt {
    color: var(--secondary);
  }

  dd {
    margin: 0;
    overflow-wrap: anywhere;
  }

  .mono {
    font-family: var(--mono);
    font-size: 12.5px;
  }

  .address {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px 8px;
  }

  .address a {
    text-decoration: none;
  }

  .public {
    color: var(--orange);
    font-size: 12px;
  }

  h4 {
    margin: 18px 0 6px;
    color: var(--secondary);
    font-size: 11.5px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }

  .log {
    margin: 0;
    padding: 8px 10px;
    max-height: 46vh;
    min-height: 90px;
    overflow: auto;
    border: 1px solid var(--separator);
    border-radius: var(--r-s);
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.45;
    white-space: pre-wrap;
    word-break: break-all;
  }

  .act {
    margin: 16px 0 0;
  }

  .act .row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  .ask {
    margin: 0 0 10px;
    font-size: 13px;
    line-height: 1.45;
  }

  .note {
    margin: 14px 0 0;
    font-size: 12.5px;
  }

  .note.warn {
    color: var(--orange);
  }

  .empty {
    margin: 60px auto;
    max-width: 420px;
    color: var(--secondary);
    text-align: center;
  }

  .hint {
    font-size: 12.5px;
  }
</style>
