// The app's state, kept in sync with the core through events.

import { alertPulls, alertTasks } from "./alerts.svelte";
import { ApiError, api, connectEvents, post } from "./api";
import { lang, refusalText } from "./i18n";
import type {
  AppEvent,
  Chat,
  ChatSummary,
  CommandRule,
  ContainerAction,
  Download,
  Explanation,
  LogPrepared,
  Feature,
  GitDetail,
  GitHistory,
  GitPulls,
  GithubStatus,
  Hook,
  IssueDraft,
  IssueMade,
  JiraIssueMade,
  JiraPatch,
  JiraStatus,
  Listing,
  McpStatus,
  Offer,
  PreviewFault,
  PreviewOffer,
  PreviewReport,
  PreviewView,
  Project,
  ProjectMemory,
  ProjectSkill,
  PullDraft,
  PullMade,
  PullRequestBody,
  PullWatch,
  Review,
  ReviewMode,
  ReviewSummary,
  RunningNow,
  SentEntry,
  RuntimeState,
  Settings,
  Share,
  Speed,
  Task,
  Workspace,
} from "./types";

/** What is shown over the window; one at a time. */
export type Overlay =
  | { kind: "settings"; section?: string }
  | { kind: "palette" }
  | { kind: "task"; text?: string } // a new task, with its text when it repeats an earlier request
  | { kind: "memory"; project: string } // a project's memory and skills
  | { kind: "issue"; task?: string; feature?: string; review?: string; finding?: string; target?: "github" | "jira" } // an issue drafted from a task, a feature or one review finding
  | { kind: "pull"; task?: string; feature?: string } // a pull request drafted from a task or a feature
  | { kind: "preview"; project: string } // the preview of what the model built in a project
  | { kind: "history"; project: string } // a project's git history
  | { kind: "running"; project: string } // what runs for a project: programs, containers, previews
  | { kind: "sent" } // what went to the model, and what was hidden or kept back
  | { kind: "project" } // a new project
  | { kind: "review"; folder: string } // a new review
  | { kind: "confirm"; title: string; text: string; action: string; run: () => Promise<unknown> };

interface AppState {
  connected: boolean;
  runtime: RuntimeState | null;
  chats: ChatSummary[];
  tasks: Task[]; // every request, oldest first: the queue and what became of each
  current: Chat | null;
  settings: Settings | null;
  loaded: boolean; // the first state from the core has arrived
  nav: string; // the place in the sidebar (lib/nav.svelte.ts): waits, runs, loose or a project id
  view: "list" | "board"; // how a project's tasks are shown
  sel: string | null; // the open task: "chat:<id>" or "review:<id>"
  overlay: Overlay | null; // a sheet, the palette or the settings over the window
  projects: Project[];
  reviews: ReviewSummary[];
  review: Review | null; // the open review
  notice: string | null; // a transient error to show the user
  canPickFolder: boolean; // the window can show its folder dialog (not in a browser tab)
  mcp: McpStatus[]; // the MCP servers, as they run now
  downloads: Download[]; // the model store's downloads, running and recent
  pulls: PullWatch[]; // the pull requests Meitapo merges when they are ready, the newest first
  previews: PreviewView[]; // the previews running or lately over, the newest first
  explanations: Record<string, Explanation>; // by project and what is explained
}

