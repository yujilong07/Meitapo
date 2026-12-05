// The app's state, kept in sync with the core through events.

import { ApiError, api, connectEvents, initialChat, post } from "./api";
import { refusalText } from "./i18n";
import type {
  AppEvent,
  Chat,
  ChatSummary,
  CommandRule,
  Feature,
  McpStatus,
  Project,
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
  mode: "projects" | "chats" | "board" | "reviews" | "settings";
  task: string | null; // the task open in the board's drawer
  projects: Project[];
  project: string | null; // the open project; null shows the "new project" form
  projectView: "overview" | "board" | "chat"; // what the open project shows
  reviews: ReviewSummary[];
  review: Review | null; // the open review; null shows the "new review" form
  notice: string | null; // a transient error to show the user
  canPickFolder: boolean; // the window can show its folder dialog (not in a browser tab)
  mcp: McpStatus[]; // the MCP servers, as they run now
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
  projects: [],
  project: null,
  projectView: "overview",
  reviews: [],
  review: null,
  notice: null,
  canPickFolder: false,
  mcp: [],
});

let noticeTimer: ReturnType<typeof setTimeout> | undefined;

/** Say something went wrong: an error from the core in the user's language (by its code),
 * any other in its own words. */
export function notify(error: unknown): void {
  const message =
    error instanceof ApiError
      ? refusalText(error.code, error.params, error.message)
      : error instanceof Error
        ? error.message
        : String(error);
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
    projects: Project[];
    can_pick_folder: boolean;
    mcp: McpStatus[];
  }>("/state");
  app.mcp = state.mcp;
  app.canPickFolder = state.can_pick_folder;
  app.projects = state.projects;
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
    case "mcp":
      app.mcp = event.servers;
      break;
    case "projects":
      app.projects = event.projects;
      if (app.project && !app.projects.some((p) => p.id === app.project)) app.project = null;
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
      refresh().catch((error) => notify(error));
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
  const empty = emptyChat((c) => !c.project);
  if (empty) await openChat(empty.id);
  else app.current = await post<Chat>("/chats");
}

function emptyChat(where: (chat: ChatSummary) => boolean): ChatSummary | undefined {
  const waiting = new Set(app.tasks.filter((t) => t.stage === "queued").map((t) => t.chat_id));
  return app.chats.find((c) => where(c) && !c.feature && c.messages === 0 && !waiting.has(c.id));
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

/** Show a task on the board with its drawer open; its chat is loaded for the steps.
 * `here`: on the board where it was clicked (a project's), not the board of all tasks. */
export async function openTask(id: string, here = false): Promise<void> {
  if (!here) app.mode = "board";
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

export async function decide(callId: string, decision: "approve" | "reject" | "always" | "rule"): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/tools/${callId}`, { decision });
}

export async function undoChange(changeId: string): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/changes/${changeId}/undo`);
}

export async function setWorkspaces(workspaces: Workspace[]): Promise<void> {
  app.settings = await api<Settings>("/workspaces", { method: "PUT", body: JSON.stringify({ workspaces }) });
}

/** One rule at a time, on the rules as saved: a rule kept from a command card meanwhile stays. */
export async function addCommandRule(rule: CommandRule): Promise<void> {
  app.settings = await post<Settings>("/command-rules", rule);
}

// -- MCP servers (only the user adds them) -------------------------------------------

export async function addMcpServer(name: string, command: string, env: string): Promise<void> {
  app.settings = await post<Settings>("/mcp-servers", { name, command, env });
}

export async function removeMcpServer(name: string): Promise<void> {
  app.settings = await post<Settings>("/mcp-servers/remove", { name });
}

export async function setMcpEnabled(name: string, enabled: boolean): Promise<void> {
  app.settings = await post<Settings>("/mcp-servers/enable", { name, enabled });
}

export async function forgetMcpTool(name: string, tool: string): Promise<void> {
  app.settings = await post<Settings>("/mcp-servers/forget", { name, tool });
}

export async function restartMcpServer(name: string): Promise<void> {
  app.mcp = (await post<{ mcp: McpStatus[] }>("/mcp-servers/restart", { name })).mcp;
}

