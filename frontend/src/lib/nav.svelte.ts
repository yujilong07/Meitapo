// What the window shows and where the user is (decision 46): the sidebar's places, the
// list of a place, the open task. A task in the list is a chat (its latest request says
// where it is) or a review; a chat belongs to a project, or to none.

import { api, initialChat, post } from "./api";
import { lang, t, tf, toolText, tx } from "./i18n";
import { app, cancelledEarly, inQueue, notify, onReveal, wanting } from "./store.svelte";
import type { Chat, ChatSummary, Project, Review, ReviewSummary, Task } from "./types";

/** A place in the sidebar: what waits for the user, what runs, a project (its id), or the
 * chats of no project. */
export type Place = "waits" | "runs" | "loose" | string;

/** How a task's row marks it (the glyphs of the design). */
export type Glyph = "waiting" | "asked" | "working" | "queued" | "new" | "done" | "failed" | "reported" | "review" | "chat";

export type Group = "wait" | "work" | "queue" | "new" | "done";

export interface Item {
  key: string; // "chat:<id>" or "review:<id>"
  kind: "chat" | "review";
  id: string;
  title: string;
  project: Project | null;
  glyph: Glyph;
  group: Group;
  why: string; // one line: why it is where it is
  tone: "" | "want" | "bad" | "run";
  when: number; // seconds: since when it runs, or when it finished
  task: Task | null; // the chat's latest request
  review: ReviewSummary | null;
}

const FAILED = ["error", "interrupted", "stopped"];
const ACTIVE = ["queued", "running", "checking", "reviewing", "waiting"];

export const chatKey = (id: string) => `chat:${id}`;
export const reviewKey = (id: string) => `review:${id}`;

/** The project a review's folder belongs to (both are shown the same way, ~/...). */
function projectOfFolder(folder: string): Project | null {
  return app.projects.find((p) => folder === p.folder || folder.startsWith(`${p.folder}/`)) ?? null;
}

function chatItem(chat: ChatSummary, latest: Task | null, wants: Set<string>, queue: Task[]): Item | null {
  const project = app.projects.find((p) => p.id === chat.project) ?? null;
  const feature = project?.features.find((f) => f.chat_id === chat.id);
  const base = { key: chatKey(chat.id), kind: "chat" as const, id: chat.id, title: chat.title || t("chat.untitled"), project, task: latest, review: null };
  if (!latest) {
    if (feature && !feature.done) return { ...base, glyph: "new", group: "new", why: t("list.why.new"), tone: "", when: feature.created };
    if (chat.messages === 0) return null; // a chat nothing was written in yet
    return { ...base, glyph: project ? "done" : "chat", group: "done", why: "", tone: "", when: chat.updated };
  }
  const when = latest.finished ?? latest.started ?? latest.created;
  if (latest.stage === "waiting") {
    const step = latest.step ? `${toolText(latest.step.tool).toLowerCase()} ${latest.step.subject}`.trim() : "";
    return { ...base, glyph: "waiting", group: "wait", why: step ? tf("list.why.allow", { what: step }) : t("board.wants.approval"), tone: "want", when };
  }
  if (wants.has(latest.id)) return { ...base, glyph: "asked", group: "wait", why: t("board.outcome.asked"), tone: "want", when };
  if (latest.stage === "queued") {
    const at = queue.findIndex((task) => task.id === latest.id) + 1;
    return { ...base, glyph: "queued", group: "queue", why: tf("list.why.queued", { n: String(at) }), tone: "", when: latest.created };
  }
  if (latest.stage === "running" || latest.stage === "checking" || latest.stage === "reviewing") {
    const why =
      latest.stage === "checking"
        ? t("list.why.checking")
        : latest.stage === "reviewing"
          ? t("list.why.reviewing")
          : latest.step
            ? `${toolText(latest.step.tool)} ${latest.step.subject}`.trim()
            : t("list.why.thinking");
    return { ...base, glyph: "working", group: "work", why, tone: "run", when: latest.started ?? latest.created };
  }
  // Finished: an answer, an honest report, or stopped on the way.
  const outcome = latest.outcome;
  const glyph: Glyph = FAILED.includes(outcome)
    ? "failed"
    : outcome === "reported" || outcome === "rejected"
      ? "reported"
      : outcome === "asked"
        ? "done"
        : project || latest.steps
          ? "done"
          : "chat";
  const why = outcome === "asked" ? t("board.outcome.asked.answered") : outcome && outcome !== "answered" ? tx(`board.outcome.${outcome}`) : "";
  return { ...base, glyph, group: "done", why, tone: FAILED.includes(outcome) ? "bad" : "", when };
}

