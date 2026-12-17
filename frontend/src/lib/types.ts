// Mirrors of the Python models the core sends (meitapo/app/*.py, planner).

import type { Appearance } from "./appearance.svelte";

export type Phase = "detecting" | "needs_setup" | "installing" | "loading" | "measuring" | "ready" | "error" | "stopped";

export interface Assignment {
  model_id: string;
  model_name: string;
  quant: string;
  placement: "gpu" | "split" | "cpu";
  backend: string | null;
  gpu_layers: number;
  total_layers: number;
  cpu_expert_layers: number; // MoE: layers whose experts stay on the processor
  context: number;
  kv_cache_type: string;
  gpu_bytes: number;
  cpu_bytes: number;
  est_decode_tps: number;
  est_decode_tps_empty: number | null;
  est_prefill_tps: number | null;
}

export interface ModelChoice {
  id: string;
  quant: string;
  name: string;
  installed: boolean;
  recommended: boolean;
  fits: boolean;
  needed_bytes: number | null;
  size_bytes: number;
  context: number;
  est_decode_tps: number;
  est_decode_tps_empty: number | null;
  est_prefill_tps: number | null;
  source: "hf" | "ollama" | "local" | null;
}

export interface RuntimeState {
  phase: Phase;
  step: string;
  hardware: { cpu: string; ram_bytes: number; gpus: string[]; gpu_vram_bytes: (number | null)[] };
  engine_installed: boolean;
  engine_notes: { code: string; message: string }[];
  calibrated: boolean;
  choices: ModelChoice[];
  disk_free_bytes: number | null;
  progress: { label: string; done: number; total: number } | null;
  model: Assignment | null;
  speed: Speed | null; // what the running model was planned for
  share: Share | null; // the part of the machine it was started with
  error: string | null;
  error_code: string | null;
  cuda_offer: { download_bytes: number; current: BuildSpeed | null } | null;
  build_trial: BuildTrial | null;
  substitute: Substitute | null;
  // Models other apps keep (Ollama, LM Studio, Hugging Face's cache) that cannot run here.
  found_skipped: { name: string; reason: "vision_in_file" | "unreadable"; detail: string; app: string }[];
  // The stronger installed model that reviews the work (decision 55); null: the model itself.
  reviewer: { model_id: string; name: string; quant: string; alongside: boolean; est_decode_tps: number } | null;
}

export interface Substitute {
  wanted_id: string;
  wanted_quant: string;
  wanted_name: string;
  needed_bytes: number | null;
  free_ram_bytes: number;
  free_gpu_bytes: number;
  running_name: string | null;
}

export interface BuildSpeed {
  variant: string;
  decode_tps: number;
  prefill_tps: number;
  step_seconds: number;
}

export interface BuildTrial {
  tried: string;
  tag: string;
  kept: boolean;
  speeds: BuildSpeed[];
  missing: string[];
  model_id: string | null;
  at: string;
}

export interface Stats {
  prompt_tokens: number;
  cached_tokens: number;
  generated_tokens: number;
  prefill_tps: number | null;
  decode_tps: number | null;
  context_used: number;
}

export interface ChangeView {
  id: string;
  path: string;
  diff: string;
  added: number;
  removed: number;
  new_file: boolean;
  status: "pending" | "applied" | "rejected" | "undone";
  risks: string[]; // why it is asked about in a folder that would not ask (agent/guard.py)
}

export interface AccessView {
  folder: string;
  allow_always: boolean;
  status: "pending" | "once" | "always" | "denied";
}

export interface CommandView {
  command: string;
  cwd: string;
  status: "pending" | "running" | "done" | "rejected" | "timeout" | "stopped" | "interrupted"; // stopped: by the user; interrupted: Meitapo closed
  exit_code: number | null;
  output: string;
  rules: string[]; // the user's rules that allowed it, or the one that refused it
  suggest: string[]; // while it waits: the rules "always allow" keeps
  scopes: string[]; // where each of them counts; "" for everywhere
  sandbox: "" | "on" | "off"; // "on": run in a sandbox; "off": without one, sandbox_code says why
  sandbox_code: string; // the note code (note.sandbox.missing, note.sandbox.failed) when "off"
  risks: string[]; // the guard's risks in its words (guard.deletes, guard.sends, ...): asked each time
  seconds: number | null; // how long it ran
}

