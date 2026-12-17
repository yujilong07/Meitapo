<!-- The open conversation: every request, every step the model and Meitapo took in order
     (lib/feed.ts), the answers, and the composer. With nothing written yet, a welcome. -->
<script lang="ts">
  import FilePen from "@lucide/svelte/icons/file-pen";
  import Layers from "@lucide/svelte/icons/layers";
  import OctagonX from "@lucide/svelte/icons/octagon-x";
  import Play from "@lucide/svelte/icons/play";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import Check from "@lucide/svelte/icons/check";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Copy from "@lucide/svelte/icons/copy";
  import { tick } from "svelte";
  import { blocks } from "../../lib/feed";
  import { placeProject, startTask } from "../../lib/nav.svelte";
  import { speed, tokens } from "../../lib/format";
  import { t, tf, tn } from "../../lib/i18n";
  import { app, canRunNext, cancelTask, inQueue, notify, placeOf, resumeTask, runNext, send, startFeature, undoChange } from "../../lib/store.svelte";
  import type { Message } from "../../lib/types";
  import Composer from "../Composer.svelte";
  import CallRow from "./CallRow.svelte";
  import Outcome from "./Outcome.svelte";
  import Plan from "./Plan.svelte";
  import StepRow from "./StepRow.svelte";
  import Supervisor from "./Supervisor.svelte";
  import Text from "./Text.svelte";

  let scroller: HTMLDivElement | undefined = $state();

  const chat = $derived(app.current);
  const mine = $derived(app.tasks.filter((t) => t.chat_id === chat?.id));
  // requests of this chat that wait their turn: not in the chat until they start
  const queued = $derived(mine.filter((t) => t.stage === "queued"));
  // the whole queue, in the order it starts
  const line = $derived(app.tasks.filter((t) => t.stage === "queued").sort(inQueue).map((t) => t.id));
  const busy = $derived(mine.some((t) => t.stage !== "done" && t.stage !== "stopped" && t.stage !== "queued"));
  const feed = $derived(chat ? blocks(chat, queued, busy) : []);
  // The chat's last request that started: stopped or interrupted, it can go on where it stopped.
  const latest = $derived(mine.filter((t) => t.stage !== "queued" && t.started != null).at(-1));
  const halted = $derived(
    !busy && !queued.length && (latest?.outcome === "interrupted" || latest?.outcome === "stopped") ? latest : null,
  );

  const ready = $derived(app.runtime?.phase === "ready");
  const suggestions = [t("chat.suggest.1"), t("chat.suggest.2"), t("chat.suggest.3")];
  const place = $derived(chat ? placeOf(chat.id) : {}); // a project's chat starts from it

  // Follow the work while it goes on, until the user moves up to read. Our own scrolls only go
  // down, so a move up is the user's: a wheel, a touch, the scrollbar. Only the end brings the
  // view back to following. A word that arrives after the user moved up never pulls it down.
  let following = $state(true);
  let lastTop = 0;
  let touchY = 0;

  $effect(() => {
    void feed;
    const last = chat?.messages.at(-1);
    void last?.content.length;
    void last?.reasoning.length;
    if (following) tick().then(() => scroller?.scrollTo({ top: scroller.scrollHeight }));
  });

  // Opening another chat jumps to its end.
  $effect(() => {
    void chat?.id;
    following = true;
    tick().then(() => (lastTop = scroller?.scrollTop ?? 0));
  });

  // Near enough to the end, reached by a move down: text grows while the user scrolls, so
  // the end is never reached exactly.
  const NEAR_END = 48;

  // A move up that ends away from the end is the user's. The browser also moves the view when
  // the text re-wraps (a pane is dragged): it clamps to the end, and that is no move away from it.
  function onScroll() {
    if (!scroller) return;
    const top = scroller.scrollTop;
    const gap = scroller.scrollHeight - top - scroller.clientHeight;
    if (top < lastTop && gap > NEAR_END) following = false;
    else if (top >= lastTop && gap <= NEAR_END) following = true;
    lastTop = top;
  }

  // A pane changes width: the text re-wraps, and a view that follows stays at the end.
  $effect(() => {
    if (!scroller) return;
    const view = scroller;
    const resized = new ResizeObserver(() => {
      if (following) view.scrollTop = view.scrollHeight;
    });
    resized.observe(view);
    return () => resized.disconnect();
  });

  // The user's hand is seen before the scroll it makes, so no word lands in between.
  function onWheel(event: WheelEvent) {
    if (event.deltaY < 0) following = false;
  }

  function onTouchStart(event: TouchEvent) {
    touchY = event.touches[0]?.clientY ?? 0;
  }

  function onTouchMove(event: TouchEvent) {
    const y = event.touches[0]?.clientY ?? touchY;
    if (y > touchY) following = false; // the finger moves down: the text moves up
    touchY = y;
  }

  function toEnd() {
    following = true;
  }

  // a long request (a pasted specification) folds to its start
  const LONG = 14;
  let unfolded = $state<Record<string, boolean>>({});

  let copied = $state("");
  async function copy(message: Message) {
    await navigator.clipboard.writeText(message.content);
    copied = message.id;
    setTimeout(() => (copied = ""), 1500);
  }

  const host = (url: string) => {
    try {
      return new URL(url).hostname.replace(/^www\./, "");
    } catch {
      return url;
    }
  };

  function act(run: () => Promise<unknown>) {
    run().catch((error) => notify(error));
  }