export async function removeCommandRule(rule: CommandRule): Promise<void> {
  app.settings = await post<Settings>("/command-rules/remove", { pattern: rule.pattern, folder: rule.folder });
}

/** The window's own folder dialog, opened by the core (`app.canPickFolder`: there is a
 * window); null when the user cancels. Without a window the path is typed instead. */
export async function pickFolder(start = ""): Promise<string | null> {
  return (await post<{ path: string | null }>("/pick-folder", { start })).path;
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

export async function setInstructions(instructions: string): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ instructions }) });
}

// -- projects -------------------------------------------------------------------

/** The project and feature a chat belongs to, if any. */
export function placeOf(chatId: string): { project?: Project; feature?: Feature } {
  for (const project of app.projects) {
    const feature = project.features.find((f) => f.chat_id === chatId);
    if (feature) return { project, feature };
  }
  const chat = app.chats.find((c) => c.id === chatId);
  const project = chat?.project ? app.projects.find((p) => p.id === chat.project) : undefined;
  return { project };
}

export function openProject(id: string | null): void {
  app.mode = "projects";
  app.project = id;
  app.projectView = "overview";
  app.task = null;
}

/** A chat of a project (a feature's, or one about the whole project), shown in the project. */
export async function openProjectChat(chatId: string): Promise<void> {
  await openChat(chatId);
  app.mode = "projects";
  app.project = app.current?.project || app.project;
  app.projectView = "chat";
}

export async function createProject(folder: string, name: string): Promise<void> {
  const project = await post<Project>("/projects", { folder, name });
  openProject(project.id);
}

export async function renameProject(id: string, name: string): Promise<void> {
  await api(`/projects/${id}`, { method: "PATCH", body: JSON.stringify({ name }) });
}

export async function deleteProject(id: string): Promise<void> {
  await api(`/projects/${id}`, { method: "DELETE" });
  if (app.current?.project === id) app.current = null;
  if (app.project === id) app.project = null;
}

/** A chat about the whole project: an empty one of the project is reused. */
export async function newProjectChat(projectId: string): Promise<void> {
  const empty = emptyChat((c) => c.project === projectId);
  if (empty) await openProjectChat(empty.id);
  else await openProjectChat((await post<Chat>(`/projects/${projectId}/chats`)).id);
}

/** A chat of the project where the model writes its AGENTS.md (the write is approved). */
export async function writeInstructions(projectId: string, request: string): Promise<void> {
  await newProjectChat(projectId);
  await send(request);
}

export async function createFeature(projectId: string, title: string, details: string, begin: boolean): Promise<void> {
  const feature = await post<Feature>(`/projects/${projectId}/features`, { title, details });
  if (begin) await post(`/features/${feature.id}/start`, {});
}

export async function startFeature(feature: Feature): Promise<void> {
  await post(`/features/${feature.id}/start`, {});
  await openProjectChat(feature.chat_id);
}

export async function updateFeature(id: string, patch: { title?: string; details?: string; done?: boolean }): Promise<void> {
  await api(`/features/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
}

export async function deleteFeature(feature: Feature): Promise<void> {
  await api(`/features/${feature.id}`, { method: "DELETE" });
  if (app.current?.id === feature.chat_id) {
    app.current = null;
    app.projectView = "overview";
  }
}

export type FeatureState = "new" | "queued" | "running" | "checking" | "reviewing" | "wants" | "work" | "done";

/** Where a feature is, from its tasks: not started, one running (and in which stage),
 * waiting for the user, worked on (nothing running now), or done (the user said so). */
export function featureState(feature: Feature, tasks: Task[] = app.tasks): FeatureState {
  if (feature.done) return "done";
  const own = tasks.filter((task) => task.chat_id === feature.chat_id);
  if (own.length === 0) return "new";
  if (wanting(tasks).some((task) => task.chat_id === feature.chat_id)) return "wants";
  const active = own.find((task) => ["queued", "running", "checking", "reviewing"].includes(task.stage));
  return active ? (active.stage as FeatureState) : "work";
}

/** A project's features as a backlog reads: unfinished first, in the order they were added. */
export function backlog(project: Project): Feature[] {
  return [...project.features].sort((a, b) => Number(a.done) - Number(b.done) || a.created - b.created);
}