/** A command the user set to run at a point of the model's work (agent/hooks.py). */
export interface Hook {
  event: "after_write" | "before_command" | "task_end";
  command: string; // {file}: the file written (after_write)
  folder: string; // where it counts and runs
  match: string; // after_write: a file pattern; before_command: a command pattern
}

export interface CommandRule {
  pattern: string;
  effect: "allow" | "deny";
  folder: string; // "" for everywhere
}

/** A call to a tool of an MCP server the user added. */
export interface McpView {
  server: string;
  tool: string; // its name on the server
  status: "pending" | "running" | "done" | "rejected" | "error";
  allowed: boolean; // the user allowed this tool "always"
}

/** An MCP server as the settings keep it, and how it runs now. */
export interface McpServerView {
  name: string;
  command: string[];
  env_keys: string[]; // the values never reach the window
  enabled: boolean;
  allowed: string[]; // tools allowed "always"
}

export interface McpStatus extends McpServerView {
  state: "off" | "starting" | "ready" | "error";
  error_code: "" | "mcp.error.spawn" | "mcp.error.ended" | "mcp.error.timeout" | "mcp.error.failed" | "mcp.error.stopped";
  error: string; // the OS's or the server's own words, as they were
  exit_code: number | null;
  tools: string[];
  offered: number; // of them, offered to the model (at most 40 in all)
}

export interface WebView {
  kind: "search" | "page";
  target: string;
  status: "pending" | "running" | "done" | "rejected" | "error";
}

export interface ToolCall {
  id: string;
  name: string;
  arguments: string;
  status: "running" | "awaiting" | "done" | "error" | "rejected";
  output: string;
  change: ChangeView | null;
  access: AccessView | null;
  command: CommandView | null;
  web: WebView | null;
  mcp?: McpView | null;
  detail?: Record<string, string>; // as the app read the call: "plan" (update_plan), the plan kept, JSON
  counts?: Record<string, number>; // what a read or a search found: lines, from, to, entries, found, files, more
  // who let it happen: the user this time, everything in the task, "always", a folder trusted to change
  approved?: "" | "once" | "task" | "always" | "folder";
}

export interface Workspace {
  path: string;
  access: "read" | "auto";
}

export interface Message {
  id: string;
  role: "user" | "assistant" | "note";
  repeat: boolean;
  kind: string;
  detail: Record<string, string>;
  options: string[];
  content: string;
  reasoning: string;
  tool_calls: ToolCall[];
  status: "done" | "streaming" | "stopped" | "error";
  error: string | null;
  stats: Stats | null;
  created: number;
}

export interface Chat {
  id: string;
  title: string;
  messages: Message[];
  created: number;
  updated: number;
  project: string;
  feature: string;
}

export type TaskStage = "queued" | "running" | "checking" | "reviewing" | "waiting" | "done" | "stopped";

/** A request the user sent, and where it is in the pipeline (see app/tasks.py). */
/** A step of the model's plan for a task (agent/plan.py). */
export interface PlanStep {
  step: string;
  status: "pending" | "in_progress" | "done";
}

export interface Task {
  id: string;
  number: number;
  chat_id: string;
  title: string;
  request: string;
  message_id: string;
  thinking: boolean;
  stage: TaskStage;
  waiting_in: "running" | "checking" | null; // while waiting: the stage it waits in
  checked: boolean; // the app checked the work on the way
  reviewed: boolean; // the supervisor reviewed the work on the way
  step: { tool: string; subject: string } | null; // the tool call running now
  steps: number;
  plan_done: number; // steps of the model's plan marked done; 0 of 0: no plan
  plan_total: number;
  first_at: number | null; // when the user put it next in the queue; null: in the order it was sent
  outcome: "" | "answered" | "asked" | "reported" | "rejected" | "stopped" | "error" | "interrupted";
  created: number;
  started: number | null;
  finished: number | null;
}