function reviewItem(review: ReviewSummary): Item {
  const running = review.status === "running";
  const why = running
    ? t("list.why.review.running")
    : review.status === "error"
      ? t("list.why.review.error")
      : review.status === "stopped"
        ? tf("list.why.review.stopped", { n: String(review.findings) })
        : tf("list.why.review.done", { n: String(review.findings), files: String(review.files) });
  const target = review.target.base ? `${tx(`review.mode.${review.target.mode}`)} · ${review.target.base}` : tx(`review.mode.${review.target.mode}`);
  return {
    key: reviewKey(review.id),
    kind: "review",
    id: review.id,
    title: tf("list.review.title", { target }),
    project: projectOfFolder(review.repo),
    glyph: running ? "working" : review.status === "error" ? "failed" : "review",
    group: running ? "work" : "done",
    why,
    tone: running ? "run" : review.status === "error" ? "bad" : "",
    when: review.created,
    task: null,
    review,
  };
}

/** The request that says where a chat is: one under way (an approval it waits for stays
 * in sight when a follow-up is queued), else one waiting its turn, else the newest. A
 * request the user took out of the queue counts only when there is no other (one the app
 * closed on before it started does count: it was interrupted). */
function placing(tasks: Task[]): Task | null {
  const newest = (list: Task[]) => list.reduce<Task | null>((a, b) => (!a || b.number > a.number ? b : a), null);
  return (
    newest(tasks.filter((t) => ["running", "checking", "reviewing", "waiting"].includes(t.stage))) ??
    newest(tasks.filter((t) => t.stage === "queued")) ??
    newest(tasks.filter((t) => !cancelledEarly(t))) ??
    newest(tasks)
  );
}

/** Every task the window can show. */
const all = $derived.by((): Item[] => {
  const byChat = new Map<string, Task[]>();
  for (const task of app.tasks) byChat.set(task.chat_id, [...(byChat.get(task.chat_id) ?? []), task]);
  const latest = new Map([...byChat].map(([chat, tasks]) => [chat, placing(tasks)] as const));
  const wants = new Set(wanting(app.tasks).map((task) => task.id));
  const queue = app.tasks.filter((task) => task.stage === "queued");
  const out: Item[] = [];
  for (const chat of app.chats) {
    const item = chatItem(chat, latest.get(chat.id) ?? null, wants, queue);
    if (item) out.push(item);
  }
  for (const review of app.reviews) out.push(reviewItem(review));
  return out;
});

export function listed(): Item[] {
  return all;
}

/** The tasks of a place. */
export function itemsOf(place: Place, all: Item[] = listed()): Item[] {
  if (place === "waits") return all.filter((item) => item.group === "wait");
  if (place === "runs") return all.filter((item) => item.group === "wait" || item.group === "work" || item.group === "queue");
  if (place === "loose") return all.filter((item) => !item.project);
  return all.filter((item) => item.project?.id === place);
}

export const GROUPS: Group[] = ["wait", "work", "queue", "new", "done"];

/** A place's tasks by group, in the order each group reads: what waits and runs first, the
 * queue in its order, the finished newest first. */
export function grouped(list: Item[]): { group: Group; items: Item[] }[] {
  return GROUPS.map((group) => {
    const of = list.filter((item) => item.group === group);
    if (group === "queue") of.sort((a, b) => (a.task && b.task ? inQueue(a.task, b.task) : 0));
    else of.sort((a, b) => b.when - a.when);
    return { group, items: of };
  }).filter((g) => g.items.length > 0);
}

/** Unfinished tasks of a project (its badge in the sidebar). */
export function openCount(projectId: string, all: Item[] = listed()): number {
  return all.filter((item) => item.project?.id === projectId && item.group !== "done").length;
}

// -- times ----------------------------------------------------------------------

const clock = new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit" });
const date = new Intl.DateTimeFormat(lang, { day: "numeric", month: "short" });
const minutes = new Intl.NumberFormat(lang, { style: "unit", unit: "minute", unitDisplay: "short" });
const hours = new Intl.NumberFormat(lang, { style: "unit", unit: "hour", unitDisplay: "short" });

function dayStart(offset = 0): number {
  const day = new Date();
  day.setHours(0, 0, 0, 0);
  day.setDate(day.getDate() - offset);
  return day.getTime() / 1000;
}

/** When, in a row: how long it has run for what is under way, else the time of day, or the
 * date for an earlier day. */
export function stamp(item: Item): string {
  if ((item.group === "wait" && item.glyph !== "asked") || item.group === "work") {
    const spent = Math.max(0, Date.now() / 1000 - item.when);
    return spent < 3600 ? minutes.format(Math.max(1, Math.round(spent / 60))) : hours.format(Math.round(spent / 3600));
  }
  if (item.group === "queue" || item.group === "new") return "";
  return item.when >= dayStart() ? clock.format(item.when * 1000) : date.format(item.when * 1000);
}

/** The day a finished task is listed under. */
export function day(item: Item): "today" | "yesterday" | "earlier" {
  return item.when >= dayStart() ? "today" : item.when >= dayStart(1) ? "yesterday" : "earlier";
}

// -- the pipeline of the open task -------------------------------------------------

export type StageMark = "" | "on" | "wait" | "done" | "bad" | "skip";
export const STAGES = ["queued", "running", "checking", "supervisor", "done"] as const;