export const app: AppState = $state({
  connected: false,
  runtime: null,
  chats: [],
  tasks: [],
  current: null,
  settings: null,
  loaded: false,
  nav: "loose",
  view: "list",
  sel: null,
  overlay: null,
  projects: [],
  reviews: [],
  review: null,
  notice: null,
  canPickFolder: false,
  mcp: [],
  downloads: [],
  pulls: [],
  previews: [],
  explanations: {},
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

// The newest list of the tasks the alerts were worked out from. The state and the events
// come on different channels, so an older list can arrive after a newer one (a reconnect):
// compared with it, a task would end twice. The core numbers each list (`revision`).
let heard: { revision: number; tasks: Task[] } = { revision: -1, tasks: [] };

/** A task that ended or waits for the user is said so (lib/alerts.svelte.ts); `say` false:
 * only taken in (the first state: every task would look new). */
function noticeTasks(tasks: Task[], revision: number, say: boolean): void {
  if (revision <= heard.revision) return; // older, or the same list again
  const before = heard.tasks;
  heard = { revision, tasks };
  if (!say) return;
  const hearing = app.settings?.notifications;
  alertTasks(before, tasks, { sound: hearing?.sound ?? true, tune: hearing?.tune ?? "chiptune" });
}

/** A pull request that Meitapo was watching and that is over now is said so (lib/alerts.svelte.ts); the list is taken in. */
function noticePulls(pulls: PullWatch[], say: boolean): void {
  const before = app.pulls;
  app.pulls = pulls;
  if (!say) return;
  const hearing = app.settings?.notifications;
  alertPulls(before, pulls, { sound: hearing?.sound ?? true, tune: hearing?.tune ?? "chiptune" });
}

async function refresh(): Promise<void> {
  const state = await api<{
    runtime: RuntimeState;
    chats: ChatSummary[];
    tasks: Task[];
    tasks_revision: number;
    settings: Settings;
    reviews: ReviewSummary[];
    projects: Project[];
    can_pick_folder: boolean;
    mcp: McpStatus[];
    pulls?: PullWatch[];
    previews?: PreviewView[];
    market?: { downloads: Download[] };
  }>("/state");
  app.mcp = state.mcp;
  noticePulls(state.pulls ?? [], app.loaded); // back after a lost connection: what happened meanwhile
  app.previews = state.previews ?? [];
  app.downloads = state.market?.downloads ?? [];
  app.canPickFolder = state.can_pick_folder;
  app.projects = state.projects;
  app.runtime = state.runtime;
  app.chats = state.chats;
  app.tasks = state.tasks;
  app.reviews = state.reviews;
  app.settings = state.settings;
  noticeTasks(state.tasks, state.tasks_revision, app.loaded); // back after a lost connection: what happened meanwhile
  app.loaded = true;
  // An explanation being written may have ended while events were lost: read it again.
  for (const made of Object.values(app.explanations)) {
    if (made.status === "waiting" || made.status === "writing") loadExplanation(made.project, made.what).catch(notify);
  }
  if (app.current) {
    try {
      app.current = await api<Chat>(`/chats/${app.current.id}`);
    } catch {
      app.current = null;
    }
  }
}

// Shows a task on the core's word (a click on the system's notification). Set by the navigation
// module, which imports this one: a registration, not an import, so the two do not depend on each other.
let showTask: ((chatId: string) => void) | undefined;

export function onReveal(show: (chatId: string) => void): void {
  showTask = show;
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
    case "market":
      app.downloads = event.downloads;
      break;
    case "projects":
      app.projects = event.projects;
      break;
    case "reviews":
      app.reviews = event.reviews;
      break;
    case "tasks":
      noticeTasks(event.tasks, event.revision, app.loaded);
      app.tasks = event.tasks;
      break;
    case "review":
      if (app.review?.id === event.review.id) app.review = event.review;
      break;
    case "pulls":
      noticePulls(event.pulls, app.loaded);
      break;
    case "previews":
      app.previews = event.previews;
      break;
    case "explanation":
      app.explanations[`${event.explanation.project}:${event.explanation.what}`] = event.explanation;
      break;
    case "reveal":
      if (event.chat_id.startsWith("pull:")) app.overlay = { kind: "settings", section: "integrations" }; // a pull request's notification
      else showTask?.(event.chat_id);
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
  let lastSequence: number | null = null;
  return connectEvents(
    (event) => {
      if (event.seq !== undefined) {
        if (lastSequence !== null && event.seq !== lastSequence + 1) {
          // A slow WebSocket can overflow the bounded event queue. Recover the full
          // current state instead of leaving the UI permanently behind.
          refresh().catch((error) => notify(error));
        }
        lastSequence = event.seq;
      }
      handle(event);
    },
    () => {
      app.connected = true;
      lastSequence = null; // reconnect always gets a fresh snapshot below
      refresh().catch((error) => notify(error));
    },
    () => (app.connected = false),
  );
}

// -- commands ---------------------------------------------------------------


/** The user's own name for a task (the task of a feature renames the feature too). */
export async function renameChat(id: string, title: string): Promise<void> {
  const shown = await api<{ title: string }>(`/chats/${id}`, { method: "PATCH", body: JSON.stringify({ title }) });
  if (app.current?.id === id) app.current.title = shown.title;
}

export async function deleteChat(id: string): Promise<void> {
  await api(`/chats/${id}`, { method: "DELETE" });
  if (app.current?.id === id) app.current = null;
  if (app.sel === `chat:${id}`) app.sel = null;
}

/** A request in the open chat (a new chat is made by nav.startTask). */
export async function send(text: string): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/messages`, { text });
}

/** Tasks that want the user: one waiting for an approval, or one that ended with a
 * question nobody answered yet (no later request in its chat). */
/** A request the user took out of the queue before it started: it never answered anything. */
export function cancelledEarly(task: Task): boolean {
  return task.started == null && task.outcome === "stopped";
}

/** The queue in the order the core runs it (tasks/tasks.py queued()): the task put next most
 * recently first, then the rest in the order they were sent. */
export function inQueue(a: Task, b: Task): number {
  if ((a.first_at == null) !== (b.first_at == null)) return a.first_at == null ? 1 : -1;
  if (a.first_at != null && b.first_at != null && a.first_at !== b.first_at) return b.first_at - a.first_at;
  return a.number - b.number;
}

/** Whether a waiting task can be put next: no earlier request of its chat waits (the core
 * refuses the same, task.chat_order). */
export function canRunNext(task: Task, tasks: Task[]): boolean {
  return task.stage === "queued" && !tasks.some((t) => t.stage === "queued" && t.chat_id === task.chat_id && t.number < task.number);
}

export function wanting(tasks: Task[]): Task[] {
  return tasks.filter(
    (task) =>
      task.stage === "waiting" ||
      (task.outcome === "asked" &&
        !tasks.some((later) => later.chat_id === task.chat_id && later.number > task.number && !cancelledEarly(later))),
  );
}

export async function cancelTask(id: string): Promise<void> {
  await post(`/tasks/${id}/cancel`);
}

/** A waiting task runs next, after the one that runs now. */
export async function runNext(taskId: string): Promise<void> {
  await post(`/tasks/${taskId}/next`);
}

/** A stopped or interrupted task goes on where it stopped (the chat's last request only). */
export async function resumeTask(id: string): Promise<void> {
  await post(`/tasks/${id}/resume`);
}

export async function stop(): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/stop`);
}