export interface ChatSummary {
  id: string;
  title: string;
  updated: number;
  messages: number;
  project: string; // the project it belongs to, "" for a chat of its own
  feature: string; // the feature it is the chat of, if any
}

/** A piece of work in a project, with its own chat. */
export interface Feature {
  id: string;
  title: string;
  details: string;
  chat_id: string;
  done: boolean;
  created: number;
}

/** A folder (often a git repository) the user works on; its chats and features. */
export interface Project {
  id: string;
  name: string;
  path: string;
  folder: string; // as shown: ~/projects/shop
  exists: boolean; // false until something is built into it
  git: boolean;
  instructions: string; // the project's instruction file the model is told (AGENTS.md), or ""
  features: Feature[];
  created: number;
}

/** A project's memory file as the core gives it: "" and exists false until something is saved. */
export interface ProjectMemory {
  path: string; // as shown: ~/shop/.meitapo/memory.md
  text: string;
  exists: boolean;
}

/** A GitHub issue drafted from a task: the form the sheet shows, before the user creates it. */
export interface IssueDraft {
  title: string;
  body: string;
  repo: string; // owner/name, the project's GitHub remote; "" when it has none
  repo_code: string; // why there is no repository (github.no_remote, ...); "" when there is one
  scope: string; // where the approved issue is created: /projects/<id> or /reviews/<id>
}

/** One file of a pull request's sheet: what differs from HEAD in the project's folder. */
export interface PullFile {
  path: string;
  state: "new" | "modified" | "deleted";
  secret: boolean; // looks like a secret: listed, never committed
  selected: boolean; // ticked at first
}

/** A pull request drafted from a task or a feature: the form the sheet shows, before the user creates it. */
export interface PullDraft {
  title: string;
  body: string;
  repo: string;
  repo_code: string;
  scope: string; // /projects/<id>: where the approved pull request is created
  current: string; // the branch the user is on; "" when detached
  base: string; // where it goes, unless the user says otherwise
  branch: string; // the new branch (or `current` when only the push and the pull request are left)
  resume: boolean; // the work is already committed on `branch`
  files: PullFile[];
}

export type MergeMethod = "squash" | "merge" | "rebase";

/** What the user approved in the sheet. `auto_merge`: Meitapo merges it when the checks pass (decision 99). */
export interface PullRequestBody {
  title: string;
  body: string;
  branch: string;
  base: string;
  files: string[];
  auto_merge?: boolean;
  merge_method?: MergeMethod;
}

export interface PullMade {
  url: string;
  number: number;
  branch: string;
  repo: string;
  head: string;
  installed: { version: string; path: string; source: string } | null;
  watch: PullWatch | null; // set when the user asked for the merge
}

export type PullWatchState =
  | "watching"
  | "merged"
  | "closed"
  | "checks_failed"
  | "changes_requested"
  | "conflict"
  | "behind"
  | "head_changed"
  | "no_checks"
  | "gave_up"
  | "merge_failed"
  | "not_logged_in"
  | "error"
  | "stopped";

/** A pull request Meitapo merges when it is ready, or one it did (the list in the settings). */
export interface PullWatch {
  id: string;
  repo: string; // owner/name
  number: number;
  url: string;
  title: string;
  branch: string;
  base: string;
  head: string; // the commit the user approved
  method: MergeMethod;
  created: number; // seconds since the epoch
  state: PullWatchState;
  waiting: "" | "checks" | "review" | "draft" | "blocked" | "unknown" | "merging"; // why a watched one is not merged yet
  detail: string; // the checks that failed, or what gh said
  ok: number; // checks that passed, are running, failed
  pending: number;
  failed: number;
  checked: number;
}