/** Each stage of the pipeline for a request: queue, execution, check, review, done. */
export function stageMarks(task: Task): StageMark[] {
  const waitingIn = task.stage === "waiting" ? (task.waiting_in ?? "running") : null;
  if (task.stage === "queued") return ["on", "", "", "", ""];
  if (task.stage === "running" || waitingIn === "running") return ["done", waitingIn ? "wait" : "on", "", "", ""];
  if (task.stage === "checking" || waitingIn === "checking") return ["done", "done", waitingIn ? "wait" : "on", "", ""];
  if (task.stage === "reviewing") return ["done", "done", task.checked ? "done" : "skip", "on", ""];
  const failed = FAILED.includes(task.outcome);
  const run: StageMark = failed && !task.checked && !task.reviewed ? "bad" : "done";
  const check: StageMark = task.checked ? (task.outcome === "reported" ? "bad" : "done") : run === "bad" ? "" : "skip";
  const review: StageMark = task.reviewed ? (task.outcome === "rejected" ? "bad" : "done") : run === "bad" || check === "bad" ? "" : "skip";
  const end: StageMark = [run, check, review].includes("bad") || failed ? "" : "done";
  return ["done", run, check, review, end];
}

// -- moving around ------------------------------------------------------------------

/** Open a task: its chat or review is loaded; a later click wins over an earlier load. */
export async function select(key: string | null): Promise<void> {
  app.sel = key;
  if (!key) {
    app.current = null;
    app.review = null;
    return;
  }
  const [kind, id] = key.split(":");
  if (kind === "chat") {
    app.review = null;
    if (app.current?.id === id) return;
    app.current = null; // nothing is sent to the chat left while the new one loads
    let chat: Chat;
    try {
      chat = await api<Chat>(`/chats/${id}`);
    } catch (error) {
      if (app.sel === key) app.sel = null; // never a blank pane that silently takes no messages
      throw error;
    }
    if (app.sel === key) app.current = chat;
  } else {
    app.current = null;
    const review = await api<Review>(`/reviews/${id}`);
    if (app.sel === key) app.review = review;
  }
}

/** Go to a place: the open task stays if it is there, else the first of the place opens. */
export function go(place: Place, key?: string): Promise<void> {
  app.nav = place;
  app.view = "list";
  const list = itemsOf(place);
  if (key) return select(key);
  if (app.sel && list.some((item) => item.key === app.sel)) return Promise.resolve();
  const first = grouped(list)[0]?.items[0];
  return select(first?.key ?? null);
}

/** Show a task where it lives: its project, or the chats of no project. */
export function reveal(key: string): Promise<void> {
  const item = all.find((i) => i.key === key);
  return go(item?.project?.id ?? "loose", key);
}

// A click on a task's system notification: the core sends the chat, the task is shown.
onReveal((chatId) => {
  reveal(chatKey(chatId)).catch(notify);
});

/** The project a task lives in, if any. */
export function placeOfKey(key: string | null): Project | null {
  return all.find((item) => item.key === key)?.project ?? null;
}

/** The project of the place shown, if it is a project. */
export function placeProject(): Project | null {
  return app.projects.find((p) => p.id === app.nav) ?? null;
}

/** Shows a task's chat that was just made, in its place. */
export function showTask(chat: Chat, projectId: string | null): void {
  app.nav = projectId ?? "loose";
  app.view = "list";
  app.sel = chatKey(chat.id);
  app.current = chat;
}

/** A new task: a new chat (in a project, or of its own) with the request sent, then opened.
 * While the model works on something else, the request waits in the queue. */
export async function startTask(text: string, projectId: string | null): Promise<void> {
  const chat = projectId ? await post<Chat>(`/projects/${projectId}/chats`) : await post<Chat>("/chats");
  showTask(chat, projectId); // open it before the request is sent, so the core's events about it land on it
  await post(`/chats/${chat.id}/messages`, { text });
  const now = await api<Chat>(`/chats/${chat.id}`);
  if (app.sel === chatKey(chat.id)) app.current = now;
}

/** Where the window opens: the chat the address names, else what waits for the user, else
 * the place of the latest work. */
export function chooseStart(): Promise<void> {
  if (initialChat && app.chats.some((c) => c.id === initialChat)) return reveal(chatKey(initialChat));
  if (all.some((item) => item.group === "wait")) return go("waits");
  const latest = [...all].sort((a, b) => b.when - a.when)[0];
  return go(latest?.project?.id ?? "loose", latest?.key);
}

/** After the core changed the lists: a place or task that is gone is left. */
export function keepPlace(): void {
  if (!["waits", "runs", "loose"].includes(app.nav) && !app.projects.some((p) => p.id === app.nav)) app.nav = "loose";
  if (app.sel && !all.some((item) => item.key === app.sel)) {
    const [kind, id] = app.sel.split(":");
    // A chat just made has no row until the core lists it: it stays open (a deleted one is
    // closed by deleteChat itself).
    if (kind === "chat" && app.current?.id === id) return;
    void select(null);
  }
}