</script>

<section>
  <div class="scroll" role="region" aria-label={t("feed.label")} bind:this={scroller} onscroll={onScroll} onwheel={onWheel} ontouchstart={onTouchStart} ontouchmove={onTouchMove}>
    {#if chat && feed.length}
      <div class="feed">
        {#each feed as b (b.key)}
          {#if b.kind === "user"}
            {@const lines = b.text.split("\n")}
            {@const long = lines.length > LONG && !unfolded[b.key]}
            <div class="me">
              <div>
                {long ? lines.slice(0, LONG).join("\n") + "…" : b.text}
                {#if long}<button class="unfold" onclick={() => (unfolded[b.key] = true)}>{tn("act.more", lines.length)}</button>{/if}
              </div>
            </div>
          {:else if b.kind === "text"}
            <Text message={b.message} />
          {:else if b.kind === "rows"}
            <div class="tl">
              {#each b.rows as r (r.key)}
                {#if r.kind === "call"}<CallRow call={r.call} />{:else}<StepRow row={r} />{/if}
              {/each}
            </div>
          {:else if b.kind === "plan"}
            <Plan steps={b.steps} carried={b.carried} />
          {:else if b.kind === "supervisor"}
            <Supervisor message={b.message} />
          {:else if b.kind === "hint"}
            {@const d = b.message.detail}
            <div class="runhint">
              {t("message.run_hint")}
              <code>cd {d.folder} && {d.command}</code>
              {#if d.url}<span class="open">{t("message.run_hint.open")} <code class="inline">{d.url}</code></span>{/if}
            </div>
          {:else if b.kind === "outcome"}
            <Outcome outcome={b.outcome} />
          {:else if b.kind === "changes"}
            <div class="card changes">
              <div class="h">
                <span class="ic"><FilePen size={16} /></span>
                <span class="tt"><b>{tn("talk.changed", b.calls.length)}</b><span>{t("talk.changed.sub")}</span></span>
              </div>
              <div class="files">
                {#each b.calls as c (c.change?.id)}
                  {@const change = c.change!}
                  <div class="file">
                    <code>{change.path}</code>
                    <span class="plus">+{change.added}</span>{#if change.removed}<span class="minus">−{change.removed}</span>{/if}
                    {#if change.status === "applied"}
                      <button class="btn small" onclick={() => act(() => undoChange(change.id))}><Undo2 size={12} />{t("tool.undo")}</button>
                    {:else}
                      <span class="undone">{t("act.undone")}</span>
                    {/if}
                  </div>
                {/each}
              </div>
            </div>
          {:else if b.kind === "sources"}
            <div class="sources">
              {#each b.urls as url (url)}<span class="src" title={url}><i>{host(url).charAt(0).toUpperCase()}</i>{host(url)}</span>{/each}
            </div>
          {:else if b.kind === "meta"}
            {@const s = b.message.stats!}
            <div class="meta">
              <span>
                {speed(s.decode_tps)} {t("message.stats.speed")} · {tokens(s.generated_tokens)} {t("message.stats.tokens")}{#if s.cached_tokens}{" · "}{tokens(s.cached_tokens)} {t("message.stats.cached")}{/if}
              </span>
              <button onclick={() => copy(b.message)}>
                {#if copied === b.message.id}<Check size={12} />{t("message.copied")}{:else}<Copy size={12} />{t("message.copy")}{/if}
              </button>
            </div>
          {:else if b.kind === "queued"}
            {@const task = b.task}
            <div class="card quiet">
              <div class="h">
                <span class="ic"><Layers size={16} /></span>
                <span class="tt"><b>{tf("talk.queued", { n: String(line.indexOf(task.id) + 1) })}</b><span>{t(task.message_id ? "talk.queued.resume.sub" : "talk.queued.sub")}</span></span>
              </div>
              <div class="acts">
                {#if line.indexOf(task.id) > 0 && canRunNext(task, app.tasks)}
                  <button class="btn" onclick={() => act(() => runNext(task.id))}>{t("task.next")}</button>
                {/if}
                <button class="btn" onclick={() => act(() => cancelTask(task.id))}>{t("task.cancel")}</button>
              </div>
            </div>
          {/if}
        {/each}
        {#if halted}
          {@const task = halted}
          {@const why = task.outcome === "interrupted" ? "interrupted" : "stopped"}
          <div class="card">
            <div class="h">
              <span class="ic bad"><OctagonX size={16} /></span>
              <span class="tt"><b>{t(`talk.${why}`)}</b><span>{t(`talk.${why}.sub`)}</span></span>
            </div>
            <div class="acts">
              <button class="btn primary" disabled={!ready} onclick={() => act(() => resumeTask(task.id))}><Play size={13} />{t("talk.resume")}</button>
            </div>
          </div>
        {/if}
      </div>
    {:else if app.sel?.startsWith("chat:") && !chat}
      <!-- the chat chosen is loading: no welcome flashes in between -->
    {:else if place.project}
      {@const project = place.project}
      <div class="welcome">
        <span class="cap">{project.name} · {project.folder}</span>
        <h1>{place.feature ? place.feature.title : t("project.chat.new")}</h1>
        <p>{tf(place.feature ? "feature.welcome.text" : "project.welcome.text", { folder: project.folder })}</p>
        {#if place.feature}
          {@const feature = place.feature}
          {#if feature.details}<blockquote>{feature.details}</blockquote>{/if}
          <button class="btn primary" disabled={!ready} onclick={() => act(() => startFeature(feature))}><Play size={13} />{t("feature.start")}</button>
        {/if}
      </div>
    {:else}
      <div class="welcome">
        <h1>{t("chat.welcome.title")}</h1>
        <p>{t("chat.welcome.text")}</p>
        <div class="suggestions">
          {#each suggestions as text, i (i)}
            <button disabled={!ready} onclick={() => act(() => (chat ? send(text) : startTask(text, placeProject()?.id ?? null)))} style:animation-delay={`${60 + i * 50}ms`}>{text}</button>
          {/each}
        </div>
      </div>
    {/if}
  </div>
  {#if !following && feed.length}
    <div class="tailbar"><button class="tail" onclick={toEnd}><ChevronDown size={14} />{t("feed.tail")}</button></div>
  {/if}
  <Composer />
</section>

<style>
  section {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }

  .scroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
  }

  /* zero height, between the conversation and the composer: the pill floats above the composer */
  .tailbar {
    position: relative;
    height: 0;
  }

  .tail {
    position: absolute;
    left: 50%;
    bottom: 12px;
    z-index: 2;
    display: flex;
    align-items: center;
    gap: 5px;
    height: 30px;
    padding: 0 13px 0 10px;
    border-radius: 15px;
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow);
    font-size: 12.5px;
    color: var(--label);
    transform: translateX(-50%);
    animation: rise var(--t) var(--ease) both;
    transition: transform var(--t-fast) var(--ease);
  }

  .tail:hover {
    transform: translateX(-50%) translateY(-1px);
  }

  .tail:active {
    transform: translateX(-50%) scale(0.98);
  }

  .feed {
    max-width: 760px;
    margin: 0 auto;
    padding: 22px 24px 30px;
  }

  .me {
    display: flex;
    justify-content: flex-end;
    margin: 4px 0 calc(18px * var(--dense));
    animation: rise var(--t-slow) var(--ease) both;
  }

  .me div {
    max-width: 80%;
    padding: 9px 14px;
    border-radius: var(--r-xl);
    background: var(--fill);
    font-size: 14px;
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .unfold {
    display: block;
    margin-top: 6px;
    font-size: 12px;
    color: var(--accent);
  }

  .tl {
    margin: 2px 0 12px;
  }

  .runhint {
    margin: 0 0 14px;
    padding: 10px 14px;
    border: 1px solid var(--separator);
    border-radius: var(--r-m);
    font-size: 12.5px;
    color: var(--secondary);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .runhint > code {
    display: block;
    margin-top: 6px;
    font: 12.5px var(--mono);
    color: var(--label);
    user-select: all;
    overflow-wrap: anywhere;
  }

  .runhint .open {
    display: block;
    margin-top: 6px;
  }

  .runhint .inline {
    font: 12.5px var(--mono);
    color: var(--label);
    user-select: all;
  }

  /* cards: outcomes that need room */
  .card {
    margin: 6px 0 14px;
    padding: 14px 16px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  .card.quiet {
    padding: 10px 14px;
    background: none;
    box-shadow: none;
  }

  .h {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  .ic {
    flex: none;
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border-radius: 8px;
    background: var(--fill);
    color: var(--secondary);
  }

  .changes .ic {
    background: var(--green-soft);
    color: var(--green);
  }

  .ic.bad {
    background: var(--red-soft);
    color: var(--red);
  }

  .tt {
    flex: 1;
    min-width: 0;
  }

  .tt b {
    display: block;
    font-weight: 600;
  }

  .tt span {
    font-size: 12px;
    color: var(--secondary);
  }

  .acts {
    display: flex;
    flex-wrap: wrap;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 12px;
  }

  .files {
    margin-top: 8px;
  }

  .file {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 0;
    border-top: 1px solid var(--separator);
    font-size: 12px;
  }

  .file code {
    flex: 1;
    min-width: 0;
    font: 12.5px var(--mono);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .plus {
    color: var(--green);
    font: 12px var(--mono);
  }

  .minus {
    color: var(--red);
    font: 12px var(--mono);
  }

  .undone {
    color: var(--tertiary);
  }

  .sources {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin: -2px 0 14px;
  }

  .src {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 26px;
    padding: 0 10px;
    border-radius: 13px;
    background: var(--fill);
    color: var(--secondary);
    font-size: 12px;
  }

  .src i {
    display: grid;
    place-items: center;
    width: 16px;
    height: 16px;
    border-radius: 4px;
    background: var(--card);
    color: var(--label);
    font-size: 10px;
    font-style: normal;
    font-weight: 700;
  }

  .meta {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: -4px 0 18px;
    font-size: 11.5px;
    color: var(--tertiary);
  }

  .meta button {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 2px 4px;
    border-radius: 5px;
    color: var(--tertiary);
  }

  .meta button:hover {
    color: var(--label);
    background: var(--fill);
  }

  .welcome {
    max-width: 560px;
    margin: 0 auto;
    padding: 16vh 24px 24px;
    text-align: center;
    animation: rise var(--t-slow) var(--ease) both;
  }

  .cap {
    font-size: 12px;
    color: var(--secondary);
  }

  h1 {
    margin: 8px 0 6px;
    font-size: 22px;
    font-weight: 650;
    letter-spacing: -0.01em;
  }

  .welcome p {
    margin: 0 0 22px;
    color: var(--secondary);
  }

  blockquote {
    margin: 0 0 18px;
    padding: 10px 14px;
    border-radius: var(--r-m);
    background: var(--fill);
    text-align: left;
    white-space: pre-wrap;
  }

  .suggestions {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .suggestions button {
    padding: 11px 14px;
    border-radius: var(--r-m);
    background: var(--card);
    border: 1px solid var(--separator);
    box-shadow: var(--shadow);
    font-size: 13.5px;
    text-align: left;
    animation: rise var(--t-slow) var(--ease) both;
    transition:
      transform var(--t-fast) var(--ease),
      border-color var(--t-fast) var(--ease);
  }

  .suggestions button:hover:not(:disabled) {
    border-color: var(--accent);
  }

  .suggestions button:active:not(:disabled) {
    transform: scale(0.99);
  }

  .suggestions button:disabled {
    opacity: 0.5;
  }
</style>
