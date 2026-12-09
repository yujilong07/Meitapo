<!-- The model store: models for this computer (the catalog, judged here), a search of
     Hugging Face (any GGUF model, judged from its header without downloading it), and what
     is installed. Downloads run beside the working model; choosing one restarts with it.
     What the running build and model say (a CUDA offer, a model run instead) is here too. -->
<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import CircleAlert from "@lucide/svelte/icons/circle-alert";
  import Cpu from "@lucide/svelte/icons/cpu";
  import Download from "@lucide/svelte/icons/download";
  import FileUp from "@lucide/svelte/icons/file-up";
  import Gpu from "@lucide/svelte/icons/gpu";
  import MemoryStick from "@lucide/svelte/icons/memory-stick";
  import Search from "@lucide/svelte/icons/search";
  import Trash from "@lucide/svelte/icons/trash-2";
  import X from "@lucide/svelte/icons/x";
  import { untrack } from "svelte";
  import EngineNotes from "./EngineNotes.svelte";
  import SubstituteWarning from "./SubstituteWarning.svelte";
  import Segmented from "./ui/Segmented.svelte";
  import { bytes, memory, speed, tokens } from "../lib/format";
  import { refusalText, t, tf } from "../lib/i18n";
  import {
    app, chooseModel, notify, pickModelFile, storeCancel, storeDownload, storeImport, storeInstalled, storeOffer,
    storeRecommended, storeRemove, storeSearch,
  } from "../lib/store.svelte";
  import type { Download as Loading, Fit, Listing, Offer } from "../lib/types";

  let { onClose }: { onClose: () => void } = $props();

  type Tab = "for_you" | "search" | "installed";
  // Models another app keeps: removed in that app (Meitapo would find them again).
  const OTHER_APPS = ["ollama", "lmstudio", "hf-cache"];
  const TABS: readonly Tab[] = ["for_you", "search", "installed"];
  let tab = $state<Tab>("for_you");

  const runtime = $derived(app.runtime!);
  const running = $derived(runtime.model);

  // -- lists ------------------------------------------------------------------------
  let recommended = $state<Offer[] | null>(null);
  let installed = $state<Offer[] | null>(null);
  let failed = $state<string | null>(null);

  async function load(which: Tab) {
    failed = null;
    try {
      if (which === "for_you") recommended = await storeRecommended();
      if (which === "installed") installed = await storeInstalled();
    } catch (error) {
      failed = message(error);
    }
  }

  $effect(() => {
    if (tab === "for_you" && recommended === null) load("for_you");
    if (tab === "installed" && installed === null) load("installed");
  });

  // A download that finished changes what is installed: read the lists again (and the
  // model shown open in the search).
  let finished = $state(0);
  $effect(() => {
    const done = app.downloads.filter((d) => d.status === "done").length;
    if (done !== finished) {
      finished = done;
      recommended = null;
      installed = null;
      offers = {};
      untrack(() => {
        if (tab !== "search") load(tab);
        if (open !== null) judge(open);
      });
    }
  });

  // -- search -----------------------------------------------------------------------
  let query = $state("");
  let results = $state<Listing[] | null>(null);
  let searching = $state(false);
  let open = $state<string | null>(null); // the repo shown with its quantisations
  let offers = $state<Record<string, Offer | "loading" | { error: string }>>({});

  async function search(event?: Event) {
    event?.preventDefault();
    searching = true;
    failed = null;
    try {
      results = await storeSearch(query);
    } catch (error) {
      failed = message(error);
    } finally {
      searching = false;
    }
  }

  async function show(repo: string) {
    open = open === repo ? null : repo;
    if (open !== null && !offers[repo]) await judge(repo);
  }

  async function judge(repo: string) {
    offers[repo] = "loading";
    try {
      offers[repo] = await storeOffer(repo);
    } catch (error) {
      offers[repo] = { error: message(error) };
    }
  }

  // -- one model ----------------------------------------------------------------------
  // The quantisation shown for each model: the user's pick, else one installed, else the recommended one.
  let picked = $state<Record<string, string>>({});
  const shown = (o: Offer): Fit | undefined =>
    o.fits.find((f) => f.quant === picked[o.model_id]) ??
    o.fits.find((f) => f.installed) ??
    o.fits.find((f) => f.recommended) ??
    o.fits[0];
  const loading = (o: Offer, f: Fit): Loading | undefined =>
    app.downloads.find((d) => d.status === "running" && d.quant === f.quant && d.repo === o.repo);
  // The store knows of a model being started too (the installed list); else the one running.
  const inUse = (o: Offer, f: Fit) =>
    o.in_use ?? (running?.model_id === o.model_id && running?.quant === f.quant);

  function placement(f: Fit): string {
    if (!f.fits) return tf("store.fit.no", { n: memory(f.needed_bytes) });
    if (f.cpu_expert_layers) return tf("store.fit.experts", { n: String(f.cpu_expert_layers), m: String(f.total_layers) });
    if (f.placement === "split") return tf("store.fit.split", { n: String(f.gpu_layers), m: String(f.total_layers) });
    return t(f.placement === "gpu" ? "store.fit.gpu" : "store.fit.cpu");
  }

  function params(o: Offer): string {
    return o.params_b >= 1 ? `${o.params_b.toFixed(o.params_b >= 10 ? 0 : 1)}B` : `${Math.round(o.params_b * 1000)}M`;
  }

  async function install(o: Offer, f: Fit) {
    if (!o.repo) return;
    try {
      await storeDownload(o.repo, f.quant);
    } catch (error) {
      notify(error);
    }
  }

  async function use(o: Offer, f: Fit) {
    try {
      await chooseModel(o.model_id, f.quant);
      onClose();
    } catch (error) {
      notify(error);
    }
  }

  let confirmRemove = $state<string | null>(null);
  async function remove(o: Offer, f: Fit) {
    const key = `${o.model_id}|${f.quant}`;
    if (confirmRemove !== key) {
      confirmRemove = key;
      return;
    }
    confirmRemove = null;
    try {
      await storeRemove(o.model_id, f.quant);
      installed = null;
      recommended = null;
      load(tab);
    } catch (error) {
      notify(error);
    }
  }

  // -- a GGUF file the user has: the window's dialog, else a typed path ----------------
  let importPath = $state("");
  let importing = $state(false);
  let imported = $state<string | null>(null); // the name of the model just added

  async function addFile(path: string | null) {
    if (!path?.trim()) return;
    importing = true;
    imported = null;
    try {
      const added = await storeImport(path);
      importPath = "";
      imported = added.name;
      installed = null;
      recommended = null;
      load("installed");
    } catch (error) {
      notify(error);
    } finally {
      importing = false;
    }
  }

  const chooseFile = async () => addFile(await pickModelFile().catch((e) => (notify(e), null)));

  function importTyped(event: Event) {
    event.preventDefault();
    addFile(importPath);
  }

  function message(error: unknown): string {
    const e = error as { code?: string; params?: Record<string, string>; message?: string };
    return refusalText(e.code ?? "", e.params ?? {}, e.message ?? String(error));
  }

  const running_downloads = $derived(app.downloads.filter((d) => d.status === "running"));
  const recent = $derived(app.downloads.filter((d) => d.status === "failed").slice(-3));

  function keydown(event: KeyboardEvent) {
    if (event.key === "Escape") onClose();
  }