export async function chooseModel(id: string, quant: string): Promise<void> {
  await post("/runtime/choose", { id, quant });
}

// -- the model store --------------------------------------------------------------

export const storeRecommended = () => api<{ offers: Offer[] }>("/market/recommended").then((r) => r.offers);
export const storeInstalled = () => api<{ offers: Offer[] }>("/market/installed").then((r) => r.offers);
export const storeSearch = (q: string) =>
  api<{ results: Listing[] }>(`/market/search?q=${encodeURIComponent(q)}`).then((r) => r.results);
export const storeOffer = (repo: string) =>
  api<{ offer: Offer }>(`/market/offer?repo=${encodeURIComponent(repo)}`).then((r) => r.offer);
export const storeDownload = (repo: string, quant: string) => post("/market/downloads", { repo, quant });
export const storeCancel = (id: string) => post(`/market/downloads/${encodeURIComponent(id)}/cancel`);
export const storeRemove = (id: string, quant: string) => post("/market/remove", { id, quant });
export const storeImport = (path: string) => post<{ offer: Offer }>("/market/import", { path }).then((r) => r.offer);
export const pickModelFile = () => post<{ path: string | null }>("/pick-model").then((r) => r.path);

export async function tryCuda(): Promise<void> {
  await post("/runtime/try-cuda");
}

export async function retry(): Promise<void> {
  await post("/runtime/retry");
}

