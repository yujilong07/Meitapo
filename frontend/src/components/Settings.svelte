<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import Folder from "@lucide/svelte/icons/folder";
  import FolderPlus from "@lucide/svelte/icons/folder-plus";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import X from "@lucide/svelte/icons/x";
  import { onMount, tick } from "svelte";
  import { ACCENTS, DEFAULT_LOOK, SIZES, look, setLook as saveLook } from "../lib/appearance.svelte";
  import type { Accent, Appearance, Density, Language, Theme } from "../lib/appearance.svelte";
  import { memory } from "../lib/format";
  import { t, tf, tx } from "../lib/i18n";
  import {
    app,
    notify,
    pickFolder,
    restartModel,
    setInstructions,
    setSearchKey,
    addCommandRule,
    addMcpServer,
    forgetMcpTool,
    removeMcpServer,
    restartMcpServer,
    setMcpEnabled,
    removeCommandRule,
    setSpeed,
    setThinking,
    setWorkspaces,
  } from "../lib/store.svelte";
  import type { CommandRule, Speed, Workspace } from "../lib/types";

  let { onBack, onChangeModel }: { onBack: () => void; onChangeModel: () => void } = $props();

  const settings = $derived(app.settings);
  const runtime = $derived(app.runtime);
  const recommended = $derived(runtime?.choices.find((c) => c.recommended));
  const chosen = $derived(runtime?.choices.find((c) => c.id === settings?.main_model?.id));
  const busy = $derived(app.tasks.some((task) => !["done", "stopped"].includes(task.stage)));
  const folders = $derived(settings?.workspaces ?? []);
  const commandRules = $derived(settings?.command_rules ?? []);
  // The servers as the settings keep them, with how each runs now (app.mcp, from the core).
  const servers = $derived(
    (settings?.mcp_servers ?? []).map((server) => ({
      ...server,
      run: app.mcp.find((m) => m.name === server.name),
    })),
  );

  // The saved speed differs from the one the running model was planned for.
  const needsRestart = $derived(
    runtime?.phase === "ready" && !!runtime.speed && !!settings && settings.speed !== runtime.speed,
  );
  let laterFor = $state<string | null>(null); // "later" hides the bar until the speed changes again
  const showBar = $derived(needsRestart && laterFor !== settings?.speed);

  // Each row: its words (searched) and whether it differs from the default (marked).
  type Row = { id: string; changed?: boolean };
  type Section = { id: string; rows: Row[] };
  const sections: Section[] = $derived([
    {
      id: "models",
      rows: [
        { id: "model" },
        { id: "speed", changed: settings?.speed !== "balanced" },
        { id: "thinking", changed: settings?.thinking === true },
        { id: "instructions", changed: !!settings?.instructions },
      ],
    },
    {
      id: "access",
      rows: [
        { id: "folders", changed: folders.length > 0 },
        { id: "commands", changed: commandRules.length > 0 },
      ],
    },
    {
      id: "integrations",
      rows: [
        { id: "search", changed: settings?.search_key_set === true },
        { id: "mcp", changed: servers.length > 0 },
      ],
    },
    {
      id: "look",
      rows: [
        { id: "theme", changed: look.theme !== DEFAULT_LOOK.theme },
        { id: "accent", changed: look.accent !== DEFAULT_LOOK.accent },
        { id: "density", changed: look.density !== DEFAULT_LOOK.density },
        { id: "size", changed: look.size !== DEFAULT_LOOK.size },
        { id: "language", changed: look.language !== DEFAULT_LOOK.language },
      ],
    },
    { id: "system", rows: [{ id: "hardware" }] },
  ]);

  let query = $state("");
  const words = (section: string, row: string) =>
    [tx(`settings.sec.${section}`), tx(`settings.${row}.name`), tx(`settings.${row}.desc`)]
      .join(" ")
      .toLowerCase();
  const shown = $derived(
    sections
      .map((s) => ({ ...s, rows: s.rows.filter((r) => !query.trim() || words(s.id, r.id).includes(query.trim().toLowerCase())) }))
      .filter((s) => s.rows.length > 0),
  );
  const changed = $derived(sections.flatMap((s) => s.rows).filter((r) => r.changed).length);

  let page: HTMLElement;
  let search: HTMLInputElement;
  let current = $state("models");

  function spy() {
    let id = shown[0]?.id ?? "models";
    for (const el of page.querySelectorAll<HTMLElement>("section[data-id]")) {
      if (el.offsetTop - page.scrollTop < 120) id = el.dataset.id!;
    }
    current = id;
  }

  async function go(id: string) {
    query = "";
    await tick();
    page.querySelector(`section[data-id="${id}"]`)?.scrollIntoView({ block: "start" });
  }

  function run(action: () => Promise<unknown>) {
    action().catch((error) => notify(error));
  }

  // -- folders and the search key ------------------------------------------------

  const folderName = (path: string) => path.split("/").filter(Boolean).at(-1) ?? path;
  const saveFolders = (next: Workspace[]) => run(() => setWorkspaces(next));
  function addPath(path: string | null) {
    if (path && !folders.some((f) => f.path === path)) saveFolders([...folders, { path, access: "read" }]);
  }
  const addFolder = () => run(async () => addPath(await pickFolder()));
  let typed = $state(""); // without a window (a browser tab) the path is typed
  function addTyped(event: SubmitEvent) {
    event.preventDefault();
    addPath(typed.trim());
    typed = "";
  }

  // -- command rules (agent/permissions.py): the core checks each pattern ----------

  let newRule = $state("");
  let newEffect = $state<CommandRule["effect"]>("allow");
  function addRule(event: SubmitEvent) {
    event.preventDefault();
    const pattern = newRule.trim();
    if (pattern) run(() => addCommandRule({ pattern, effect: newEffect, folder: "" }).then(() => (newRule = "")));
  }

  // -- MCP servers --------------------------------------------------------------------

  let mcpName = $state("");
  let mcpCommand = $state("");
  let mcpEnv = $state("");
  function addServer(event: SubmitEvent) {
    event.preventDefault();
    run(() =>
      addMcpServer(mcpName.trim(), mcpCommand.trim(), mcpEnv).then(() => {
        mcpName = mcpCommand = mcpEnv = "";
      }),
    );
  }

  const INSTRUCTIONS_LENGTH = 4000; // as the core takes them (agent/instructions.py)
  let rules = $state<string | null>(null); // being edited; null: the saved ones are shown
  const rulesText = $derived(rules ?? settings?.instructions ?? "");
  function saveRules() {
    if (rules !== null) run(() => setInstructions(rules!.trim()).then(() => (rules = null)));
  }

  let key = $state("");
  function saveKey(event: SubmitEvent) {
    event.preventDefault();
    if (key.trim()) run(() => setSearchKey(key).then(() => (key = "")));
  }

  // Applied at once; kept by the core (a failure to keep it is said, not hidden).
  function setLook<K extends keyof Appearance>(key: K, value: Appearance[K]): void {
    saveLook(key, value).catch((error) => notify(error));
  }

  function setLanguage(language: Language) {
    if (language === look.language) return;
    // Every text is picked once, at start: reload once the core has kept the choice.
    saveLook("language", language)
      .then(() => location.reload())
      .catch((error) => notify(error));
  }

  function keydown(event: KeyboardEvent) {
    const typing = event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement;
    if (event.key === "/" && !typing) {
      event.preventDefault();
      search.focus();
    } else if (event.key === "Escape") {
      if (query) query = "";
      else if (!typing) onBack();
    }
  }

  onMount(() => search.focus());

  const SPEEDS: Speed[] = ["fast", "balanced", "quality"];
  const THEMES: Theme[] = ["dark", "light", "system"];
  const DENSITIES: Density[] = ["normal", "compact"];
  const LANGUAGES: Language[] = ["system", "uk", "en"];