</script>

<svelte:window onkeydown={keydown} />

{#snippet card(o: Offer)}
  {@const f = shown(o)}
  <article class="card" class:dim={!!f && !f.fits}>
    <header>
      <div class="title">
        <b>{o.name}</b>
        <span class="faint">{[params(o), o.repo].filter(Boolean).join(" · ")}</span>
      </div>
      <span class="tags">
        {#if o.top}<span class="tag ac">{t("setup.recommended")}</span>{/if}
        {#if f?.installed}<span class="tag">{t("setup.installed")}</span>{/if}
        {#if o.source && OTHER_APPS.includes(o.source)}<span class="tag">{t(`app.from.${o.source}` as never)}</span>{/if}
        {#if o.source === "local"}<span class="tag">{t("store.source.local")}</span>{/if}
      </span>
    </header>
    {#if f}
      <div class="fit" class:no={!f.fits}>
        {#if f.placement === "cpu"}<Cpu size={14} />{:else if f.fits}<Gpu size={14} />{:else}<CircleAlert size={14} />{/if}
        <span>{placement(f)}</span>
      </div>
      {#if f.fits}
        <div class="nums">
          <span title={t("store.speed.hint")}>
            {f.measured ? "" : "~"}{speed(f.est_decode_tps)} {t("unit.tps")}
            <span class="faint">{f.measured ? t("settings.engine.measured") : t("settings.engine.estimated")}</span>
          </span>
          <span>{t("setup.context")} {tokens(f.context)}</span>
          <span>{t("setup.size")} {bytes(f.size_bytes)}</span>
        </div>
      {/if}
      <div class="row">
        {#if o.fits.length > 1}
          <label class="quant" title={t("store.quant.hint")}>
            <span class="faint">{t("store.quant")}</span>
            <select value={f.quant} onchange={(e) => (picked[o.model_id] = (e.currentTarget as HTMLSelectElement).value)}>
              {#each o.fits as q (q.quant)}
                <option value={q.quant}>{q.quant} · {bytes(q.size_bytes)}{q.recommended ? ` · ${t("store.quant.best")}` : q.fits ? "" : ` · ${t("store.quant.nofit")}`}</option>
              {/each}
            </select>
          </label>
        {:else}
          <span class="faint">{f.quant}</span>
        {/if}
        <span class="sp"></span>
        {#if loading(o, f)}
          {@const busy = loading(o, f)!}
          <div class="progress">
            <div class="bar"><i style:width={busy.total ? `${(100 * busy.done) / busy.total}%` : "0%"}></i></div>
            <small>{bytes(busy.done)} / {bytes(busy.total)}</small>
            <button class="btn small" onclick={() => storeCancel(busy.id).catch(notify)}>{t("store.cancel")}</button>
          </div>
        {:else if f.installed}
          {#if inUse(o, f)}
            <span class="ok"><Check size={14} /> {t("store.in_use")}</span>
          {:else}
            {#if o.source && OTHER_APPS.includes(o.source)}
              <span class="faint" title={tf(`store.${o.source}.managed.title` as never, { name: o.name })}>{t(`store.${o.source}.managed` as never)}</span>
            {:else if o.managed !== undefined}
              {@const key = `${o.model_id}|${f.quant}`}
              <button class="btn small" class:danger={confirmRemove === key} onclick={() => remove(o, f)}>
                <Trash size={13} />
                {confirmRemove === key ? t("store.remove.confirm") : o.managed ? t("store.remove") : t("store.unlist")}
              </button>
            {/if}
            {#if o.main}
              <button class="btn small primary" disabled={!f.fits} onclick={() => use(o, f)}>{t("store.use")}</button>
            {/if}
          {/if}
        {:else if o.repo}
          <button class="btn small primary" disabled={!f.fits} onclick={() => install(o, f)}>
            <Download size={13} /> {tf("store.install", { size: bytes(f.size_bytes) })}
          </button>
        {/if}
      </div>
    {/if}
  </article>
{/snippet}

<div class="layer">
  <div class="box" role="dialog" aria-modal="true" aria-labelledby="store-title">
    <button class="icon-btn close" title={t("setup.close")} aria-label={t("setup.close")} onclick={onClose}><X size={17} /></button>
    <h1 id="store-title">{t("store.title")}</h1>
    <div class="hw" aria-label={t("setup.hardware")}>
      <span><Cpu size={14} />{runtime.hardware.cpu}</span>
      <span><MemoryStick size={14} />{memory(runtime.hardware.ram_bytes)} {t("setup.ram")}</span>
      {#each runtime.hardware.gpus as gpu, i (i)}
        {@const vram = runtime.hardware.gpu_vram_bytes?.[i]}
        <span><Gpu size={14} />{gpu}{#if vram}<span class="mem">· {memory(vram)} {t("setup.vram")}</span>{/if}</span>
      {/each}
    </div>
    <SubstituteWarning />

    <Segmented options={TABS} value={tab} label={(v) => t(`store.tab.${v}` as never)} onpick={(v) => (tab = v)} name={t("store.title")} />

    {#if running_downloads.length || recent.length}
      <div class="downloads" aria-live="polite">
        {#each running_downloads as d (d.id)}
          <div class="dl">
            <Download size={14} /><span class="name">{d.name} <span class="faint">{d.quant}</span></span>
            <div class="bar"><i style:width={d.total ? `${(100 * d.done) / d.total}%` : "0%"}></i></div>
            <small>{bytes(d.done)} / {bytes(d.total)}</small>
            <button class="btn small" onclick={() => storeCancel(d.id).catch(notify)}>{t("store.cancel")}</button>
          </div>
        {/each}
        {#each recent as d (d.id)}
          <div class="dl failed">
            <CircleAlert size={14} /><span class="name">{d.name} <span class="faint">{d.quant}</span></span>
            <span>{refusalText(d.error_code ?? "market.failed", {}, t("store.status.failed"))}</span>
          </div>
        {/each}
      </div>
    {/if}

    {#if failed}<p class="problem"><CircleAlert size={15} /> {failed}</p>{/if}

    <div class="list">
      {#if tab === "for_you"}
        <p class="lead">{t("store.for_you.lead")}</p>
        <p class="lead small">
          {#if runtime.reviewer}
            {tf("store.reviewer", {
              name: runtime.reviewer.name,
              how: t(runtime.reviewer.alongside ? "store.reviewer.alongside" : "store.reviewer.swap"),
            })}
          {:else}{t("store.reviewer.none")}{/if}
        </p>
        <EngineNotes />
        {#if recommended === null}
          <div class="wait"><span class="spinner"></span>{t("store.loading")}</div>
        {:else}
          {#each recommended as o (o.model_id)}{@render card(o)}{/each}
        {/if}
      {:else if tab === "installed"}
        <div class="import">
          <p class="lead small">{t("store.import.lead")}</p>
          {#if app.canPickFolder}
            <button class="btn small" disabled={importing} onclick={chooseFile}><FileUp size={13} /> {t("store.import.choose")}</button>
          {:else}
            <form class="search" onsubmit={importTyped}>
              <FileUp size={15} />
              <input bind:value={importPath} placeholder={t("store.import.placeholder")} aria-label={t("store.import.placeholder")} />
              <button class="btn small primary" disabled={importing || !importPath.trim()}>{t("store.import.add")}</button>
            </form>
          {/if}
          {#if imported}<span class="ok" aria-live="polite"><Check size={14} /> {tf("store.import.done", { name: imported })}</span>{/if}
        </div>
        {#if installed === null}
          <div class="wait"><span class="spinner"></span>{t("store.loading")}</div>
        {:else if installed.length === 0}
          <p class="lead">{t("store.installed.empty")}</p>
        {:else}
          {#each installed as o (o.model_id + o.fits[0]?.quant)}{@render card(o)}{/each}
        {/if}
      {:else}
        <form class="search" onsubmit={search}>
          <Search size={15} />
          <input bind:value={query} placeholder={t("store.search.placeholder")} aria-label={t("store.tab.search")} />
          <button class="btn small primary" disabled={searching}>{t("store.search.go")}</button>
        </form>
        {#if searching}
          <div class="wait"><span class="spinner"></span>{t("store.searching")}</div>
        {:else if results === null}
          <p class="lead">{t("store.search.lead")}</p>
        {:else if results.length === 0}
          <p class="lead">{t("store.search.empty")}</p>
        {:else}
          {#each results as r (r.repo)}
            {@const offer = offers[r.repo]}
            <div class="result">
              <button class="hit" aria-expanded={open === r.repo} onclick={() => show(r.repo)}>
                <b>{r.repo}</b>
                <span class="faint">
                  {[tf("store.downloads_n", { n: r.downloads.toLocaleString() }), r.license].filter(Boolean).join(" · ")}
                </span>
              </button>
              {#if open === r.repo}
                {#if r.gated}
                  <p class="problem"><CircleAlert size={15} /> {t("store.gated")}</p>
                {:else if offer === "loading" || offer === undefined}
                  <div class="wait"><span class="spinner"></span>{t("store.judging")}</div>
                {:else if "error" in offer}
                  <p class="problem"><CircleAlert size={15} /> {offer.error}</p>
                {:else}
                  {@render card(offer)}
                {/if}
              {/if}
            </div>
          {/each}
        {/if}
      {/if}
    </div>
  </div>
</div>

<style>
  .layer {
    position: fixed;
    inset: 0;
    z-index: 30;
    display: grid;
    place-items: center;
    padding: 24px;
    background: var(--scrim);
    animation: fade var(--t) var(--ease-out) both;
  }

  .box {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: 14px;
    width: min(760px, 100%);
    max-height: min(820px, calc(100vh - 48px));
    padding: 24px 26px 20px;
    border-radius: var(--r-xl);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow-l);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .close {
    position: absolute;
    top: 14px;
    right: 14px;
  }

  h1 {
    margin: 0;
    font-size: 1.35em;
    font-weight: 650;
    letter-spacing: -0.01em;
  }

  .hw {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 14px;
    color: var(--text-2);
    font-size: 0.9em;
  }

  .hw span {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }

  .hw .mem {
    font-weight: 600;
  }

  .list {
    display: flex;
    flex-direction: column;
    gap: 10px;
    overflow: auto;
    padding: 2px;
    margin: 0 -2px;
  }

  .lead {
    margin: 0;
    color: var(--text-2);
  }

  .lead.small {
    font-size: 0.9em;
  }

  .card {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 14px 16px;
    border-radius: var(--r-l);
    border: 1px solid var(--separator);
    background: var(--window);
    transition: border-color var(--t) var(--ease);
  }

  .card:hover {
    border-color: var(--separator-strong, var(--separator));
  }

  .card.dim {
    opacity: 0.72;
  }

  .card header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
  }

  .title {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }

  .title .faint {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .tags {
    display: flex;
    gap: 6px;
    flex-shrink: 0;
  }

  .tag {
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.8em;
    background: var(--fill);
    color: var(--text-2);
  }

  .tag.ac {
    background: var(--accent-soft, var(--fill));
    color: var(--accent);
  }

  .fit {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--text-2);
  }

  .fit.no {
    color: var(--warn, var(--text-2));
  }

  .nums {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 16px;
    font-size: 0.9em;
    color: var(--text-2);
    font-variant-numeric: tabular-nums;
  }

  .row {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }

  .sp {
    flex: 1;
  }

  .quant {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 0.9em;
  }

  select {
    font: inherit;
    padding: 4px 8px;
    border-radius: var(--r-s, 6px);
    border: 1px solid var(--separator);
    background: var(--card);
    color: inherit;
  }

  .ok {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--accent);
    font-size: 0.9em;
  }

  .faint {
    color: var(--text-3, var(--text-2));
    font-size: 0.9em;
  }

  .progress {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 260px;
  }

  .bar {
    flex: 1;
    height: 5px;
    border-radius: 999px;
    background: var(--fill);
    overflow: hidden;
  }

  .bar i {
    display: block;
    height: 100%;
    background: var(--accent);
    border-radius: inherit;
    transition: width var(--t) var(--ease);
  }

  .downloads {
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 10px 12px;
    border-radius: var(--r-l);
    background: var(--fill);
  }

  .dl {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.92em;
  }

  .dl .name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 40%;
  }

  .dl.failed {
    color: var(--warn, var(--text-2));
  }

  .search {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 6px 6px 12px;
    border-radius: var(--r-l);
    border: 1px solid var(--separator);
    background: var(--window);
  }

  .import {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
    margin-bottom: 4px;
  }

  .import .search {
    align-self: stretch;
  }

  .search input {
    flex: 1;
    border: 0;
    outline: 0;
    background: none;
    font: inherit;
    color: inherit;
  }

  .result {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .hit {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    padding: 10px 12px;
    border-radius: var(--r-l);
    border: 1px solid transparent;
    background: none;
    color: inherit;
    font: inherit;
    text-align: left;
    cursor: pointer;
    transition: background var(--t) var(--ease);
  }

  .hit:hover,
  .hit[aria-expanded="true"] {
    background: var(--fill);
  }

  .problem {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0;
    color: var(--warn, var(--text-2));
  }

  .wait {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 12px 0;
    color: var(--text-2);
  }
</style>
