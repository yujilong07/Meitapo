<script lang="ts">
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import { tick } from "svelte";
  import { t } from "../lib/i18n";
  import { app, notify, send } from "../lib/store.svelte";
  import Composer from "./Composer.svelte";
  import MessageItem from "./MessageItem.svelte";

  let scroller: HTMLDivElement | undefined = $state();
  let stickToBottom = true;

  const messages = $derived(app.current?.messages ?? []);
  const ready = $derived(app.runtime?.phase === "ready");
  const suggestions = [t("chat.suggest.1"), t("chat.suggest.2"), t("chat.suggest.3")];

  // Follow the answer while it streams, unless the user scrolled up to read.
  $effect(() => {
    const last = messages.at(-1);
    void last?.content.length;
    void last?.reasoning.length;
    void messages.length;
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
    {#if messages.length === 0}
      <div class="welcome">
        <div class="logo"><Sparkles size={26} /></div>
        <h1>{t("chat.welcome.title")}</h1>
        <p>{t("chat.welcome.text")}</p>
        <div class="suggestions">
          {#each suggestions as text}
            <button disabled={!ready} onclick={() => suggest(text)}>{text}</button>
          {/each}
        </div>
      </div>
    {:else}
      <div class="messages">
        {#each messages as message (message.id)}
          <MessageItem {message} />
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
    gap: 22px;
  }

  .welcome {
    max-width: 620px;
    margin: 0 auto;
    padding: 12vh 28px 24px;
    text-align: center;
  }

  .logo {
    display: inline-grid;
    place-items: center;
    width: 54px;
    height: 54px;
    border-radius: 16px;
    background: var(--gradient);
    color: var(--on-accent);
    box-shadow: 0 10px 30px rgba(110, 139, 255, 0.35);
  }

  h1 {
    margin: 18px 0 6px;
    font-size: 26px;
    letter-spacing: -0.3px;
  }

  .welcome p {
    margin: 0 0 26px;
    color: var(--muted);
  }

  .suggestions {
    display: grid;
    gap: 8px;
  }

  .suggestions button {
    padding: 11px 16px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border-soft);
    text-align: left;
    color: var(--muted);
    transition:
      background 0.15s,
      color 0.15s,
      border-color 0.15s;
  }

  .suggestions button:hover:not(:disabled) {
    background: var(--surface-2);
    border-color: var(--border);
    color: var(--text);
  }

  .suggestions button:disabled {
    opacity: 0.5;
  }
</style>
