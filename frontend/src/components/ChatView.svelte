<script lang="ts">
  import { tick } from "svelte";
  import { t } from "../lib/i18n";
  import X from "@lucide/svelte/icons/x";
  import Play from "@lucide/svelte/icons/play";
  import { tf } from "../lib/i18n";
  import { app, cancelTask, notify, placeOf, send, startFeature } from "../lib/store.svelte";
  import Composer from "./Composer.svelte";
  import MessageItem from "./MessageItem.svelte";

  let scroller: HTMLDivElement | undefined = $state();
  let stickToBottom = true;

  const messages = $derived(app.current?.messages ?? []);
  // Requests of this chat that wait their turn: not in the chat until they start.
  const queued = $derived(app.tasks.filter((t) => t.chat_id === app.current?.id && t.stage === "queued"));
  const ready = $derived(app.runtime?.phase === "ready");
  const suggestions = [t("chat.suggest.1"), t("chat.suggest.2"), t("chat.suggest.3")];
  const place = $derived(app.current ? placeOf(app.current.id) : {}); // a project's chat starts from it

  // Follow the answer while it streams, unless the user scrolled up to read.
  $effect(() => {
    const last = messages.at(-1);
    void last?.content.length;
    void last?.reasoning.length;
    void messages.length;
    void queued.length;
    if (stickToBottom) tick().then(() => scroller?.scrollTo({ top: scroller.scrollHeight }));
  });

  // Opening another chat jumps to its end.
  $effect(() => {
    void app.current?.id;
    stickToBottom = true;
  });

  function onScroll() {
    if (!scroller) return;
    stickToBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
  }

  function suggest(text: string) {
    send(text).catch((error) => notify(error.message ?? String(error)));
  }
</script>

<section>
  <div class="scroll" bind:this={scroller} onscroll={onScroll}>
    {#if messages.length === 0 && queued.length === 0 && place.project}
      {@const project = place.project}
      <div class="welcome">
        <span class="cap">{project.name} · {project.folder}</span>
        <h1>{place.feature ? place.feature.title : t("project.chat.new")}</h1>
        <p>{tf(place.feature ? "feature.welcome.text" : "project.welcome.text", { folder: project.folder })}</p>
        {#if place.feature}
          {@const feature = place.feature}
          {#if feature.details}<blockquote class="details">{feature.details}</blockquote>{/if}
          <button class="btn primary start" disabled={!ready}
            onclick={() => startFeature(feature).catch((error) => notify(error.message ?? String(error)))}>
            <Play size={14} /> {t("feature.start")}
          </button>
        {/if}
      </div>
    {:else if messages.length === 0 && queued.length === 0}
      <div class="welcome">
        <span class="cap">MEITAPO · {t("app.tagline")}</span>
        <h1>{t("chat.welcome.title")}</h1>
        <p>{t("chat.welcome.text")}</p>
        <div class="suggestions">
          {#each suggestions as text, i}
            <button disabled={!ready} onclick={() => suggest(text)} style:animation-delay={`${80 + i * 60}ms`}>
              <span class="no">{String(i + 1).padStart(2, "0")}</span>
              <span class="text">{text}</span>
              <span class="go">→</span>
            </button>
          {/each}
        </div>
      </div>
    {:else}
      <div class="messages">
        {#each messages as message (message.id)}
          <MessageItem {message} />
        {/each}
        {#each queued as task (task.id)}
          <div class="queued">
            <span class="who">{t("message.who.user")}</span>
            <div class="text">{task.request}</div>
            <div class="state">
              <span class="cap">#{task.number} · {t("task.queued")}</span>
              <button class="icon-btn" title={t("task.cancel")} onclick={() => cancelTask(task.id).catch((e) => notify(String(e)))}>
                <X size={13} />
              </button>
            </div>
          </div>
        {/each}
      </div>
    {/if}
  </div>
  <Composer />
</section>

<style>
  section {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0; /* in a grid row (a project's chat) too: the messages scroll, not the window */
  }

  .scroll {
    flex: 1;
    overflow-y: auto;
    min-height: 0;
  }

  .messages {
    max-width: var(--content);
    margin: 0 auto;
    padding: 28px 28px 12px;
    display: flex;
    flex-direction: column;
  }

  /* a request waiting its turn: the message row it will become, dimmed, with its place */
  .queued {
    display: grid;
    grid-template-columns: 74px 1fr auto;
    gap: 0 16px;
    align-items: start;
    padding: calc(14px * var(--dense)) 0;
    border-top: 1px dashed var(--rule-2);
    animation: rise var(--t-slow) var(--ease) both;
  }

  .queued .who {
    padding-top: 2px;
    font-size: 11.5px;
    color: var(--faint);
  }

  .queued .text {
    font: 14.5px/1.6 var(--font);
    color: var(--dim);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .queued .state {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .queued .cap {
    color: var(--amber);
  }

  .welcome {
    max-width: 640px;
    margin: 0 auto;
    padding: 14vh 28px 24px;
    animation: rise var(--t-slow) var(--ease) both;
  }

  h1 {
    margin: 14px 0 8px;
    font: 300 30px/1.2 var(--font);
    letter-spacing: -0.01em;
    color: var(--bright);
  }

  .welcome p {
    margin: 0 0 30px;
    color: var(--dim);
  }

  .details {
    margin: 0 0 22px;
    padding: 10px 14px;
    border-left: 2px solid var(--rule-2);
    color: var(--text);
    white-space: pre-wrap;
  }

  .suggestions {
    display: grid;
    border-top: 1px solid var(--rule);
  }

  .suggestions button {
    display: grid;
    grid-template-columns: 34px 1fr auto;
    align-items: baseline;
    padding: 13px 4px;
    border-bottom: 1px solid var(--rule);
    text-align: left;
    animation: rise var(--t-slow) var(--ease) both;
    transition:
      background var(--t-fast) var(--ease),
      padding var(--t) var(--ease);
  }

  .no {
    color: var(--faint);
    font-size: 11px;
  }

  .text {
    font-family: var(--font);
    font-size: 14px;
    color: var(--text);
  }

  .go {
    color: var(--faint);
    transform: translateX(-6px);
    opacity: 0;
    transition:
      opacity var(--t) var(--ease),
      transform var(--t) var(--ease);
  }

  .suggestions button:hover:not(:disabled) {
    background: var(--panel);
    padding-left: 10px;
  }

  .suggestions button:hover:not(:disabled) .no,
  .suggestions button:hover:not(:disabled) .go {
    color: var(--acid-text);
  }

  .suggestions button:hover:not(:disabled) .go {
    opacity: 1;
    transform: none;
  }

  .suggestions button:disabled {
    opacity: 0.45;
  }
</style>