export type PreviewState = "starting" | "running" | "failed" | "ended" | "stopped";

/** A request the preview's server answered with an error (decision 105). */
export interface PreviewFault {
  method: string;
  path: string;
  status: number;
  answer: string; // what it said, when the app asked itself
}

/** What the task that fixes a preview is told. */
export interface PreviewReport {
  command: string; // "" for a static site
  folder: string;
  reason: "" | "exited" | "no_port" | "spawn_failed";
  exit_code: number | null;
  faults: PreviewFault[];
  log: string;
}

/** A preview of what the model built: a project's site or service, shown in a window of its own (decision 101). */
/** A secret file of the project and what a command sees in its place: the sample's name, "" for an empty file. */
export interface PreviewSample {
  file: string;
  sample: string;
}

export interface PreviewView {
  id: string;
  project_id: string;
  title: string;
  folder: string; // as the user knows it (~/shop)
  kind: "static" | "command";
  command: string; // "" for a static site
  state: PreviewState;
  url: string; // "" until it serves
  window: boolean; // a window of its own shows it (not so in a run without one: the address is the way in)
  sandbox: "on" | "off" | "none"; // "none": nothing is run
  sandbox_code: string; // why there is no sandbox, when there is none
  samples: PreviewSample[]; // the secret files it runs with the sample of (decision 119)
  reason: "" | "exited" | "no_port" | "spawn_failed"; // why it failed
  exit_code: number | null;
  started: number;
}

/** What the preview sheet shows: what the project offers to start, and its preview as it is. */
export interface PreviewOffer {
  folder: string;
  // source: "worked" (it served the project before), or the file that declares the command
  suggestion: { kind: "static" | "command" | "none"; command: string; entry: string; source: string; risks: string[] };
  has_page: boolean; // the folder has an index.html a static preview could show
  sandbox: "on" | "off";
  sandbox_code: string;
  samples: PreviewSample[];
  preview: PreviewView | null;
}

/** What the core knows about gh: where it is, its version, and the login (null: not known). */
export interface GithubStatus {
  available: boolean;
  version: string;
  logged_in: boolean | null;
  source: "system" | "meitapo" | "";
  path: string;
  pinned_version: string; // what Meitapo installs when there is no gh
}

export interface IssueMade {
  url: string;
  installed: { version: string; path: string; source: string } | null; // set when this call installed gh
}

// Jira Cloud (decision 95): the settings say whether a token is set, never the token itself.
export interface JiraStatus {
  configured: boolean; // a site, an email and a token are saved
  site: string;
  project: string; // the default project key, "" when none is saved
}

export interface JiraIssueMade {
  key: string; // e.g. SHOP-12
  url: string;
}

export interface JiraSettingsView {
  site: string;
  email: string;
  project: string;
  token_set: boolean;
}

export interface JiraPatch {
  site?: string;
  email?: string;
  token?: string;
  project?: string;
}

export interface ProjectSkill {
  name: string;
  shown: string;
  description: string; // the skill's first line, as the file has it
}

export type Speed = "fast" | "balanced" | "quality";
export type Share = 100 | 75 | 50 | 25;

export interface Settings {
  thinking: boolean;
  search_key_set: boolean; // the key itself is never sent to the interface
  jira: JiraSettingsView;
  instructions: string; // the user's own instructions, in every chat
  workspaces: Workspace[];
  command_rules: CommandRule[];
  hooks: Hook[];
  mcp_servers: McpServerView[];
  speed: Speed;
  share: Share; // percent of the machine models may use
  appearance: Appearance;
  notifications: { sound: boolean; tune: "chiptune" | "music_box" | "bell" }; // how a task that ended or waits is told (lib/alerts.svelte.ts)
  main_model: { id: string; quant: string } | null;
}

export type ReviewMode = "working" | "branch" | "commit";

export interface Finding {
  id: string;
  severity: "bug" | "security" | "performance" | "style" | "suggestion";
  line: number | null;
  title: string;
  explanation: string;
  old_code: string;
  new_code: string;
  source: "model" | "python" | "ruff";
  code: string;
  change: ChangeView | null;
}

