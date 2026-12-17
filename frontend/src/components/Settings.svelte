<!-- The settings (docs/design/apple-mockup.html): the sections in a sidebar, each with its
     coloured icon and a highlight that slides to the open one; the open section on the
     right as rounded groups of rows. The search looks through every section at once. A
     setting that differs from its default says "changed", and a click returns it. -->
<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import Bell from "@lucide/svelte/icons/bell";
  import Cpu from "@lucide/svelte/icons/cpu";
  import FileText from "@lucide/svelte/icons/file-text";
  import Folder from "@lucide/svelte/icons/folder";
  import FolderPlus from "@lucide/svelte/icons/folder-plus";
  import HardDrive from "@lucide/svelte/icons/hard-drive";
  import PaletteIcon from "@lucide/svelte/icons/palette";
  import Play from "@lucide/svelte/icons/play";
  import Plug from "@lucide/svelte/icons/plug";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import Search from "@lucide/svelte/icons/search";
  import Shield from "@lucide/svelte/icons/shield";
  import ShieldCheck from "@lucide/svelte/icons/shield-check";
  import Trash2 from "@lucide/svelte/icons/trash-2";
  import X from "@lucide/svelte/icons/x";
  import { onMount, tick, type Component } from "svelte";
  import { ACCENTS, DEFAULT_LOOK, SIZES, applyAppearance, look, setLook as saveLook } from "../lib/appearance.svelte";
  import type { Accent, Appearance, Density, Detail, Language, Theme } from "../lib/appearance.svelte";
  import { chime, type Tune } from "../lib/alerts.svelte";
  import { bytes, memory, speed, tokens } from "../lib/format";
  import { t, tf, tx } from "../lib/i18n";
  import { place } from "../lib/slide";
  import {
    app,
    notify,
    pickFolder,
    restartModel,
    setInstructions,
    setJira,
    setSearchKey,
    addCommandRule,
    addHook,
    addMcpServer,
    forgetMcpTool,
    forgetPull,
    mergePull,
    stopPull,
    removeMcpServer,
    restartMcpServer,
    setMcpEnabled,
    removeCommandRule,
    removeHook,
    setShare,
    setHearing,
    setSpeed,
    setThinking,
    setWorkspaces,
  } from "../lib/store.svelte";
  import type { CommandRule, Hook, JiraPatch, PullWatch, Share, Speed, Workspace } from "../lib/types";
  import Segmented from "./ui/Segmented.svelte";
  import Switch from "./ui/Switch.svelte";

  let { onBack, onChangeModel, section }: { onBack: () => void; onChangeModel: () => void; section?: string } = $props();

  const settings = $derived(app.settings);
  const runtime = $derived(app.runtime);
  const recommended = $derived(runtime?.choices.find((c) => c.recommended));
  const chosen = $derived(runtime?.choices.find((c) => c.id === settings?.main_model?.id));
  const busy = $derived(app.tasks.some((task) => !["done", "stopped"].includes(task.stage)));
  const folders = $derived(settings?.workspaces ?? []);
  const commandRules = $derived(settings?.command_rules ?? []);
  const hooks = $derived(settings?.hooks ?? []);
  // The servers as the settings keep them, with how each runs now (app.mcp, from the core).
  const servers = $derived(
    (settings?.mcp_servers ?? []).map((server) => ({
      ...server,
      run: app.mcp.find((m) => m.name === server.name),
    })),
  );

  // The saved speed or share differs from the one the running model was started with.
  const needsRestart = $derived(
    runtime?.phase === "ready" &&
      !!settings &&
      ((!!runtime.speed && settings.speed !== runtime.speed) || (!!runtime.share && settings.share !== runtime.share)),
  );
  const wanted = $derived(settings ? `${settings.speed}/${settings.share}` : null);
  let laterFor = $state<string | null>(null); // "later" hides the bar until a setting changes again
  const showBar = $derived(needsRestart && laterFor !== wanted);

  // -- what the settings are -------------------------------------------------------------
  // A section holds groups. A group of rows ("rows") is one card of small settings; any
  // other group is one card of its own (a list, a field, a table) with a title and a note.

  type Row = { id: string; changed?: boolean; reset?: () => void };
  type Group = { id: string; rows?: Row[] };
  type Section = { id: string; icon: Component; color: string; groups: Group[] };

  const TUNES: Tune[] = ["chiptune", "music_box", "bell"];
  const tune = $derived<Tune>(settings?.notifications?.tune ?? "chiptune");
  /** A tune picked is heard at once. */
  function pickTune(next: Tune) {
    void chime("done", next);
    run(() => setHearing({ tune: next }));
  }
  /** All three of the tune: done, the user wanted, not all went well. */
  let listening: ReturnType<typeof setTimeout>[] = [];
  function listen() {
    listening.forEach(clearTimeout);
    listening = (["done", "approval", "error"] as const).map((kind, i) => setTimeout(() => void chime(kind, tune), i * 1300));
  }

  const resetLook = <K extends keyof Appearance>(key: K) => () => setLook(key, DEFAULT_LOOK[key]);
  const lookRow = (id: string, key: keyof Appearance): Row => ({
    id,
    changed: look[key] !== DEFAULT_LOOK[key],
    reset: resetLook(key),
  });

  const sections: Section[] = $derived([
    {
      id: "models",
      icon: Cpu,
      color: "#0a84ff",
      groups: [
        {
          id: "main",
          rows: [
            { id: "model" },
            { id: "speed", changed: settings?.speed !== "balanced", reset: () => run(() => setSpeed("balanced")) },
            { id: "share", changed: (settings?.share ?? 100) !== 100, reset: () => run(() => setShare(100)) },
            { id: "thinking", changed: settings?.thinking === true, reset: () => run(() => setThinking(false)) },
          ],
        },
      ],
    },
    { id: "access", icon: Shield, color: "#30b158", groups: [{ id: "folders" }, { id: "commands" }, { id: "hooks" }, { id: "sent" }] },
    { id: "integrations", icon: Plug, color: "#5e5ce6", groups: [{ id: "search" }, { id: "jira" }, { id: "pulls" }, { id: "mcp" }] },
    { id: "instructions", icon: FileText, color: "#f29a12", groups: [{ id: "instructions" }] },
    {
      id: "look",
      icon: PaletteIcon,
      color: "#f0476e",
      groups: [
        {
          id: "look",
          rows: [
            lookRow("theme", "theme"),
            lookRow("accent", "accent"),
            lookRow("detail", "detail"),
            lookRow("density", "density"),
            lookRow("size", "size"),
            lookRow("language", "language"),
            lookRow("motion", "reduce_motion"),
          ],
        },
      ],
    },
    {
      id: "notifications",
      icon: Bell,
      color: "#ff3b30",
      groups: [
        {
          id: "alerts",
          rows: [
            { id: "sound", changed: settings?.notifications?.sound === false, reset: () => run(() => setHearing({ sound: true })) },
            { id: "tune", changed: (settings?.notifications?.tune ?? "chiptune") !== "chiptune", reset: () => pickTune("chiptune") },
          ],
        },
      ],
    },
    { id: "system", icon: HardDrive, color: "#8e8e93", groups: [{ id: "hardware" }, { id: "engine" }] },
  ]);

  // -- which section is shown ------------------------------------------------------------

  let current = $state("models");
  // Opened at a section from elsewhere in the window (the composer, the search).
  const IDS = ["models", "access", "integrations", "instructions", "look", "notifications", "system"];
  $effect.pre(() => {
    if (section && IDS.includes(section)) {
      current = section;
      query = "";
    }
  });
  let query = $state("");
  const q = $derived(query.trim().toLowerCase());

  const named = (key: string) => (tx(key) !== key ? tx(key) : "");
  const words = (section: string, id: string) =>
    [tx(`settings.sec.${section}`), named(`settings.${id}.name`), named(`settings.${id}.desc`)].join(" ").toLowerCase();

  /** The open section, or with a search, every group and row that matches, by section. */
  const shown = $derived.by((): Section[] => {
    if (!q) return sections.filter((s) => s.id === current);
    return sections
      .map((s) => ({
        ...s,
        groups: s.groups
          .map((g) => (g.rows ? { ...g, rows: g.rows.filter((r) => words(s.id, r.id).includes(q)) } : g))
          .filter((g) => (g.rows ? g.rows.length > 0 : words(s.id, g.id).includes(q))),
      }))
      .filter((s) => s.groups.length > 0);
  });

  let nav: HTMLElement | undefined = $state();
  let hl: HTMLElement | undefined = $state();
  let pane: HTMLElement | undefined = $state();
  let search: HTMLInputElement;
  let placed = false;

  // The highlight follows the open section; with a search, no section is open.
  $effect(() => {
    const id = q ? "" : current;
    tick().then(() => {
      place(hl, id ? nav?.querySelector(`[data-s="${id}"]`) : null, !placed);
      placed = true;
    });
  });

  function open(id: string) {
    query = "";
    current = id;
    pane?.scrollTo({ top: 0 });
  }

  function run(action: () => Promise<unknown>) {
    action().catch((error) => notify(error));
  }

  // -- folders and the search key ------------------------------------------------------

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
  const setAccess = (path: string, access: Workspace["access"]) =>
    saveFolders(folders.map((f) => (f.path === path ? { ...f, access } : f)));

  let key = $state("");
  function saveKey(event: SubmitEvent) {
    event.preventDefault();
    if (key.trim()) run(() => setSearchKey(key).then(() => (key = "")));
  }

  // -- Jira (decision 95): a field left empty keeps what is saved; the token is never shown back --
  let jiraSite = $state("");
  let jiraEmail = $state("");
  let jiraToken = $state("");
  let jiraProject = $state("");
  function saveJira(event: SubmitEvent) {
    event.preventDefault();
    const patch: JiraPatch = {};
    if (jiraSite.trim()) patch.site = jiraSite;
    if (jiraEmail.trim()) patch.email = jiraEmail;
    if (jiraToken.trim()) patch.token = jiraToken;
    if (jiraProject.trim()) patch.project = jiraProject;
    if (Object.keys(patch).length === 0) return;
    run(() =>
      setJira(patch).then(() => {
        jiraSite = "";
        jiraEmail = "";
        jiraToken = "";
        jiraProject = "";
      }),
    );
  }
  // -- pull requests Meitapo merges when they are ready (decision 99) --
  // The merge button is for one that waits or stopped for want of facts (no checks, a day of waiting).
  const BY_HAND = ["watching", "no_checks", "gave_up", "merge_failed", "error", "not_logged_in"];
  const pullWords = (pull: PullWatch): string => {
    const base = pull.state === "watching" ? tx(`pullwatch.wait.${pull.waiting || "none"}`) : tx(`pullwatch.state.${pull.state}`);
    return pull.detail && pull.state !== "merged" ? `${base}: ${pull.detail}` : base;
  };
  let asking = $state(""); // the watch whose "merge now" waits for the user's second press
  const removeJira = () => run(() => setJira({ site: "", email: "", token: "", project: "" }));

  // -- command rules (agent/permissions.py): the core checks each pattern ----------------

  let newRule = $state("");
  let newEffect = $state<CommandRule["effect"]>("allow");
  function addRule(event: SubmitEvent) {
    event.preventDefault();
    const pattern = newRule.trim();
    if (pattern) run(() => addCommandRule({ pattern, effect: newEffect, folder: "" }).then(() => (newRule = "")));
  }

  // -- hooks (agent/hooks.py): the core checks each one ----------------------------------

  const EVENTS = ["after_write", "before_command", "task_end"] as const;
  let hookEvent = $state<Hook["event"]>("after_write");
  let hookMatch = $state("");
  let hookCommand = $state("");
  let hookFolder = $state("");
  const hookReady = $derived(
    !!hookCommand.trim() && !!hookFolder.trim() && (hookEvent === "task_end" || !!hookMatch.trim()),
  );
  const pickHookFolder = () =>
    run(async () => {
      const path = await pickFolder(hookFolder);
      if (path) hookFolder = path;
    });
  function addNewHook(event: SubmitEvent) {
    event.preventDefault();
    if (!hookReady) return;
    const hook: Hook = {
      event: hookEvent,
      command: hookCommand.trim(),
      folder: hookFolder.trim(),
      match: hookEvent === "task_end" ? "" : hookMatch.trim(),
    };
    run(() => addHook(hook).then(() => (hookMatch = hookCommand = "")));
  }

  // -- MCP servers ----------------------------------------------------------------------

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

  // -- instructions ---------------------------------------------------------------------

  const INSTRUCTIONS_LENGTH = 4000; // as the core takes them (agent/instructions.py)
  let rules = $state<string | null>(null); // being edited; null: the saved ones are shown
  const rulesText = $derived(rules ?? settings?.instructions ?? "");
  function saveRules() {
    if (rules !== null) run(() => setInstructions(rules!.trim()).then(() => (rules = null)));
  }

  // -- the look: applied at once, kept by the core (a failure to keep it is said) ---------

  function setLook<K extends keyof Appearance>(key: K, value: Appearance[K]): void {
    if (key === "language") return setLanguage(value as Language);
    saveLook(key, value).catch((error) => notify(error));
  }

  function setLanguage(language: Language) {
    if (language === look.language) return;
    // Every text is picked once, at start: reload once the core has kept the choice.
    saveLook("language", language)
      .then(() => location.reload())
      .catch((error) => notify(error));
  }

  // The size slider shows each step at once and keeps the one it is let go at.
  function trySize(value: number) {
    look.size = value;
    applyAppearance();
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

  // Opened at a section (from elsewhere in the window), else at the settings search.
  onMount(() => {
    if (!section) search.focus();
  });

  const SPEEDS: Speed[] = ["fast", "balanced", "quality"];
  const SHARES: Share[] = [100, 75, 50, 25];
  const THEMES: Theme[] = ["system", "light", "dark"];
  const DETAILS: Detail[] = ["full", "brief"];
  const DENSITIES: Density[] = ["normal", "compact"];
  const LANGUAGES: Language[] = ["system", "uk", "en"];

  const model = $derived(runtime?.model ?? null);
  // The build's name as written (the core sends its id, as runtime.py's _BACKEND_NAMES).
  const BACKENDS: Record<string, string> = { cuda: "CUDA", vulkan: "Vulkan", metal: "Metal", rocm: "ROCm" };
  const placement = $derived.by(() => {
    if (!model) return "";
    if (model.cpu_expert_layers)
      return tf("settings.engine.experts", { n: String(model.cpu_expert_layers), m: String(model.total_layers) });
    if (model.placement === "split")
      return tf("settings.engine.split", { n: String(model.gpu_layers), m: String(model.total_layers) });
    return t(model.placement === "gpu" ? "settings.engine.gpu" : "settings.engine.cpu");
  });
</script>

<svelte:window onkeydown={keydown} />

{#snippet changedChip(row: Row)}
  {#if row.changed && row.reset}
    <button class="chg" title={t("settings.reset")} onclick={row.reset}>{t("settings.changed")}</button>
  {/if}
{/snippet}

{#snippet control(row: Row)}
  {#if row.id === "model"}
    <span class="value">{model?.model_name ?? chosen?.name ?? t("settings.model.none")}</span>
    <button class="btn small" onclick={onChangeModel}>{t("settings.model.change")}</button>
  {:else if row.id === "speed"}
    <Segmented options={SPEEDS} value={settings?.speed} label={(v) => tx(`settings.speed.${v}`)} onpick={(v) => run(() => setSpeed(v))} />
  {:else if row.id === "share"}
    <Segmented options={SHARES} value={settings?.share ?? 100} label={(v) => tx(`settings.share.${v}`)} onpick={(v) => run(() => setShare(v))} />
  {:else if row.id === "thinking"}
    <Switch on={settings?.thinking ?? false} label={t("settings.thinking.name")} onchange={(on) => run(() => setThinking(on))} />
  {:else if row.id === "theme"}
    <span class="themes" role="radiogroup" aria-label={t("settings.theme.name")}>
      {#each THEMES as theme (theme)}
        <button class="theme" class:on={look.theme === theme} role="radio" aria-checked={look.theme === theme}
          onclick={() => setLook("theme", theme)}>
          <span class="pv {theme}" aria-hidden="true">
            {#each theme === "system" ? ["light", "dark"] : [theme] as half (half)}
              <span class="half {half}"><span class="a"></span><span class="b"><i></i><i></i><i></i></span></span>
            {/each}
          </span>
          <span class="nm">{tx(`settings.theme.${theme}`)}</span>
        </button>
      {/each}
    </span>
  {:else if row.id === "accent"}
    <span class="swatches" role="radiogroup" aria-label={t("settings.accent.name")}>
      {#each ACCENTS as accent (accent)}
        <button role="radio" aria-checked={look.accent === accent} aria-label={tx(`settings.accent.${accent}`)}
          class:on={look.accent === accent} title={tx(`settings.accent.${accent}`)} data-swatch={accent}
          onclick={() => setLook("accent", accent as Accent)}></button>
      {/each}
    </span>
  {:else if row.id === "detail"}
    <Segmented options={DETAILS} value={look.detail} label={(v) => tx(`settings.detail.${v}`)} onpick={(v) => setLook("detail", v)} />
  {:else if row.id === "density"}
    <Segmented options={DENSITIES} value={look.density} label={(v) => tx(`settings.density.${v}`)} onpick={(v) => setLook("density", v)} />
  {:else if row.id === "size"}
    <span class="slider">
      <span class="small">A</span>
      <input type="range" min={SIZES[0]} max={SIZES.at(-1)} step="1" value={look.size} aria-label={t("settings.size.name")}
        oninput={(e) => trySize(Number(e.currentTarget.value))}
        onchange={(e) => setLook("size", Number(e.currentTarget.value))} />
      <span class="big">A</span>
      <span class="px">{look.size} px</span>
    </span>
  {:else if row.id === "language"}
    <Segmented options={LANGUAGES} value={look.language} label={(v) => tx(`settings.language.${v}`)} onpick={(v) => setLook("language", v)} />
  {:else if row.id === "motion"}
    <Switch on={look.reduce_motion} label={t("settings.motion.name")} onchange={(on) => setLook("reduce_motion", on)} />
  {:else if row.id === "sound"}
    <Switch on={settings?.notifications?.sound ?? true} label={t("settings.sound.name")} onchange={(on) => run(() => setHearing({ sound: on }))} />
  {:else if row.id === "tune"}
    <button class="btn small" onclick={listen}><Play size={12} /> {t("settings.sound.try")}</button>
    <Segmented options={TUNES} value={tune} label={(v) => tx(`settings.tune.${v}`)} onpick={pickTune} />
  {/if}
{/snippet}

{#snippet description(row: Row)}
  {#if row.id === "model"}
    {t("settings.model.desc")}
    {#if recommended}{tf("settings.model.recommended", { name: recommended.name })}{/if}
  {:else if row.id === "speed"}
    {t("settings.speed.desc")}
    {#if runtime?.speed}{tf("settings.speed.running", { speed: tx(`settings.speed.${runtime.speed}`) })}{/if}
  {:else if row.id === "share"}
    {t("settings.share.desc")}
    {#if runtime?.share}{tf("settings.share.running", { share: tx(`settings.share.${runtime.share}`) })}{/if}
  {:else}
    {named(`settings.${row.id}.desc`)}
  {/if}
{/snippet}

{#snippet card(group: Group)}
  {#if group.id === "folders"}
    <div class="rows">
      {#each folders as folder (folder.path)}
        <div class="lrow" title={folder.path}>
          <Folder size={15} />
          <code class="grow path"><span dir="ltr">{folder.path}</span></code>
          <Segmented options={["read", "auto"] as const} value={folder.access} name={t("ws.toggle")}
            label={(v) => (v === "auto" ? t("ws.auto") : t("ws.read"))} onpick={(v) => setAccess(folder.path, v)} />
          <button class="icon-btn" title={t("ws.remove")} aria-label={t("ws.remove")}
            onclick={() => saveFolders(folders.filter((f) => f.path !== folder.path))}><X size={14} /></button>
        </div>
      {:else}
        <p class="none">{t("ws.empty")}</p>
      {/each}
      <div class="addrow">
        {#if app.canPickFolder}
          <span class="grow"></span>
          <button class="btn small" onclick={addFolder}><FolderPlus size={14} /> {t("ws.add")}</button>
        {:else}
          <form class="grow inline" onsubmit={addTyped}>
            <input class="inp mono" placeholder="~/projects/shop" spellcheck="false" bind:value={typed} />
            <button class="btn small" type="submit" disabled={!typed.trim()}><FolderPlus size={14} /> {t("ws.add")}</button>
          </form>
        {/if}
      </div>
    </div>
  {:else if group.id === "commands"}
    <div class="rows">
      {#each commandRules as rule (`${rule.folder}\n${rule.pattern}`)}
        <div class="lrow">
          <button class="rulechip {rule.effect}" title={t("rules.toggle")}
            onclick={() => run(() => addCommandRule({ ...rule, effect: rule.effect === "allow" ? "deny" : "allow" }))}>
            {rule.effect === "allow" ? t("rules.allow") : t("rules.deny")}
          </button>
          <code class="grow">{rule.pattern}</code>
          <span class="where" title={rule.folder || t("rules.everywhere")}><span dir="ltr">{rule.folder || t("rules.everywhere")}</span></span>
          <button class="icon-btn" title={t("rules.remove")} aria-label={t("rules.remove")}
            onclick={() => run(() => removeCommandRule(rule))}><X size={14} /></button>
        </div>
      {:else}
        <p class="none">{t("rules.empty")}</p>
      {/each}
      <form class="addrow" onsubmit={addRule}>
        <Segmented options={["allow", "deny"] as const} value={newEffect}
          label={(v) => (v === "allow" ? t("rules.allow") : t("rules.deny"))} onpick={(v) => (newEffect = v)} />
        <input class="inp mono" placeholder={t("rules.placeholder")} spellcheck="false" maxlength="300" bind:value={newRule} />
        <button class="btn small" type="submit" disabled={!newRule.trim()}>{t("rules.add")}</button>
      </form>
    </div>
  {:else if group.id === "hooks"}
    <div class="rows">
      {#each hooks as hook (`${hook.event}\n${hook.folder}\n${hook.match}\n${hook.command}`)}
        <div class="lrow hookrow">
          <span class="tag">{tx(`hooks.event.${hook.event}`)}</span>
          {#if hook.match}<code class="match">{hook.match}</code><span class="faint">→</span>{/if}
          <code class="grow">{hook.command}</code>
          <span class="where" title={hook.folder}><span dir="ltr">{hook.folder}</span></span>
          <button class="icon-btn" title={t("hooks.remove")} aria-label={t("hooks.remove")}
            onclick={() => run(() => removeHook(hook))}><X size={14} /></button>
        </div>
      {:else}
        <p class="none">{t("hooks.empty")}</p>
      {/each}
      <form class="hookform" onsubmit={addNewHook}>
        <Segmented options={EVENTS} value={hookEvent} name={t("hooks.when")}
          label={(v) => tx(`hooks.event.${v}`)} onpick={(v) => (hookEvent = v)} />
        <div class="addrow">
          {#if hookEvent !== "task_end"}
            <input class="inp mono match" aria-label={tx(`hooks.match.${hookEvent}`)}
              placeholder={tx(`hooks.match.${hookEvent}.placeholder`)} spellcheck="false" maxlength="200" bind:value={hookMatch} />
          {/if}
          <input class="inp mono grow" aria-label={t("hooks.command")}
            placeholder={tx(`hooks.command.${hookEvent}.placeholder`)} spellcheck="false" maxlength="1000" bind:value={hookCommand} />
        </div>
        <div class="addrow">
          {#if app.canPickFolder}
            <code class="grow path faint" title={hookFolder}><span dir="ltr">{hookFolder || t("hooks.folder.none")}</span></code>
            <button class="btn small" type="button" onclick={pickHookFolder}><FolderPlus size={14} /> {t("hooks.folder.pick")}</button>
          {:else}
            <input class="inp mono grow" aria-label={t("hooks.folder")} placeholder="~/projects/shop" spellcheck="false" bind:value={hookFolder} />
          {/if}
          <button class="btn small" type="submit" disabled={!hookReady}>{t("hooks.add")}</button>
        </div>
      </form>
    </div>
  {:else if group.id === "sent"}
    <div class="rows">
      <div class="addrow">
        <span class="grow"></span>
        <button class="btn small" onclick={() => (app.overlay = { kind: "sent" })}><ShieldCheck size={12} /> {t("sent.open")}</button>
      </div>
    </div>
  {:else if group.id === "search"}
    <div class="rows">
      <div class="srow">
        <div class="tx"><b>{t("settings.search.now")}</b></div>
        <span class="tag" class:ac={settings?.search_key_set}>{settings?.search_key_set ? t("search.brave") : t("search.free")}</span>
      </div>
      <div class="addrow">
        {#if settings?.search_key_set}
          <span class="grow"></span>
          <button class="btn small danger" onclick={() => run(() => setSearchKey(""))}>{t("search.key.remove")}</button>
        {:else}
          <form class="grow inline" onsubmit={saveKey}>
            <input class="inp mono" type="password" autocomplete="off" placeholder={t("search.key.placeholder")} bind:value={key} />
            <button class="btn small" type="submit" disabled={!key.trim()}>{t("search.key.save")}</button>
          </form>
        {/if}
      </div>
    </div>
  {:else if group.id === "jira"}
    <div class="rows">
      <div class="srow">
        <div class="tx"><b>{settings?.jira.site || t("jira.none")}</b></div>
        <span class="tag" class:ac={settings?.jira.token_set}>{settings?.jira.token_set ? t("jira.token.set") : t("jira.token.unset")}</span>
      </div>
      <form class="addrow jira-form" onsubmit={saveJira}>
        <input class="inp mono" autocomplete="off" placeholder={settings?.jira.site || t("jira.site.placeholder")} bind:value={jiraSite} />
        <input class="inp" autocomplete="off" placeholder={settings?.jira.email || t("jira.email.placeholder")} bind:value={jiraEmail} />
        <input class="inp mono" type="password" autocomplete="off" placeholder={settings?.jira.token_set ? t("jira.token.keep") : t("jira.token.placeholder")} bind:value={jiraToken} />
        <input class="inp mono" autocomplete="off" placeholder={settings?.jira.project || t("jira.project.placeholder")} bind:value={jiraProject} />
        <div class="actions">
          {#if settings?.jira.token_set}<button class="btn small danger" type="button" onclick={removeJira}>{t("jira.remove")}</button>{/if}
          <button class="btn small" type="submit">{t("jira.save")}</button>
        </div>
      </form>
      <p class="note">{t("jira.hint")}</p>
    </div>
  {:else if group.id === "pulls"}
    <div class="rows">
      {#each app.pulls as pull (pull.id)}
        <div class="pullrow" data-state={pull.state}>
          <div class="tx">
            <b><span class="num">#{pull.number}</span> {pull.title}</b>
            <span class="psub">{pull.repo} · {pull.branch} → {pull.base}</span>
            {#if asking === pull.id && BY_HAND.includes(pull.state)}
              <span class="pstate asking">{tf("pullwatch.merge.ask", { base: pull.base, method: t(`pull.method.${pull.method}`) })}</span>
            {:else}
              <span class="pstate {pull.state}">{pullWords(pull)}</span>
            {/if}
            {#if pull.state === "watching" || pull.ok + pull.pending + pull.failed > 0}
              <span class="psub">{tf("pullwatch.checks", { ok: String(pull.ok), pending: String(pull.pending), failed: String(pull.failed) })}</span>
            {/if}
          </div>
          <div class="pacts">
            {#if asking === pull.id && BY_HAND.includes(pull.state)}
              <button class="btn small" onclick={() => (asking = "")}>{t("sheet.cancel")}</button>
              <button class="btn small primary" onclick={() => { asking = ""; run(() => mergePull(pull.id)); }}>{t("pullwatch.merge.yes")}</button>
            {:else}
              {#if BY_HAND.includes(pull.state)}
                <button class="btn small" onclick={() => (asking = pull.id)}>{t("pullwatch.merge")}</button>
              {/if}
              {#if pull.state === "watching"}
                <button class="btn small" onclick={() => run(() => stopPull(pull.id))}>{t("pullwatch.stop")}</button>
              {:else}
                <button class="btn small danger" onclick={() => run(() => forgetPull(pull.id))}>{t("pullwatch.remove")}</button>
              {/if}
            {/if}
          </div>
        </div>
      {:else}
        <div class="srow"><div class="tx"><span class="psub">{t("pullwatch.none")}</span></div></div>
      {/each}
    </div>
  {:else if group.id === "mcp"}
    <div class="rows">
      {#each servers as server (server.name)}
        {@const state = server.enabled ? (server.run?.state ?? "starting") : "off"}
        <div class="server">
          <div class="sh">
            <i class="dot {state}" aria-hidden="true"></i>
            <b>{server.name}</b>
            <code title={server.command.join(" ")}>{server.command.join(" ")}</code>
            <span class="tag {state === 'ready' ? 'ok' : state === 'error' ? 'no' : state === 'starting' ? 'ac' : ''}">{tx(`mcp.state.${state}`)}</span>
            <Switch on={server.enabled} label={server.enabled ? t("mcp.disable") : t("mcp.enable")}
              onchange={(on) => run(() => setMcpEnabled(server.name, on))} />
            {#if state === "error"}
              <button class="icon-btn" title={t("mcp.restart")} aria-label={t("mcp.restart")}
                onclick={() => run(() => restartMcpServer(server.name))}><RotateCcw size={14} /></button>
            {/if}
            <button class="icon-btn" title={t("mcp.remove")} aria-label={t("mcp.remove")}
              onclick={() => run(() => removeMcpServer(server.name))}><Trash2 size={14} /></button>
          </div>
          {#if state === "ready" && server.run}
            <div class="sl">
              {tf("mcp.tools", { count: String(server.run.tools.length) })}
              {#if server.run.offered < server.run.tools.length}
                · {tf("mcp.offered", { offered: String(server.run.offered), count: String(server.run.tools.length) })}
              {/if}
              {#if server.env_keys.length}· {tf("mcp.env.kept", { keys: server.env_keys.join(", ") })}{/if}
            </div>
          {/if}
          {#if state === "error" && server.run?.error_code}
            <div class="sl">
              {tf(`refusal.${server.run.error_code}`, { program: server.command[0] ?? "", code: String(server.run.exit_code ?? "—") })}
            </div>
            {#if server.run.error}<pre>{server.run.error}</pre>{/if}
          {/if}
          {#if server.allowed.length}
            <div class="sl">
              {t("mcp.allowed")}
              {#each server.allowed as tool (tool)}
                <button class="chipx" title={t("mcp.forget")} onclick={() => run(() => forgetMcpTool(server.name, tool))}>{tool} <X size={11} /></button>
              {/each}
            </div>
          {/if}
        </div>
      {:else}
        <p class="none">{t("mcp.empty")}</p>
      {/each}
      <form class="server add" onsubmit={addServer}>
        <div class="pair">
          <input class="inp" placeholder={t("mcp.name")} spellcheck="false" maxlength="32" bind:value={mcpName} />
          <input class="inp mono" placeholder={t("mcp.command")} spellcheck="false" bind:value={mcpCommand} />
        </div>
        <textarea class="inp mono" rows="2" placeholder={t("mcp.env")} spellcheck="false" bind:value={mcpEnv}></textarea>
        <div class="end">
          <button class="btn small primary" type="submit" disabled={!mcpName.trim() || !mcpCommand.trim()}>{t("mcp.add")}</button>
        </div>
      </form>
    </div>
  {:else if group.id === "instructions"}
    <div class="rows">
      <div class="srow block">
        <textarea class="plain" rows="6" maxlength={INSTRUCTIONS_LENGTH} placeholder={t("settings.instructions.placeholder")}
          value={rulesText} oninput={(e) => (rules = e.currentTarget.value)}></textarea>
      </div>
      <div class="addrow">
        <span class="grow faint count">{rulesText.length} / {INSTRUCTIONS_LENGTH}</span>
        <button class="btn small primary" disabled={rules === null || rules.trim() === (settings?.instructions ?? "")}
          onclick={saveRules}>{t("settings.instructions.save")}</button>
      </div>
    </div>
  {:else if group.id === "hardware" && runtime}
    <div class="rows">
      <table class="tbl">
        <tbody>
          <tr><td>{t("settings.hw.cpu")}</td><td>{runtime.hardware.cpu}</td></tr>
          <tr><td>{t("settings.hw.ram")}</td><td>{memory(runtime.hardware.ram_bytes)}</td></tr>
          {#each runtime.hardware.gpus as gpu, i (i)}
            <tr><td>{t("settings.hw.gpu")}</td><td>{gpu}</td></tr>
          {:else}
            <tr><td>{t("settings.hw.gpu")}</td><td class="faint">{t("settings.hardware.none")}</td></tr>
          {/each}
          {#if runtime.disk_free_bytes != null}
            <tr><td>{t("settings.hw.disk")}</td><td>{tf("settings.hw.free", { n: bytes(runtime.disk_free_bytes) })}</td></tr>
          {/if}
        </tbody>
      </table>
    </div>
  {:else if group.id === "engine" && runtime}
    <div class="rows">
      {#if model}
        <table class="tbl">
          <tbody>
            <tr><td>llama.cpp</td><td>{model.backend ? (BACKENDS[model.backend] ?? model.backend) : t("settings.engine.cpu.build")}</td></tr>
            <tr><td>{t("settings.engine.placement")}</td><td>{placement}</td></tr>
            <tr><td>{t("setup.context")}</td><td>{tokens(model.context)}</td></tr>
            <tr>
              <td>{t("settings.engine.speed")}</td>
              <td>
                {tf("settings.engine.tps", { tps: speed(model.est_decode_tps_empty ?? model.est_decode_tps) })}
                <span class="faint">· {runtime.calibrated ? t("settings.engine.measured") : t("settings.engine.estimated")}</span>
              </td>
            </tr>
          </tbody>
        </table>
      {:else}
        <p class="none">{t("settings.engine.none")}</p>
      {/if}
    </div>
  {/if}
{/snippet}

<div class="settings">
  <nav class="side">
    <button class="back" onclick={onBack}><ArrowLeft size={15} /> {t("settings.back")}</button>
    <label class="search">
      <Search size={14} />
      <input bind:this={search} bind:value={query} placeholder={t("settings.search")} spellcheck="false" />
      <kbd>/</kbd>
    </label>
    <div class="nav" bind:this={nav}>
      <div class="hl" bind:this={hl}></div>
      {#each sections as s (s.id)}
        <button class="item" data-s={s.id} aria-current={!q && current === s.id} onclick={() => open(s.id)}>
          <span class="sicon" style:background={s.color}><s.icon size={13} strokeWidth={2.2} /></span>
          <span class="lb">{tx(`settings.sec.${s.id}`)}</span>
        </button>
      {/each}
    </div>
  </nav>

  <div class="pane" bind:this={pane}>
    {#key q ? "?" : current}
      <div class="inner">
        {#each shown as s (s.id)}
          {#if q}
            <h3>{tx(`settings.sec.${s.id}`)}</h3>
          {:else}
            <h2>{tx(`settings.sec.${s.id}`)}</h2>
            <p class="intro">{tx(`settings.sec.${s.id}.intro`)}</p>
          {/if}
          {#each s.groups as group (group.id)}
            <div class="group">
              {#if group.rows}
                <div class="rows">
                  {#each group.rows as row (row.id)}
                    <div class="srow" class:wide={row.id === "theme" || row.id === "tune"}>
                      <div class="tx">
                        <b>{tx(`settings.${row.id}.name`)}{@render changedChip(row)}</b>
                        <span class="d">{@render description(row)}</span>
                      </div>
                      <div class="ctl">{@render control(row)}</div>
                    </div>
                  {/each}
                </div>
              {:else}
                <h5>{tx(`settings.${group.id}.name`)}</h5>
                {@render card(group)}
                {#if named(`settings.${group.id}.desc`) && group.id !== "hardware"}
                  <p class="note">{named(`settings.${group.id}.desc`)}</p>
                {/if}
                {#if group.id === "search" && !settings?.search_key_set}<p class="note">{t("search.key.hint")}</p>{/if}
              {/if}
            </div>
          {/each}
        {:else}
          <div class="empty"><b>{t("settings.nothing")}</b>{t("settings.nothing.hint")}</div>
        {/each}
      </div>
    {/key}
  </div>

  {#if showBar}
    <div class="restartbar" role="status">
      <span class="grow">
        {t("settings.restart.bar")}
        {#if busy}<span class="faint">{t("settings.restart.busy")}</span>{/if}
      </span>
      <button class="btn small" onclick={() => (laterFor = wanted)}>{t("settings.restart.later")}</button>
      <button class="btn small primary" disabled={busy} onclick={() => run(restartModel)}>{t("settings.restart.now")}</button>
    </div>
  {/if}
</div>

<style>
  .settings {
    position: relative;
    display: grid;
    grid-template-columns: var(--sidebar) minmax(0, 1fr);
    height: 100%;
    min-height: 0;
  }

  /* ---------- the sections ---------- */

  .side {
    display: flex;
    flex-direction: column;
    min-height: 0;
    padding: 12px 10px 10px;
    background: var(--side);
    border-right: 1px solid var(--separator);
  }

  .back {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    height: 30px;
    padding: 0 8px;
    margin-bottom: 8px;
    border-radius: var(--r-s);
    color: var(--secondary);
    transition:
      background-color var(--t-fast),
      color var(--t-fast);
  }

  .back:hover {
    background: var(--hover);
    color: var(--label);
  }

  .search {
    display: flex;
    align-items: center;
    gap: 7px;
    height: 30px;
    padding: 0 9px;
    border-radius: var(--r-s);
    background: var(--fill);
    color: var(--tertiary);
    cursor: text;
    transition: box-shadow var(--t);
  }

  .search:focus-within {
    box-shadow: 0 0 0 3px var(--accent-soft);
  }

  .search input {
    flex: 1;
    min-width: 0;
    border: 0;
    outline: none;
    background: none;
    color: var(--label);
  }

  kbd {
    font-size: 11px;
    color: var(--tertiary);
  }

  .nav {
    position: relative;
    flex: 1;
    margin-top: 14px;
    overflow: auto;
  }

  .hl {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 30px;
    border-radius: var(--r-s);
    background: var(--selected);
    opacity: 0;
    pointer-events: none;
    transition:
      transform var(--t-slow) var(--ease),
      height var(--t-slow) var(--ease),
      opacity var(--t);
  }

  .item {
    position: relative;
    display: flex;
    align-items: center;
    gap: 9px;
    width: 100%;
    height: 32px;
    padding: 0 8px;
    border-radius: var(--r-s);
    text-align: left;
    transition: background-color var(--t-fast);
  }

  .item:hover {
    background: var(--hover);
  }

  .item[aria-current="true"] {
    font-weight: 550;
  }

  .sicon {
    display: grid;
    place-items: center;
    flex: none;
    width: 22px;
    height: 22px;
    border-radius: 6px;
    color: #fff;
  }

  .lb {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* ---------- the open section ---------- */

  .pane {
    position: relative;
    overflow-y: auto;
    min-height: 0;
  }

  .inner {
    max-width: 680px;
    margin: 0 auto;
    padding: 28px 32px 96px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  h2 {
    margin: 0;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.02em;
  }

  h3 {
    margin: 26px 0 0;
    font-size: 15px;
    font-weight: 650;
  }

  h3:first-child {
    margin-top: 0;
  }

  .intro {
    margin: 4px 0 0;
    color: var(--secondary);
    line-height: 1.5;
  }

  .group {
    margin-top: 22px;
  }

  h3 + .group {
    margin-top: 10px;
  }

  h5 {
    margin: 0;
    padding: 0 4px 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
  }

  .note {
    margin: 0;
    padding: 6px 4px 0;
    font-size: 12px;
    line-height: 1.5;
    color: var(--tertiary);
  }

  .rows {
    border-radius: var(--r-l);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
    overflow: hidden;
  }

  .srow {
    display: flex;
    align-items: center;
    gap: 14px;
    min-height: 46px;
    padding: calc(10px * var(--dense)) 14px;
    border-top: 1px solid var(--separator);
  }

  .srow:first-child,
  .rows > :first-child {
    border-top: 0;
  }

  /* the theme previews take the row's width under its name */
  .srow.wide {
    flex-wrap: wrap;
  }

  .srow.wide .tx {
    flex-basis: 100%;
  }

  .srow.block {
    display: block;
  }

  .tx {
    flex: 1;
    min-width: 0;
  }

  .tx b {
    display: flex;
    align-items: center;
    gap: 7px;
    font-weight: 500;
  }

  .tx .d {
    display: block;
    margin-top: 1px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--secondary);
  }

  .tx .d:empty {
    display: none;
  }

  .ctl {
    display: flex;
    align-items: center;
    gap: 10px;
    flex: none;
  }

  .value {
    font-size: 12.5px;
    color: var(--secondary);
    white-space: nowrap;
  }

  .chg {
    height: 18px;
    padding: 0 7px;
    border-radius: 9px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 10.5px;
    font-weight: 600;
    animation: fade var(--t) var(--ease-out) both;
  }

  .chg:hover {
    background: color-mix(in srgb, var(--accent) 20%, transparent);
  }

  /* lists, fields and tables in a card */

  .lrow,
  .addrow {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: calc(8px * var(--dense)) 10px calc(8px * var(--dense)) 14px;
    border-top: 1px solid var(--separator);
    min-width: 0;
  }

  .lrow > :global(svg) {
    flex: none;
    color: var(--accent);
  }

  .addrow {
    padding-right: 14px;
  }

  /* Jira: two fields to a row, the buttons under them (the placeholders show what is saved). */
  .jira-form {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px 10px;
  }

  .jira-form .actions {
    grid-column: 1 / -1;
    display: flex;
    justify-content: flex-end;
    gap: 8px;
  }

  .grow {
    flex: 1;
    min-width: 0;
  }

  .lrow code.grow {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 12.5px;
  }

  /* a long path loses its start, not its end (the folder's own name) */
  .lrow code.path {
    direction: rtl;
    text-align: left;
  }

  .where {
    max-width: 30%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    direction: rtl;
    font-size: 12px;
    color: var(--tertiary);
  }

  .inline {
    display: flex;
    gap: 8px;
  }

  .addrow .inp,
  .inline .inp {
    flex: 1;
    min-width: 0;
    height: 28px;
  }

  .none {
    margin: 0;
    padding: 12px 14px;
    font-size: 12.5px;
    line-height: 1.5;
    color: var(--secondary);
  }

  .count {
    font-size: 12px;
  }

  .faint {
    color: var(--tertiary);
  }

  .hookform {
    display: flex;
    flex-direction: column;
    border-top: 1px solid var(--separator);
    padding-top: calc(8px * var(--dense));
  }
  .hookform > :global(:first-child) {
    margin: 0 14px;
    align-self: flex-start;
  }
  .hookform .addrow {
    border-top: 0;
  }
  .hookform .match {
    flex: 0 0 160px;
  }
  .hookrow .match {
    color: var(--secondary);
  }

  .rulechip {
    display: inline-block;
    flex: none;
    height: 22px;
    line-height: 22px;
    padding: 0 9px;
    border-radius: 11px;
    font-size: 11.5px;
    font-weight: 600;
    transition: filter var(--t-fast);
  }

  .rulechip::first-letter {
    text-transform: uppercase;
  }

  .rulechip:hover {
    filter: brightness(0.95);
  }

  .rulechip.allow {
    background: var(--green-soft);
    color: var(--green);
  }

  .rulechip.deny {
    background: var(--red-soft);
    color: var(--red);
  }

  .tag.ac {
    background: var(--accent-soft);
    color: var(--accent);
  }

  textarea.plain {
    display: block;
    width: 100%;
    min-height: 110px;
    padding: 2px 0;
    border: 0;
    outline: none;
    background: none;
    resize: vertical;
    line-height: 1.5;
  }

  .pullrow {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: calc(10px * var(--dense)) 14px;
    border-top: 1px solid var(--separator);
  }

  .pullrow .tx {
    display: grid;
    gap: 2px;
  }

  .pullrow .num {
    color: var(--secondary);
    font-weight: 400;
    font-family: var(--mono);
  }

  .psub {
    color: var(--secondary);
    font-size: 12px;
  }

  .pstate {
    font-size: 12.5px;
  }

  .pstate.merged {
    color: var(--green);
  }

  .pstate.asking {
    color: var(--orange);
  }

  .pstate.checks_failed,
  .pstate.changes_requested,
  .pstate.conflict,
  .pstate.behind,
  .pstate.head_changed,
  .pstate.merge_failed,
  .pstate.not_logged_in,
  .pstate.error {
    color: var(--red);
  }

  .pstate.no_checks,
  .pstate.gave_up,
  .pstate.closed,
  .pstate.stopped {
    color: var(--orange);
  }

  .pacts {
    display: flex;
    flex: none;
    gap: 8px;
  }

  .server {
    padding: 12px 14px;
    border-top: 1px solid var(--separator);
  }

  .sh {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }

  .sh b {
    font-weight: 600;
  }

  .sh code {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    font-size: 11.5px;
    color: var(--tertiary);
  }

  .sl {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin-top: 6px;
    font-size: 12px;
    color: var(--secondary);
  }

  .server pre {
    margin: 8px 0 0;
    max-height: 140px;
    overflow: auto;
    padding: 8px 10px;
    border-radius: var(--r-s);
    background: var(--red-soft);
    color: var(--red);
    font: 11.5px/1.5 var(--mono);
    white-space: pre-wrap;
  }

  .dot {
    flex: none;
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--tertiary);
  }

  .dot.ready {
    background: var(--green);
  }

  .dot.starting {
    background: var(--orange);
  }

  .dot.error {
    background: var(--red);
  }

  .chipx {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    padding: 0 8px;
    border-radius: 11px;
    background: var(--fill);
    font: 11.5px var(--mono);
    transition:
      background-color var(--t-fast),
      color var(--t-fast);
  }

  .chipx:hover {
    background: var(--red-soft);
    color: var(--red);
  }

  .server.add {
    display: grid;
    gap: 8px;
  }

  .pair {
    display: grid;
    grid-template-columns: 150px minmax(0, 1fr);
    gap: 8px;
  }

  .end {
    display: flex;
    justify-content: flex-end;
  }

  .tbl {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
  }

  .tbl td {
    padding: calc(8px * var(--dense)) 14px;
    border-top: 1px solid var(--separator);
    overflow-wrap: anywhere;
  }

  .tbl tr:first-child td {
    border-top: 0;
  }

  .tbl td:first-child {
    width: 36%;
    color: var(--secondary);
  }

  /* the look's own controls */

  .themes {
    display: flex;
    gap: 16px;
  }

  .theme {
    display: grid;
    justify-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--secondary);
  }

  .theme.on {
    color: var(--label);
    font-weight: 550;
  }

  .theme .nm {
    display: block;
  }

  .theme .nm::first-letter {
    text-transform: uppercase;
  }

  .pv {
    position: relative;
    display: block;
    width: 84px;
    height: 54px;
    border-radius: 9px;
    border: 1px solid var(--separator);
    overflow: hidden;
    transition: box-shadow var(--t) var(--ease-out);
  }

  .theme:hover .pv {
    box-shadow: 0 0 0 3px var(--fill-2);
  }

  .theme.on .pv {
    box-shadow: 0 0 0 3px var(--accent);
  }

  /* a small window: its sidebar and three lines of text; "as the system" is cut across */
  .half {
    position: absolute;
    inset: 0;
    display: grid;
    grid-template-columns: 26px 1fr;
  }

  .system .half.dark {
    clip-path: polygon(100% 0, 100% 100%, 0 100%);
  }

  .half .a {
    background: #ececf0;
  }

  .half .b {
    padding: 8px 6px;
    background: #fff;
  }

  .half .b i {
    display: block;
    height: 5px;
    margin-bottom: 5px;
    border-radius: 3px;
    background: #d9d9de;
  }

  .half .b i:nth-child(2) {
    width: 70%;
  }

  .half .b i:nth-child(3) {
    width: 50%;
  }

  .half.dark .a {
    background: #151517;
  }

  .half.dark .b {
    background: #232326;
  }

  .half.dark .b i {
    background: #3a3a3e;
  }

  .swatches {
    display: flex;
    gap: 10px;
  }

  .swatches button {
    position: relative;
    width: 22px;
    height: 22px;
    padding: 0;
    border-radius: 50%;
    background: var(--sw);
    transition: transform var(--t) var(--ease);
  }

  .swatches button:hover {
    transform: scale(1.1);
  }

  .swatches button.on::after {
    content: "";
    position: absolute;
    inset: -4px;
    border-radius: 50%;
    border: 2px solid var(--sw);
  }

  /* each swatch shows its colour as the current theme draws it (app.css) */
  [data-swatch="blue"] { --sw: #0a6cff; }
  [data-swatch="teal"] { --sw: #0a7f73; }
  [data-swatch="purple"] { --sw: #7a4fe0; }
  [data-swatch="pink"] { --sw: #d42a72; }
  [data-swatch="graphite"] { --sw: #6e6e73; }
  :global(:root[data-theme="dark"]) [data-swatch="blue"] { --sw: #3b8cff; }
  :global(:root[data-theme="dark"]) [data-swatch="teal"] { --sw: #2fd4c0; }
  :global(:root[data-theme="dark"]) [data-swatch="purple"] { --sw: #a988ff; }
  :global(:root[data-theme="dark"]) [data-swatch="pink"] { --sw: #ff6fa8; }
  :global(:root[data-theme="dark"]) [data-swatch="graphite"] { --sw: #a1a1a6; }

  .slider {
    display: flex;
    align-items: center;
    gap: 10px;
    color: var(--secondary);
  }

  .slider .small {
    font-size: 11px;
  }

  .slider .big {
    font-size: 16px;
  }

  .slider input {
    width: 140px;
    accent-color: var(--accent);
  }

  .slider .px {
    width: 40px;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }

  .empty {
    margin: 60px 20px;
    text-align: center;
    color: var(--secondary);
    font-size: 12.5px;
    line-height: 1.5;
  }

  .empty b {
    display: block;
    margin-bottom: 4px;
    font-size: 14px;
    font-weight: 600;
    color: var(--label);
  }

  /* ---------- the restart bar ---------- */

  .restartbar {
    position: absolute;
    left: calc(var(--sidebar) + 50% - var(--sidebar) / 2);
    bottom: 20px;
    z-index: 2;
    display: flex;
    align-items: center;
    gap: 10px;
    width: min(600px, calc(100% - var(--sidebar) - 48px));
    padding: 10px 12px 10px 16px;
    border-radius: var(--r-l);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
    transform: translateX(-50%);
    animation: bar var(--t-slow) var(--ease) both;
  }

  .restartbar .faint {
    display: block;
    font-size: 12px;
  }

  @keyframes bar {
    from {
      opacity: 0;
      transform: translate(-50%, 10px);
    }
  }
</style>