</script>

<svelte:window onkeydown={keydown} />

{#snippet seg(options: readonly string[], value: string | undefined, label: (v: string) => string, pick: (v: string) => void)}
  <div class="seg" role="radiogroup">
    {#each options as option (option)}
      <button role="radio" aria-checked={option === value} class:on={option === value} onclick={() => pick(option)}>
        {label(option)}
      </button>
    {/each}
  </div>
{/snippet}

<div class="settings">
  <nav>
    <button class="back" onclick={onBack}><ArrowLeft size={14} /> {t("settings.back")}</button>
    <label class="search">
      <input bind:this={search} bind:value={query} placeholder={t("settings.search")} spellcheck="false" />
      <kbd>/</kbd>
    </label>
    {#each sections as section (section.id)}
      <button class="go" class:on={current === section.id} onclick={() => go(section.id)}>
        {tx(`settings.sec.${section.id}`)}
        {#if section.rows.some((r) => r.changed)}<i aria-hidden="true"></i>{/if}
      </button>
    {/each}
    <div class="foot">{t("settings.changed")}: {changed}</div>
  </nav>

  <div class="page" bind:this={page} onscroll={spy}>
    {#each shown as section (section.id)}
      <section data-id={section.id}>
        <h2>{tx(`settings.sec.${section.id}`)}</h2>
        <p>{tx(`settings.sec.${section.id}.intro`)}</p>
        <div class="rows">
          {#each section.rows as row (row.id)}
            <div class="row">
              <div class="l">
                <div class="n">
                  {tx(`settings.${row.id}.name`)}
                  {#if row.changed}<span class="chg" title={t("settings.changed")}></span>{/if}
                </div>
                {#if tx(`settings.${row.id}.desc`) !== `settings.${row.id}.desc`}
                  <div class="d">{tx(`settings.${row.id}.desc`)}</div>
                {/if}
                {#if row.id === "speed" || row.id === "model"}<div class="tag">{t("settings.restart.tag")}</div>{/if}
              </div>

              <div class="c">
                {#if row.id === "model"}
                  <div class="value">
                    <strong>{runtime?.model?.model_name ?? chosen?.name ?? t("settings.model.none")}</strong>
                    {#if runtime?.model}<span>{runtime.model.quant} · {runtime.model.placement.toUpperCase()}</span>{/if}
                    <button class="btn small" onclick={onChangeModel}>{t("settings.model.change")}</button>
                  </div>
                  {#if recommended}
                    <span class="auto">{t("settings.model.recommended")} <b>{recommended.name}</b></span>
                  {/if}
                {:else if row.id === "speed"}
                  {@render seg(SPEEDS, settings?.speed, (v) => tx(`settings.speed.${v}`), (v) => run(() => setSpeed(v as Speed)))}
                  <span class="auto">
                    {t("settings.default")}: <b>{t("settings.speed.balanced")}</b>
                    {#if runtime?.speed}· {t("settings.speed.running")} <b>{tx(`settings.speed.${runtime.speed}`)}</b>{/if}
                  </span>
                {:else if row.id === "thinking"}
                  {@render seg(["true", "false"], String(settings?.thinking ?? false), (v) =>
                    v === "true" ? t("settings.on") : t("settings.off"), (v) => run(() => setThinking(v === "true")))}
                  <span class="auto">{t("settings.default")}: <b>{t("settings.off")}</b></span>
                {:else if row.id === "folders"}
                  <div class="list">
                    {#each folders as folder (folder.path)}
                      <div class="folder" title={folder.path}>
                        <Folder size={14} />
                        <span class="name">{folderName(folder.path)}</span>
                        <span class="path"><span dir="ltr">{folder.path}</span></span>
                        <button
                          class="access"
                          class:auto={folder.access === "auto"}
                          title={t("ws.toggle")}
                          onclick={() =>
                            saveFolders(folders.map((f) =>
                              f.path === folder.path ? { ...f, access: f.access === "read" ? "auto" : "read" } : f))}
                        >
                          {folder.access === "auto" ? t("ws.auto") : t("ws.read")}
                        </button>
                        <button class="icon-btn" title={t("ws.remove")}
                          onclick={() => saveFolders(folders.filter((f) => f.path !== folder.path))}><X size={13} /></button>
                      </div>
                    {:else}
                      <p class="none">{t("ws.empty")}</p>
                    {/each}
                  </div>
                  {#if app.canPickFolder}
                    <button class="btn small" onclick={addFolder}><FolderPlus size={14} /> {t("ws.add")}</button>
                  {:else}
                    <form class="key" onsubmit={addTyped}>
                      <input placeholder="~/projects/shop" spellcheck="false" bind:value={typed} />
                      <button class="btn small" type="submit" disabled={!typed.trim()}><FolderPlus size={14} /> {t("ws.add")}</button>
                    </form>
                  {/if}
                {:else if row.id === "commands"}
                  <div class="list">
                    {#each commandRules as rule (`${rule.folder}\n${rule.pattern}`)}
                      <div class="folder" title={rule.folder || t("rules.everywhere")}>
                        <button
                          class="access"
                          class:auto={rule.effect === "allow"}
                          class:deny={rule.effect === "deny"}
                          title={t("rules.toggle")}
                          onclick={() => run(() => addCommandRule({ ...rule, effect: rule.effect === "allow" ? "deny" : "allow" }))}
                        >
                          {rule.effect === "allow" ? t("rules.allow") : t("rules.deny")}
                        </button>
                        <code class="name">{rule.pattern}</code>
                        <span class="path"><span dir="ltr">{rule.folder || t("rules.everywhere")}</span></span>
                        <button class="icon-btn" title={t("rules.remove")}
                          onclick={() => run(() => removeCommandRule(rule))}><X size={13} /></button>
                      </div>
                    {:else}
                      <p class="none">{t("rules.empty")}</p>
                    {/each}
                  </div>
                  <form class="key rule-form" onsubmit={addRule}>
                    <input placeholder={t("rules.placeholder")} spellcheck="false" maxlength="300" bind:value={newRule} />
                    {@render seg(["allow", "deny"], newEffect, (v) => (v === "allow" ? t("rules.allow") : t("rules.deny")),
                      (v) => (newEffect = v as CommandRule["effect"]))}
                    <button class="btn small" type="submit" disabled={!newRule.trim()}>{t("rules.add")}</button>
                  </form>
                {:else if row.id === "instructions"}
                  <div class="rules">
                    <textarea
                      rows="4"
                      maxlength={INSTRUCTIONS_LENGTH}
                      placeholder={t("settings.instructions.placeholder")}
                      value={rulesText}
                      oninput={(e) => (rules = e.currentTarget.value)}
                    ></textarea>
                    <div class="rules-foot">
                      <span class="auto">{rulesText.length} / {INSTRUCTIONS_LENGTH}</span>
                      <button class="btn small" disabled={rules === null || rules.trim() === (settings?.instructions ?? "")}
                        onclick={saveRules}>{t("settings.instructions.save")}</button>
                    </div>
                  </div>
                {:else if row.id === "search"}
                  <span class="auto">
                    {t("settings.search.now")}
                    <b>{settings?.search_key_set ? t("search.brave") : t("search.free")}</b>
                  </span>
                  {#if settings?.search_key_set}
                    <button class="btn small" onclick={() => run(() => setSearchKey(""))}>{t("search.key.remove")}</button>
                  {:else}
                    <form class="key" onsubmit={saveKey}>
                      <input type="password" autocomplete="off" placeholder={t("search.key.placeholder")} bind:value={key} />
                      <button class="btn small" type="submit" disabled={!key.trim()}>{t("search.key.save")}</button>
                    </form>
                    <span class="auto">{t("search.key.hint")}</span>
                  {/if}
                {:else if row.id === "mcp"}
                  <div class="list">
                    {#each servers as server (server.name)}
                      {@const state = server.enabled ? (server.run?.state ?? "starting") : "off"}
                      <div class="server">
                        <div class="server-head">
                          <i class="dot {state}" aria-hidden="true"></i>
                          <span class="name">{server.name}</span>
                          <span class="path"><span dir="ltr">{server.command.join(" ")}</span></span>
                          <button class="access" class:auto={state === "ready"} class:deny={state === "error"}
                            title={server.enabled ? t("mcp.disable") : t("mcp.enable")}
                            onclick={() => run(() => setMcpEnabled(server.name, !server.enabled))}>
                            {tx(`mcp.state.${state}`)}
                          </button>
                          {#if state === "error"}
                            <button class="icon-btn" title={t("mcp.restart")} onclick={() => run(() => restartMcpServer(server.name))}><RotateCcw size={13} /></button>
                          {/if}
                          <button class="icon-btn" title={t("mcp.remove")} onclick={() => run(() => removeMcpServer(server.name))}><X size={13} /></button>
                        </div>
                        {#if state === "ready" && server.run}
                          <div class="server-line">
                            {tf("mcp.tools", { count: String(server.run.tools.length) })}
                            {#if server.run.offered < server.run.tools.length}
                              · {tf("mcp.offered", { offered: String(server.run.offered), count: String(server.run.tools.length) })}
                            {/if}
                            {#if server.env_keys.length}· {tf("mcp.env.kept", { keys: server.env_keys.join(", ") })}{/if}
                          </div>
                        {/if}
                        {#if state === "error" && server.run?.error_code}
                          <div class="server-line">
                            {tf(`refusal.${server.run.error_code}`, { program: server.command[0] ?? "", code: String(server.run.exit_code ?? "—") })}
                          </div>
                          {#if server.run.error}<pre class="server-error">{server.run.error}</pre>{/if}
                        {/if}
                        {#if server.allowed.length}
                          <div class="server-line">
                            {t("mcp.allowed")}
                            {#each server.allowed as tool (tool)}
                              <button class="chip" title={t("mcp.forget")} onclick={() => run(() => forgetMcpTool(server.name, tool))}>{tool} <X size={11} /></button>
                            {/each}
                          </div>
                        {/if}
                      </div>
                    {:else}
                      <p class="none">{t("mcp.empty")}</p>
                    {/each}
                  </div>
                  <form class="key rule-form" onsubmit={addServer}>
                    <input placeholder={t("mcp.name")} spellcheck="false" maxlength="32" bind:value={mcpName} />
                    <input placeholder={t("mcp.command")} spellcheck="false" bind:value={mcpCommand} />
                    <textarea class="env" rows="2" placeholder={t("mcp.env")} spellcheck="false" bind:value={mcpEnv}></textarea>
                    <button class="btn small" type="submit" disabled={!mcpName.trim() || !mcpCommand.trim()}>{t("mcp.add")}</button>
                  </form>
                {:else if row.id === "theme"}
                  {@render seg(THEMES, look.theme, (v) => tx(`settings.theme.${v}`), (v) => setLook("theme", v as Theme))}
                {:else if row.id === "accent"}
                  <div class="swatches" role="radiogroup">
                    {#each ACCENTS as accent (accent)}
                      <button
                        role="radio"
                        aria-checked={look.accent === accent}
                        class:on={look.accent === accent}
                        title={tx(`settings.accent.${accent}`)}
                        onclick={() => setLook("accent", accent as Accent)}
                      ><i data-swatch={accent}></i></button>
                    {/each}
                  </div>
                  <span class="auto">{tx(`settings.accent.${look.accent}`)}</span>
                {:else if row.id === "density"}
                  {@render seg(DENSITIES, look.density, (v) => tx(`settings.density.${v}`), (v) => setLook("density", v as Density))}
                {:else if row.id === "size"}
                  {@render seg(SIZES.map(String), String(look.size), String, (v) => setLook("size", Number(v)))}
                  <span class="auto">{t("settings.default")}: <b>{DEFAULT_LOOK.size}</b></span>
                {:else if row.id === "language"}
                  {@render seg(LANGUAGES, look.language, (v) => tx(`settings.language.${v}`), (v) => setLanguage(v as Language))}
                {:else if row.id === "hardware" && runtime}
                  <div class="list">
                    <div class="hw"><span>{runtime.hardware.cpu}</span><span>{memory(runtime.hardware.ram_bytes)}</span></div>
                    {#each runtime.hardware.gpus as gpu (gpu)}
                      <div class="hw"><span>{gpu}</span></div>
                    {:else}
                      <div class="hw"><span class="none">{t("settings.hardware.none")}</span></div>
                    {/each}
                  </div>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      </section>
    {:else}
      <p class="nothing">{t("settings.nothing")}</p>
    {/each}
  </div>

  {#if showBar}
    <div class="bar" role="status">
      <span class="t"><b>↻</b> {t("settings.restart.bar")}</span>
      {#if busy}<span class="busy">{t("settings.restart.busy")}</span>{/if}
      <button class="later" onclick={() => (laterFor = settings?.speed ?? null)}>{t("settings.restart.later")}</button>
      <button class="btn primary" disabled={busy} onclick={() => run(restartModel)}>{t("settings.restart.now")}</button>
    </div>
  {/if}
</div>

<style>
  .settings {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: 250px 1fr;
    min-height: 0;
    position: relative;
    animation: fade var(--t) var(--ease) both;
  }

  nav {
    display: flex;
    flex-direction: column;
    min-height: 0;
    padding: 0 0 16px;
    background: var(--panel);
    border-right: 1px solid var(--rule);
  }

  .back {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 14px 20px 13px;
    border-bottom: 1px solid var(--rule);
    color: var(--dim);
    text-align: left;
    transition: color var(--t-fast) var(--ease);
  }

  .back:hover {
    color: var(--bright);
  }

  .search {
    margin: 14px 16px;
    border: 1px solid var(--rule-2);
    display: flex;
    align-items: center;
    padding: 6px 10px;
    gap: 8px;
    transition: border-color var(--t-fast) var(--ease);
  }

  .search:focus-within {
    border-color: var(--acid);
  }

  .search input {
    flex: 1;
    min-width: 0;
    border: 0;
    outline: none;
    background: none;
  }

  .search input::placeholder {
    color: var(--faint);
  }

  kbd {
    font: inherit;
    color: var(--faint);
  }

  .go {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: calc(7px * var(--dense)) 20px;
    color: var(--dim);
    text-align: left;
    box-shadow: inset 0 0 0 transparent;
    transition:
      color var(--t-fast) var(--ease),
      background var(--t-fast) var(--ease),
      box-shadow var(--t) var(--ease);
  }

  .go:hover {
    color: var(--text);
    background: var(--hover);
  }

  .go.on {
    color: var(--bright);
    box-shadow: inset 2px 0 0 var(--acid);
  }

  .go i,
  .chg {
    display: inline-block;
    width: 6px;
    height: 6px;
    background: var(--acid);
  }

  .foot {
    margin-top: auto;
    padding: 14px 20px 0;
    border-top: 1px solid var(--rule);
    color: var(--faint);
    font-size: 11.5px;
  }

  .page {
    overflow-y: auto;
    min-height: 0;
    padding: 8px 40px 96px;
  }

  section {
    max-width: 900px;
    padding-top: 26px;
  }

  h2 {
    margin: 0;
    font: 300 22px/1.2 var(--font);
    color: var(--bright);
  }

  section > p {
    margin: 6px 0 0;
    max-width: 640px;
    color: var(--dim);
    font: 13px/1.5 var(--font);
  }

  .rows {
    margin-top: 14px;
    border-top: 1px solid var(--rule);
  }

  .row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 380px);
    gap: 28px;
    padding: calc(16px * var(--dense)) 0;
    border-bottom: 1px solid var(--rule);
    align-items: start;
  }

  .n {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--bright);
    font: 500 13.5px/1.4 var(--font);
  }

  .d {
    margin-top: 3px;
    color: var(--dim);
    font: 12.5px/1.5 var(--font);
  }

  .tag {
    margin-top: 6px;
    font-size: 11px;
    color: var(--acid-text);
  }

  .c {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
    min-width: 0;
  }

  .auto {
    font-size: 11.5px;
    color: var(--faint);
  }

  .auto b {
    color: var(--dim);
    font-weight: 400;
  }

  .value {
    display: flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 4px 12px;
  }

  .value strong {
    font-weight: 500;
    color: var(--bright);
  }

  .value span {
    color: var(--faint);
    font-size: 11.5px;
  }

  .seg {
    display: inline-flex;
    flex-wrap: wrap;
    border: 1px solid var(--rule-2);
  }

  .seg button {
    padding: 5px 12px;
    color: var(--dim);
    border-right: 1px solid var(--rule-2);
    transition:
      color var(--t-fast) var(--ease),
      background var(--t-fast) var(--ease);
  }

  .seg button:last-child {
    border-right: 0;
  }

  .seg button:hover:not(.on) {
    color: var(--bright);
    background: var(--hover);
  }

  .seg button.on {
    background: var(--text);
    color: var(--void);
  }

  .list {
    width: 100%;
    border: 1px solid var(--rule-2);
  }

  .folder,
  .hw {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 10px;
    border-bottom: 1px solid var(--rule);
    color: var(--dim);
    min-width: 0;
  }

  .folder:last-child,
  .hw:last-child {
    border-bottom: 0;
  }

  .hw {
    justify-content: space-between;
  }

  .hw span:first-child {
    color: var(--text);
  }

  .name {
    color: var(--text);
    flex: none;
    max-width: 40%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .path {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    direction: rtl;
    text-align: left;
    color: var(--faint);
    font-size: 11px;
  }

  .access {
    flex: none;
    font-size: 11px;
    padding: 1px 6px;
    border: 1px solid var(--rule-2);
    color: var(--dim);
  }

  .access.auto {
    border-color: var(--acid);
    color: var(--acid-text);
  }

  .access.deny {
    border-color: color-mix(in srgb, var(--red) 55%, var(--rule-2));
    color: var(--red);
  }

  .server {
    display: grid;
    gap: 4px;
    padding: 8px 10px;
    border-bottom: 1px solid var(--rule);
  }

  .server:last-child {
    border-bottom: 0;
  }

  .server-head {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
  }

  .server-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    color: var(--faint);
    font-size: 11.5px;
  }

  .server-error {
    margin: 0;
    max-height: 120px;
    overflow: auto;
    white-space: pre-wrap;
    font: 11px/1.5 var(--mono);
    color: var(--red);
  }

  .dot {
    flex: none;
    width: 6px;
    height: 6px;
    background: var(--faint);
  }

  .dot.ready {
    background: var(--acid);
  }

  .dot.starting {
    background: var(--amber);
  }

  .dot.error {
    background: var(--red);
  }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 0 6px;
    border: 1px solid var(--rule-2);
    font: 11px var(--mono);
    color: var(--dim);
  }

  .rule-form textarea.env {
    flex: 1 1 100%;
    min-width: 0;
    border: 1px solid var(--rule-2);
    background: none;
    padding: 5px 10px;
    outline: none;
    resize: vertical;
    font: 12px var(--mono);
  }

  code.name {
    font-family: var(--mono);
    font-size: 12px;
  }

  .none {
    margin: 0;
    padding: 8px 10px;
    color: var(--faint);
    font: 12.5px/1.5 var(--font);
  }

  .hw .none {
    padding: 0;
  }

  .key {
    display: flex;
    gap: 8px;
    width: 100%;
  }

  .key input {
    flex: 1;
    min-width: 0;
    border: 1px solid var(--rule-2);
    background: none;
    padding: 5px 10px;
    outline: none;
  }

  .key input:focus {
    border-color: var(--acid);
  }

  /* The pattern on its own line: beside the choice and the button it was squeezed to two letters. */
  .rule-form {
    flex-wrap: wrap;
  }

  .rule-form input {
    flex: 1 1 100%;
    font-family: var(--mono);
  }

  .rules {
    display: grid;
    gap: 6px;
    width: 100%;
  }

  .rules textarea {
    width: 100%;
    min-height: 84px;
    resize: vertical;
    border: 1px solid var(--rule-2);
    background: none;
    padding: 7px 10px;
    color: var(--bright);
    font: inherit;
    line-height: 1.5;
    outline: none;
  }

  .rules textarea:focus {
    border-color: var(--acid);
  }

  .rules-foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .swatches {
    display: flex;
    gap: 8px;
  }

  .swatches button {
    width: 26px;
    height: 26px;
    padding: 3px;
    border: 1px solid var(--rule-2);
    transition: border-color var(--t-fast) var(--ease);
  }

  .swatches button.on {
    border-color: var(--text);
  }

  .swatches i {
    display: block;
    width: 100%;
    height: 100%;
  }

  /* each swatch shows its colour as the current theme would draw it */
  i[data-swatch="acid"] {
    background: #d4ff3a;
  }
  i[data-swatch="cyan"] {
    background: #38f2e0;
  }
  i[data-swatch="magenta"] {
    background: #ff3fa4;
  }
  i[data-swatch="amber"] {
    background: #ffb020;
  }
  i[data-swatch="white"] {
    background: #e8e8e8;
  }
  :global(:root[data-theme="light"]) i[data-swatch="acid"] {
    background: #557000;
  }
  :global(:root[data-theme="light"]) i[data-swatch="cyan"] {
    background: #00756b;
  }
  :global(:root[data-theme="light"]) i[data-swatch="magenta"] {
    background: #c0136b;
  }
  :global(:root[data-theme="light"]) i[data-swatch="amber"] {
    background: #8f5600;
  }
  :global(:root[data-theme="light"]) i[data-swatch="white"] {
    background: #1d1f24;
  }

  .nothing {
    padding-top: 30px;
    color: var(--faint);
  }

  .bar {
    position: absolute;
    left: 250px;
    right: 0;
    bottom: 0;
    display: flex;
    align-items: center;
    gap: 18px;
    padding: 12px 40px;
    background: var(--panel);
    border-top: 1px solid var(--acid);
    animation: rise var(--t) var(--ease) both;
  }

  .bar .t b {
    color: var(--acid-text);
    font-weight: 400;
  }

  .busy {
    color: var(--faint);
    font-size: 11.5px;
  }

  .later {
    margin-left: auto;
    color: var(--dim);
    border-bottom: 1px solid var(--rule-2);
  }
</style>