export interface FileReview {
  path: string;
  status: string;
  additions: number;
  deletions: number;
  patch: string;
  state: "waiting" | "reviewing" | "done" | "skipped" | "error";
  skipped: string | null;
  summary: string;
  findings: Finding[];
  error: string | null; // the detail, in English
  error_code: string | null; // what to say: refusal.<code>
}

export interface Review {
  id: string;
  repo: string;
  repo_path: string;
  target: { mode: ReviewMode; base: string | null };
  status: "running" | "done" | "stopped" | "error";
  created: number;
  overview: string;
  files: FileReview[];
  error: string | null; // the detail, in English
  error_code: string | null; // what to say: refusal.<code>
}

export interface ReviewSummary {
  id: string;
  repo: string;
  target: { mode: ReviewMode; base: string | null };
  status: Review["status"];
  created: number;
  files: number;
  findings: number;
}

// The model store (app/market.py, models/market.py).
export interface Fit {
  quant: string;
  size_bytes: number;
  fits: boolean;
  placement: "gpu" | "split" | "cpu" | null;
  gpu_layers: number;
  total_layers: number;
  cpu_expert_layers: number;
  context: number;
  est_decode_tps: number;
  measured: boolean; // the speed was measured on this computer, else it is an estimate
  needed_bytes: number | null;
  quality: number;
  recommended: boolean;
  installed: boolean;
}

export interface Offer {
  model_id: string;
  name: string;
  repo: string | null;
  params_b: number;
  context_max: number;
  source: string; // "catalog", "hf", "ollama", "local"
  fits: Fit[];
  top?: boolean; // the planner's own pick for this computer
  in_use?: boolean; // installed list only
  managed?: boolean; // installed list only: Meitapo owns the files and deletes them
  main: boolean; // it can be the main model (a guard or reviewer model cannot)
}

export interface Listing {
  repo: string;
  downloads: number;
  likes: number;
  updated: string;
  license: string | null;
  gated: boolean;
}

export interface GitRef {
  kind: "head" | "branch" | "remote" | "tag";
  name: string;
  current: boolean;
}

export interface GitCommit {
  hash: string;
  parents: string[];
  author: string;
  when: number;
  subject: string;
  refs: GitRef[];
  lane: number;
}

export interface GitEdge {
  child: number; // places in GitHistory.commits
  parent: number | null; // null: beyond the commits listed
  lane: number;
}

export interface GitHistory {
  commits: GitCommit[];
  edges: GitEdge[];
  lanes: number; // 0: no graph (a search leaves commits out)
  more: boolean;
  branches: { name: string; current: boolean }[];
  uncommitted: number;
}

export interface GitFile {
  path: string;
  old_path: string | null;
  status: "added" | "modified" | "deleted" | "renamed";
  additions: number;
  deletions: number;
  binary: boolean;
  patch: string;
  truncated: boolean;
  omitted: boolean; // none of the diff is given: too big
  secret: boolean;
}

export interface GitDetail {
  hash: string; // "" for the changes not committed yet
  parents: string[];
  author: string;
  email: string;
  when: number;
  committer: string; // only when it differs from the author
  committed: number;
  message: string;
  refs: GitRef[];
  files: GitFile[];
  more_files: number; // changed, but not listed
}

export interface GitPull {
  number: number;
  title: string;
  state: "open" | "draft" | "merged" | "closed";
  author: string;
  base: string;
  branch: string; // the one it brings
  fork: boolean; // that branch is in another repository
  head: string; // that branch's last commit
  merge: string; // the commit that brought it into the base, once merged
  url: string; // "" when there is no page to open
  review: "" | "approved" | "changes_requested" | "required";
  ok: number; // checks that passed
  pending: number;
  failed: string[];
  body: string;
}