export async function decide(callId: string, decision: "approve" | "reject" | "always" | "rule"): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/tools/${callId}`, { decision });
}

/** The user's version of the running task's contract (agent/contract.py). */
export async function editContract(callId: string, changes: boolean, doneWhen: string[]): Promise<void> {
  if (app.current) await post(`/chats/${app.current.id}/contract/${callId}`, { changes, done_when: doneWhen });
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

// -- hooks (only the user makes them) ------------------------------------------------

export async function addHook(hook: Hook): Promise<void> {
  app.settings = await post<Settings>("/hooks", hook);
}

export async function removeHook(hook: Hook): Promise<void> {
  app.settings = await post<Settings>("/hooks/remove", hook);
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

export async function startReview(folder: string, mode: ReviewMode, base: string): Promise<Review> {
  return post<Review>("/reviews", { folder, mode, base: base.trim() || null });
}


export async function deleteReview(id: string): Promise<void> {
  await api(`/reviews/${id}`, { method: "DELETE" });
  if (app.review?.id === id) app.review = null;
  if (app.sel === `review:${id}`) app.sel = null;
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

let hearingSaved: Promise<unknown> = Promise.resolve();

/** The sound with a notification: on or off, and which tune. One change after another: the
 * core takes the pair whole, so a second one made from the settings before the first was
 * saved would undo it. */
export function setHearing(change: Partial<Settings["notifications"]>): Promise<void> {
  const saving = hearingSaved.then(async () => {
    const notifications = { sound: true, tune: "chiptune", ...app.settings?.notifications, ...change };
    app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ notifications }) });
  });
  hearingSaved = saving.catch(() => {});
  return saving;
}

export async function setThinking(thinking: boolean): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ thinking }) });
}

/** A Brave Search API key; "" removes it. */
export async function setSpeed(speed: Speed): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ speed }) });
}

/** The part of the machine models may use; applies when the model restarts. */
export async function setShare(share: Share): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ share }) });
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

export async function createProject(folder: string, name: string): Promise<Project> {
  return post<Project>("/projects", { folder, name });
}

export async function renameProject(id: string, name: string): Promise<void> {
  await api(`/projects/${id}`, { method: "PATCH", body: JSON.stringify({ name }) });
}

export async function deleteProject(id: string): Promise<void> {
  await api(`/projects/${id}`, { method: "DELETE" });
  if (app.current?.project === id) {
    app.current = null;
    app.sel = null;
  }
  if (app.nav === id) app.nav = "loose";
}

/** A project's memory: what earlier tasks learned about it. The user's save is the approval. */
export async function projectMemory(projectId: string): Promise<ProjectMemory> {
  return api<ProjectMemory>(`/projects/${projectId}/memory`);
}

export async function saveProjectMemory(projectId: string, text: string): Promise<ProjectMemory> {
  return api<ProjectMemory>(`/projects/${projectId}/memory`, { method: "PUT", body: JSON.stringify({ text }) });
}

export async function projectSkills(projectId: string): Promise<ProjectSkill[]> {
  return (await api<{ skills: ProjectSkill[] }>(`/projects/${projectId}/skills`)).skills;
}

/** Shows the project's folder in the file manager. The core does it; nothing is read or run. */
export async function openProjectFolder(projectId: string): Promise<void> {
  await post(`/projects/${projectId}/open`);
}

/** GitHub: what gh the core has and whether it is logged in. Nothing is changed here. */
export async function githubStatus(): Promise<GithubStatus> {
  return api<GithubStatus>("/github/status");
}

/** The model drafts an issue from a feature of a project (its title and description). Nothing is created here. */
export async function draftFeatureIssue(featureId: string): Promise<IssueDraft> {
  return post<IssueDraft>(`/features/${featureId}/issue/draft`);
}

/** The model drafts an issue from a task of a project. Nothing is created here. */
export async function draftIssue(taskId: string): Promise<IssueDraft> {
  return post<IssueDraft>(`/tasks/${taskId}/issue/draft`);
}

/** Creates the issue the user has read and approved, where the draft says (`scope`: a project's or a review's).
    The core installs gh first when it has none. */
export async function createIssue(scope: string, title: string, body: string): Promise<IssueMade> {
  return post<IssueMade>(`${scope}/issues`, { title, body });
}

/** The model drafts a pull request from a task of a project (its request and the files it changed). Nothing is changed. */
export async function draftTaskPull(taskId: string): Promise<PullDraft> {
  return post<PullDraft>(`/tasks/${taskId}/pull/draft`);
}

/** The same from a feature of a project. */
export async function draftFeaturePull(featureId: string): Promise<PullDraft> {
  return post<PullDraft>(`/features/${featureId}/pull/draft`);
}

/** Makes the branch, the commit, the push and the pull request the user has read and approved (`scope`: /projects/<id>). */
export async function createPull(scope: string, request: PullRequestBody): Promise<PullMade> {
  return post<PullMade>(`${scope}/pulls`, request);
}

/** The user merges a watched pull request now (without waiting for the checks); the list follows by event. */
export async function mergePull(id: string): Promise<void> {
  await post(`/pulls/${id}/merge`);
}

/** The user stops waiting for a pull request: Meitapo will not merge it. */
export async function stopPull(id: string): Promise<void> {
  await post(`/pulls/${id}/stop`);
}

/** Takes a pull request that is over out of the list. */
export async function forgetPull(id: string): Promise<void> {
  await api(`/pulls/${id}`, { method: "DELETE" });
}

/** A project's git history: the newest commits of every branch (or one), with their place in the graph. */
export async function gitHistory(
  projectId: string,
  filters: { branch: string; search: string; path: string; limit: number },
): Promise<GitHistory> {
  const query = new URLSearchParams({ limit: String(filters.limit) });
  if (filters.branch) query.set("branch", filters.branch);
  if (filters.search) query.set("search", filters.search);
  if (filters.path) query.set("path", filters.path);
  return api<GitHistory>(`/projects/${projectId}/history?${query}`);
}

/** What one commit changed; "" for what is not committed yet. */
export async function gitDetail(projectId: string, hash: string): Promise<GitDetail> {
  return api<GitDetail>(hash ? `/projects/${projectId}/commits/${hash}` : `/projects/${projectId}/history/working`);
}

/** What went to the model and what was hidden or kept back, newest first (`onlyProtected`: only those with something). */
export async function sentToModel(onlyProtected: boolean): Promise<SentEntry[]> {
  return (await api<{ entries: SentEntry[] }>(`/sent?limit=300&only_protected=${onlyProtected}`)).entries;
}

/** What runs for a project: the programs that listen from its folder, its containers and Meitapo's own previews. */
export async function runningNow(projectId: string): Promise<RunningNow> {
  return api<RunningNow>(`/projects/${projectId}/running`);
}

/** The end of a project's container's output. */
export async function containerLog(projectId: string, engine: string, id: string): Promise<string> {
  return (await api<{ log: string }>(`/projects/${projectId}/running/containers/${engine}/${id}/log`)).log;
}

/** The user's press: start, stop or restart a container of the project (decision 124). */
export async function containerAction(projectId: string, engine: string, id: string, action: ContainerAction): Promise<void> {
  await api(`/projects/${projectId}/running/containers/${engine}/${id}/${action}`, { method: "POST" });
}

/** The user's press: ask a program of the project to end. `started` is when the one that was shown began. */
export async function stopProgram(projectId: string, pid: number, started: number): Promise<void> {
  await api(`/projects/${projectId}/running/programs/${pid}/stop`, { method: "POST", body: JSON.stringify({ started }) });
}

/** What would go to the model of an output: its end, with the obvious secrets hidden. Nothing is sent (decision 125). */
export async function prepareLog(projectId: string, log: string): Promise<LogPrepared> {
  return api<LogPrepared>(`/projects/${projectId}/running/log/prepare`, { method: "POST", body: JSON.stringify({ log }) });
}

/** The user's press: have the model explain an output, the text they were shown. The words follow as events. */
export async function explainLog(projectId: string, kind: "container" | "preview", id: string, name: string, text: string): Promise<void> {
  const made = await api<Explanation>(`/projects/${projectId}/running/log/explain`, {
    method: "POST",
    body: JSON.stringify({ kind, id, name, text, language: lang }),
  });
  const key = `${projectId}:${made.what}`;
  if (app.explanations[key]?.created !== made.created) app.explanations[key] = made;
}

/** The pull requests of the project's repository on GitHub, for its history. */
export async function gitPulls(projectId: string): Promise<GitPulls> {
  return api<GitPulls>(`/projects/${projectId}/pulls`);
}

/** What the model said of a commit ("working": of what is not committed), if it was asked. */
export async function loadExplanation(projectId: string, what: string): Promise<void> {
  const { explanation } = await api<{ explanation: Explanation | null }>(
    `/projects/${projectId}/explanations/${what}?language=${lang}`,
  );
  if (explanation) app.explanations[`${projectId}:${what}`] = explanation;
  else delete app.explanations[`${projectId}:${what}`];
}

/** Has the model explain it; `again`: anew, though it did before. The words follow as events. */
export async function explain(projectId: string, what: string, again = false): Promise<void> {
  const made = await post<Explanation>(`/projects/${projectId}/explanations/${what}`, { language: lang, again });
  const key = `${projectId}:${what}`;
  // an event of this one may have come first, and says more than the answer to the request
  if (app.explanations[key]?.created !== made.created) app.explanations[key] = made;
}

export async function stopExplaining(projectId: string, what: string): Promise<void> {
  await post(`/projects/${projectId}/explanations/${what}/stop`);
}

/** What a project offers to preview (what it declares to start, or a static site) and its preview as it is. */
export async function previewOffer(projectId: string): Promise<PreviewOffer> {
  return api<PreviewOffer>(`/projects/${projectId}/preview`);
}

/** The start command the model reads out of the project's files ("" when it finds none): offered, never run. */
export async function guessPreviewCommand(projectId: string, asked: boolean): Promise<{ command: string; risks: string[] }> {
  return post(`/projects/${projectId}/preview/guess`, { asked });
}

/** Starts the preview the user chose and approved: a static site or a start command. The state follows by event. */
export async function startPreview(projectId: string, kind: "static" | "command", command: string): Promise<PreviewView> {
  return post<PreviewView>(`/projects/${projectId}/preview`, { kind, command });
}

/** The tail of a preview's output (the command's, or the static site's requests) and what its server answered wrongly. */
export async function previewLog(id: string): Promise<{ log: string; faults: PreviewFault[] }> {
  return api<{ log: string; faults: PreviewFault[] }>(`/previews/${id}/log`);
}

/** What a task that fixes the preview is told: the errors, the server's answers and the end of its output. */
export async function previewReport(id: string): Promise<PreviewReport> {
  return api<PreviewReport>(`/previews/${id}/report`);
}

/** A new task of the preview's project that fixes it, checked with the preview's own command. */
export async function fixPreview(id: string, text: string): Promise<Chat> {
  return post<Chat>(`/previews/${id}/fix`, { text });
}

/** Stops a preview: its server and its window. */
export async function stopPreview(id: string): Promise<PreviewView> {
  return post<PreviewView>(`/previews/${id}/stop`);
}

/** Brings the window of a running preview to the front (or makes it again). */
export async function openPreview(id: string): Promise<PreviewView> {
  return post<PreviewView>(`/previews/${id}/open`);
}

/** The model drafts an issue from one code review finding. Nothing is created here. */
export async function draftFindingIssue(reviewId: string, findingId: string): Promise<IssueDraft> {
  return post<IssueDraft>(`/reviews/${reviewId}/findings/${findingId}/issue/draft`);
}

/** Jira: whether a site, an email and a token are saved. Nothing is changed here. */
export async function jiraStatus(): Promise<JiraStatus> {
  return api<JiraStatus>("/jira/status");
}

/** Creates the Jira issue the user has read and approved, in `project` (the settings' one when empty). */
export async function createJiraIssue(title: string, body: string, project: string): Promise<JiraIssueMade> {
  return post<JiraIssueMade>("/jira/issues", { title, body, project });
}

/** Saves the Jira settings: a field left out keeps its value; "" removes it. */
export async function setJira(patch: JiraPatch): Promise<void> {
  app.settings = await api<Settings>("/settings", { method: "PATCH", body: JSON.stringify({ jira: patch }) });
}

/** A big request split into features the model proposes. None starts by itself: the user starts each. */
export async function splitProject(projectId: string, request: string): Promise<void> {
  await post(`/projects/${projectId}/split`, { request });
}

/** Start a feature that was added but not started (features of the first projects view). */
export async function startFeature(feature: Feature): Promise<void> {
  await post(`/features/${feature.id}/start`, {});
}

export async function updateFeature(id: string, patch: { title?: string; details?: string; done?: boolean }): Promise<void> {
  await api(`/features/${id}`, { method: "PATCH", body: JSON.stringify(patch) });
}
