<!-- Search (Ctrl K): tasks, projects and actions by a few letters; arrows choose, Enter
     opens, Escape closes. -->
<script lang="ts">
  import Activity from "@lucide/svelte/icons/activity";
  import Bell from "@lucide/svelte/icons/bell";
  import Cpu from "@lucide/svelte/icons/cpu";
  import Folder from "@lucide/svelte/icons/folder";
  import FolderPlus from "@lucide/svelte/icons/folder-plus";
  import GitCompare from "@lucide/svelte/icons/git-compare";
  import GitGraph from "@lucide/svelte/icons/git-graph";
  import Palette from "@lucide/svelte/icons/palette";
  import Plug from "@lucide/svelte/icons/plug";
  import Plus from "@lucide/svelte/icons/plus";
  import Search from "@lucide/svelte/icons/search";
  import Settings from "@lucide/svelte/icons/settings";
  import Shield from "@lucide/svelte/icons/shield";
  import ShieldCheck from "@lucide/svelte/icons/shield-check";
  import type { Component } from "svelte";
  import { t } from "../../lib/i18n";
  import { fade, pop } from "../../lib/motion";
  import { go, listed, placeProject, reveal } from "../../lib/nav.svelte";
  import type { Glyph as GlyphKind } from "../../lib/nav.svelte";
  import { app, notify } from "../../lib/store.svelte";
  import Glyph from "./Glyph.svelte";

  let { onclose, onChangeModel }: { onclose: () => void; onChangeModel: () => void } = $props();

  type Hit = { group: string; label: string; sub?: string; icon?: Component; glyph?: GlyphKind; run: () => unknown };

  let query = $state("");
  let at = $state(0);

  const actions = $derived.by((): Hit[] => {
    const group = t("palette.actions");
    const project = placeProject();
    return [
      { group, icon: Plus, label: t("side.new"), run: () => (app.overlay = { kind: "task" }) },
      { group, icon: FolderPlus, label: t("project.new"), run: () => (app.overlay = { kind: "project" }) },
      { group, icon: GitCompare, label: t("project.menu.review"), run: () => (app.overlay = { kind: "review", folder: project?.path ?? "" }) },
      ...(project ? [{ group, icon: GitGraph, label: t("project.menu.history"), run: () => (app.overlay = { kind: "history", project: project.id }) }] : []),
      ...(project ? [{ group, icon: Activity, label: t("project.menu.running"), run: () => (app.overlay = { kind: "running", project: project.id }) }] : []),
      { group, icon: Cpu, label: t("status.model.change"), run: onChangeModel },
      { group, icon: Settings, label: t("settings.open"), run: () => (app.overlay = { kind: "settings" }) },
      { group, icon: Shield, label: t("palette.rules"), run: () => (app.overlay = { kind: "settings", section: "access" }) },
      { group, icon: ShieldCheck, label: t("sent.open"), run: () => (app.overlay = { kind: "sent" }) },
      { group, icon: Plug, label: t("palette.mcp"), run: () => (app.overlay = { kind: "settings", section: "integrations" }) },
      { group, icon: Palette, label: t("palette.look"), run: () => (app.overlay = { kind: "settings", section: "look" }) },
      { group, icon: Bell, label: t("palette.notifications"), run: () => (app.overlay = { kind: "settings", section: "notifications" }) },
    ];
  });

  const hits = $derived.by((): Hit[] => {
    const q = query.trim().toLowerCase();
    const match = (text: string) => !q || text.toLowerCase().includes(q);
    const tasks: Hit[] = listed()
      .filter((item) => match(item.title))
      .sort((a, b) => b.when - a.when)
      .slice(0, 6)
      .map((item) => ({
        group: t("palette.tasks"),
        glyph: item.glyph,
        label: item.title,
        sub: item.project?.name ?? t("place.loose"),
        run: () => reveal(item.key),
      }));
    const projects: Hit[] = app.projects
      .filter((p) => match(p.name))
      .map((p) => ({ group: t("place.projects"), icon: Folder, label: p.name, sub: p.folder, run: () => go(p.id) }));
    return [...tasks, ...projects, ...actions.filter((a) => match(a.label))];
  });

  $effect(() => {
    void query;
    at = 0;
  });

  function run(hit: Hit) {
    onclose();
    Promise.resolve(hit.run()).catch(notify);
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "ArrowDown") at = Math.min(at + 1, hits.length - 1);
    else if (event.key === "ArrowUp") at = Math.max(at - 1, 0);
    else if (event.key === "Enter" && hits[at]) run(hits[at]);
    else if (event.key === "Escape") onclose();
    else return;
    event.preventDefault();
  }

  function scrollTo(node: HTMLElement, on: boolean) {
    const update = (on: boolean) => on && node.scrollIntoView({ block: "nearest" });
    update(on);
    return { update };
  }
</script>

<div class="scrim" role="presentation" onclick={onclose} transition:fade></div>
<div class="palette" role="dialog" aria-modal="true" aria-label={t("side.search")} transition:pop={{ y: 0, scale: 0.97, duration: 280 }}>
  <div class="q">
    <Search size={20} />
    <!-- svelte-ignore a11y_autofocus -->
    <input bind:value={query} autofocus placeholder={t("palette.hint")} onkeydown={keydown} spellcheck="false" aria-label={t("side.search")} />
  </div>
  <div class="res" role="listbox">
    {#each hits as hit, i (i)}
      {#if i === 0 || hits[i - 1].group !== hit.group}<h6>{hit.group}</h6>{/if}
      {@const Icon = hit.icon}
      <button class="r" class:on={i === at} class:sel={i === at} role="option" aria-selected={i === at} onmouseenter={() => (at = i)} onclick={() => run(hit)} use:scrollTo={i === at}>
        {#if hit.glyph}<Glyph kind={hit.glyph} />{:else if Icon}<Icon size={16} />{/if}
        <span class="label">{hit.label}</span>
        {#if hit.sub}<span class="sub">{hit.sub}</span>{/if}
      </button>
    {:else}
      <div class="none">{t("palette.none")}</div>
    {/each}
  </div>
</div>

<style>
  .scrim {
    position: fixed;
    inset: 0;
    z-index: 30;
    background: var(--scrim);
  }

  .palette {
    position: fixed;
    top: 90px;
    left: 50%;
    z-index: 31;
    width: 600px;
    max-width: calc(100vw - 40px);
    margin-left: max(-300px, calc(-50vw + 20px));
    overflow: hidden;
    border-radius: var(--r-l);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
  }

  .q {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 14px 16px;
    border-bottom: 1px solid var(--separator);
    color: var(--tertiary);
  }

  .q input {
    flex: 1;
    border: 0;
    border-radius: 0;
    outline: 0;
    background: none;
    font-size: 16px;
    color: var(--label);
  }

  .res {
    max-height: 380px;
    overflow: auto;
    padding: 6px;
  }

  h6 {
    margin: 0;
    padding: 8px 10px 4px;
    font-size: 11px;
    font-weight: 600;
    color: var(--tertiary);
  }

  .r {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 7px 10px;
    border-radius: 8px;
    text-align: left;
  }

  .label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .sub {
    margin-left: auto;
    padding-left: 12px;
    font-size: 12px;
    color: var(--tertiary);
    white-space: nowrap;
  }

  .r.on {
    background: var(--accent);
    color: var(--on-accent);
  }

  .r.on .sub {
    color: color-mix(in srgb, var(--on-accent) 80%, transparent);
  }

  .none {
    margin: 24px;
    text-align: center;
    color: var(--secondary);
  }
</style>
