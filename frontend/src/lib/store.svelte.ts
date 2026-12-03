// The app's state, kept in sync with the core through events.

import { api, connectEvents, initialChat, post } from "./api";
import type {
  AppEvent,
  Chat,
  ChatSummary,
  Review,
  ReviewMode,
  ReviewSummary,
  RuntimeState,
  Settings,
  Speed,
  Task,
  Workspace,
} from "./types";

interface AppState {
  connected: boolean;
  runtime: RuntimeState | null;
  chats: ChatSummary[];
  tasks: Task[]; // every request, oldest first: the queue and what became of each
  current: Chat | null;
  settings: Settings | null;
  mode: "chats" | "board" | "reviews" | "settings";
  task: string | null; // the task open in the board's drawer
  reviews: ReviewSummary[];
  review: Review | null; // the open review; null shows the "new review" form
  notice: string | null; // a transient error to show the user
}

export const app: AppState = $state({
  connected: false,
  runtime: null,
  chats: [],
  tasks: [],
  current: null,
  settings: null,
  mode: "chats",
  task: null,
  reviews: [],
  review: null,
  notice: null,
});

let noticeTimer: ReturnType<typeof setTimeout> | undefined;

export function notify(message: string): void {
  app.notice = message;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => (app.notice = null), 6000);
}

async function refresh(): Promise<void> {
  const state = await api<{
    runtime: RuntimeState;
    chats: ChatSummary[];
    tasks: Task[];
    settings: Settings;
    reviews: ReviewSummary[];
  }>("/state");
  app.runtime = state.runtime;
  app.chats = state.chats;
  app.tasks = state.tasks;
  app.reviews = state.reviews;
  app.settings = state.settings;
  if (app.current) {
    try {
      app.current = await api<Chat>(`/chats/${app.current.id}`);
    } catch {
      app.current = null;
    }
  }
}

function handle(event: AppEvent): void {
  switch (event.type) {
    case "runtime":
      app.runtime = event.state;
      break;
    case "chats":
      app.chats = event.chats;
      break;
    case "settings":
      app.settings = event.settings;
      break;
    case "reviews":
      app.reviews = event.reviews;
      break;
    case "tasks":
      app.tasks = event.tasks;
      break;
    case "review":
      if (app.review?.id === event.review.id) app.review = event.review;
      break;
    case "chat":
      if (app.current?.id === event.chat.id) app.current = event.chat;
      break;
    case "delta": {
      const message = app.current?.id === event.chat_id && app.current.messages.find((m) => m.id === event.message_id);
      if (message) {
        message.content += event.content;
        message.reasoning += event.reasoning;
      }
      break;
    }
    case "message": {
      if (app.current?.id !== event.chat_id) break;
      const index = app.current.messages.findIndex((m) => m.id === event.message.id);
      if (index >= 0) app.current.messages[index] = event.message;
      break;
    }
  }
}

export function start(): () => void {
  if (initialChat) openChat(initialChat).catch(() => undefined);
  return connectEvents(
    handle,
    () => {
      app.connected = true;
      refresh().catch((error) => notify(String(error)));
    },
    () => (app.connected = false),
  );
}

// -- commands ---------------------------------------------------------------

export async function openChat(id: string): Promise<void> {
  app.current = await api<Chat>(`/chats/${id}`);
}

/** A chat to write in: an empty one already there (nothing written, nothing queued) is
 * reused, so "new chat" pressed twice does not leave untitled chats behind. */
export async function newChat(): Promise<void> {
  const waiting = new Set(app.tasks.filter((t) => t.stage === "queued").map((t) => t.chat_id));
  const empty = app.chats.find((c) => c.messages === 0 && !waiting.has(c.id));
  if (empty) await openChat(empty.id);
  else app.current = await post<Chat>("/chats");
}

export async function deleteChat(id: string): Promise<void> {
  await api(`/chats/${id}`, { method: "DELETE" });
  if (app.current?.id === id) app.current = null;
}

export async function send(text: string): Promise<void> {
  if (!app.current) await newChat();
  const chat = app.current!;
  await post(`/chats/${chat.id}/messages`, { text });
}

/** Tasks that want the user: one waiting for an approval, or one that ended with a
 * question nobody answered yet (no later request in its chat). */
export function wanting(tasks: Task[]): Task[] {
  return tasks.filter(
    (task) =>
      task.stage === "waiting" ||
      (task.outcome === "asked" && !tasks.some((later) => later.chat_id === task.chat_id && later.number > task.number)),
  );
}

/** Show a task on the board with its drawer open; its chat is loaded for the steps. */
export async function openTask(id: string): Promise<void> {
  app.mode = "board";
  app.task = id;
  const task = app.tasks.find((t) => t.id === id);
  if (task && app.current?.id !== task.chat_id) await openChat(task.chat_id);
}

export async function cancelTask(id: string): Promise<void> {
  await post(`/tasks/${id}/cancel`);
}

export async function stop(): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/stop`);
}

export async function chooseModel(id: string, quant: string): Promise<void> {
  await post("/runtime/choose", { id, quant });
}

export async function tryCuda(): Promise<void> {
  await post("/runtime/try-cuda");
}

export async function retry(): Promise<void> {
  await post("/runtime/retry");
}

export async function decide(callId: string, decision: "approve" | "reject" | "always"): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/tools/${callId}`, { decision });
}

export async function undoChange(changeId: string): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/changes/${changeId}/undo`);
}

export async function setWorkspaces(workspaces: Workspace[]): Promise<void> {
  app.settings = await api<Settings>("/workspaces", { method: "PUT", body: JSON.stringify({ workspaces }) });
}

/** The native folder picker of the window; falls back to typing a path. */
export async function pickFolder(): Promise<string | null> {
  const bridge = (window as unknown as { pywebview?: { api?: { pick_folder?: () => Promise<string | null> } } }).pywebview;
  if (bridge?.api?.pick_folder) return bridge.api.pick_folder();
  return window.prompt("Folder path") || null;
}

// -- code review ----------------------------------------------------------------

export async function startReview(folder: string, mode: ReviewMode, base: string): Promise<void> {
  app.review = await post<Review>("/reviews", { folder, mode, base: base.trim() || null });
}

export async function openReview(id: string): Promise<void> {
  app.review = await api<Review>(`/reviews/${id}`);
}

export async function deleteReview(id: string): Promise<void> {
  await api(`/reviews/${id}`, { method: "DELETE" });
  if (app.review?.id === id) app.review = null;
}

export async function stopReview(): Promise<void> {
  if (app.review) await post(`/reviews/${app.review.id}/stop`);
}

const findingPath = (findingId: string) => `/reviews/${app.review!.id}/findings/${findingId}/fix`;

export async function proposeFix(findingId: string): Promise<void> {
  await post(findingPath(findingId));
}

export async function decideFix(findingId: string, approve: boolean): Promise<void> {
  await post(`${findingPath(findingId)}/decision`, { approve });
}

export async function undoFix(findingId: string): Promise<void> {
  await post(`${findingPath(findingId)}/undo`);
}

export async function setThinking(thinking: boolean): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ thinking }) });
}

/** A Brave Search API key; "" removes it. */
export async function setSpeed(speed: Speed): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ speed }) });
}

/** Plan and launch the model again so changed settings apply (refused while a task runs). */
export async function restartModel(): Promise<void> {
  await post("/runtime/restart");
}

export async function setSearchKey(key: string): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ search_key: key }) });
}
