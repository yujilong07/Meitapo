<!-- A project's memory and skills, in a sheet. The memory is what earlier tasks learned about the
     project: the model adds to it only through a change the user approves, and here the user reads,
     edits and deletes its lines. A save here is the user's own approval. The skills are listed; the
     model reads one when a task is that kind of work. -->
<script lang="ts">
  import { ApiError } from "../lib/api";
  import { refusalText, t } from "../lib/i18n";
  import { notify, projectMemory, projectSkills, saveProjectMemory } from "../lib/store.svelte";
  import type { Project, ProjectSkill } from "../lib/types";
  import Sheet from "./ui/Sheet.svelte";

  let { project, onclose }: { project: Project; onclose: () => void } = $props();

  let saved = $state(""); // the memory as the core has it
  let draft = $state(""); // what is in the field
  let path = $state(""); // as shown; the folder until the memory is read
  let exists = $state(false);
  let readable = $state(false); // false when the memory cannot be read here (too big, outside the project)
  let loaded = $state(false);
  let busy = $state(false);
  let error = $state("");
  let skills = $state<ProjectSkill[]>([]);

  const dirty = $derived(draft !== saved);

  function failed(e: unknown) {
    if (e instanceof ApiError) error = refusalText(e.code, e.params, e.message);
    else notify(e);
  }

  // Loads what the project has; a project that changes while this sheet is open is read again.
  $effect(() => {
    const id = project.id;
    loaded = readable = false;
    error = "";
    projectMemory(id)
      .then((memory) => {
        if (id !== project.id) return;
        saved = draft = memory.text;
        path = memory.path;
        exists = memory.exists;
        readable = true;
      })
      .catch(failed)
      .finally(() => {
        if (id === project.id) loaded = true;
      });
    projectSkills(id)
      .then((found) => {
        if (id === project.id) skills = found;
      })
      .catch(failed);
  });

  async function save() {
    if (!dirty || busy || !readable) return;
    busy = true;
    error = "";
    const sent = draft; // what the user typed while it was saved stays in the field
    try {
      const memory = await saveProjectMemory(project.id, sent);
      saved = sent;
      exists = memory.exists;
      path = memory.path;
    } catch (e) {
      failed(e);
    } finally {
      busy = false;
    }
  }

  function revert() {
    draft = saved;
    error = "";
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void save();
    }
  }
</script>

<Sheet title={t("memory.title")} text={t("memory.text")} wide {onclose}>
  <div class="where">{project.name} · <span class="path">{path || project.folder}</span></div>
  {#if error}<div class="err" role="alert">{error}</div>{/if}

  <textarea
    class="inp mono memory"
    rows="12"
    bind:value={draft}
    disabled={!readable}
    spellcheck="false"
    placeholder={loaded ? t("memory.placeholder") : t("memory.loading")}
    aria-label={t("memory.title")}
    onkeydown={keydown}
  ></textarea>
  {#if loaded && readable && !exists}<p class="hint">{t("memory.none")}</p>{/if}

  <h3 class="sub">{t("memory.skills")}</h3>
  {#if skills.length}
    <ul class="skills">
      {#each skills as skill (skill.shown)}
        <li title={skill.shown}><b>{skill.name}</b><span>{skill.description}</span></li>
      {/each}
    </ul>
  {:else if loaded}
    <p class="hint">{t("memory.skills.none")}</p>
  {/if}

  <div class="footer">
    <span class="sp"></span>
    <button class="btn" disabled={!dirty || busy} onclick={revert}>{t("memory.revert")}</button>
    <button class="btn primary" disabled={!dirty || busy || !readable} onclick={save}>{t("memory.save")}</button>
  </div>
</Sheet>

<style>
  .where {
    color: var(--secondary);
    font-size: 12.5px;
    margin-bottom: 8px;
  }

  .path {
    font-family: var(--mono);
  }

  .memory {
    display: block;
    min-height: 200px;
    resize: vertical;
  }

  .hint {
    color: var(--secondary);
    font-size: 13px;
    margin: 6px 0 0;
  }

  .sub {
    font-size: 13px;
    font-weight: 600;
    margin: 18px 0 6px;
  }

  .skills {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 6px;
  }

  .skills li {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 8px 10px;
    border-radius: var(--r-s);
    background: var(--fill);
    font-size: 13px;
  }

  .skills span {
    color: var(--secondary);
  }
</style>