export interface GitPulls {
  repo: string; // owner/name
  pulls: GitPull[];
  here: string[]; // their commits that are in the local repository
}

export interface Download {
  id: string;
  repo: string;
  quant: string;
  name: string;
  done: number;
  total: number;
  status: "running" | "done" | "failed" | "cancelled";
  error_code: string | null;
  model_id: string | null;
}

/** A commit (or what is not committed) explained by the model (app/explainer.py). */
export interface Explanation {
  project: string;
  what: string; // a commit's hash, or "working"
  model: string;
  status: "waiting" | "writing" | "done" | "stopped" | "error";
  text: string;
  cut: "" | "length" | "loop"; // why the answer is not whole
  read: number; // files the model got whole
  partly: string[]; // got only the beginning of
  left_out: { path: string; why: string }[];
  error_code: string | null;
  error: string | null;
  stale: boolean; // the changes not committed moved on since
  created: number;
}

export type AppEvent = (
  | { type: "explanation"; explanation: Explanation }
  | { type: "review"; review: Review }
  | { type: "reveal"; chat_id: string }
  | { type: "reviews"; reviews: ReviewSummary[] }
  | { type: "runtime"; state: RuntimeState }
  | { type: "chats"; chats: ChatSummary[] }
  | { type: "projects"; projects: Project[] }
  | { type: "tasks"; tasks: Task[]; revision: number }
  | { type: "chat"; chat: Chat }
  | { type: "delta"; chat_id: string; message_id: string; content: string; reasoning: string }
  | { type: "message"; chat_id: string; message: Message }
  | { type: "settings"; settings: Settings }
  | { type: "mcp"; servers: McpStatus[] }
  | { type: "market"; downloads: Download[] }
  | { type: "pulls"; pulls: PullWatch[] }
  | { type: "previews"; previews: PreviewView[] }
) & { seq?: number };

/** A port something listens on, and the address that reaches it from this computer. */
export interface RunListen {
  port: number;
  url: string;
  public: boolean; // open to the network, not only to this computer
}

/** What would go to the model of an output (decision 125): the end that fits, the obvious secrets hidden and counted. */
export interface LogPrepared {
  text: string;
  hidden: Record<string, number>; // by kind: token, password, private_key, secret
  chars: number;
  cut: boolean; // only the end of it
}

export type ContainerAction = "start" | "stop" | "restart";

/** A program of the user's that listens on a port and lives in the project's folder. */
export interface RunProgram {
  pid: number;
  name: string;
  command: string;
  folder: string; // where in the project: "." or "web"
  listens: RunListen[];
  started: number;
}

export interface RunContainer {
  engine: "docker" | "podman";
  id: string;
  name: string;
  image: string;
  service: string;
  state: string; // running, exited, paused, ...
  running: boolean;
  health: "" | "healthy" | "unhealthy" | "starting";
  listens: RunListen[];
  started: number; // 0: it never ran
  ended: number; // 0: it has not ended
  exit_code: number; // of one that does not run
  error: string; // why the engine could not start it
  kept_out: string[]; // where folders are mounted that SELinux keeps it from reading
}

export interface RunEngine {
  name: "docker" | "podman";
  state: "ok" | "down";
  detail: string; // what the engine said, when it is down
}

/** What runs for a project (decision 118). */
export interface RunningNow {
  programs: RunProgram[];
  containers: RunContainer[];
  engines: RunEngine[];
  notes: { code: string; message: string }[];
  previews: PreviewView[];
}

/** One note of what went to the model (core: meitapo/tomodel.py). No secret and no message text is in it. */
export interface SentEntry {
  at: number; // seconds
  kind: "sent" | "withheld";
  chat: string; // the chat's id, "" when there is none
  purpose?: string; // "step", "question", "explain", "name" (kind "sent")
  messages?: number;
  chars?: number;
  hidden?: Record<string, number>; // the kind of secret -> how many were hidden in the request
  what?: "read" | "write"; // kind "withheld": what the model asked for
  path?: string; // and which file, as the model named it
}
