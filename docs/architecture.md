# Architecture

Meitapo is one Python process (the core) plus a native window that shows a bundled
web interface. The core starts llama.cpp's `llama-server` as a child process and talks
to it over HTTP (OpenAI-compatible API). Nothing runs in a browser and nothing needs
the internet except model downloads and, when the user approves it, web search.

```
 window (pywebview: WebKitGTK / WebView2 / WKWebView)
   │  bundled Svelte UI (frontend/ → src/meitapo/app/static/)
   │  REST + WebSocket, 127.0.0.1 only, session token, Host/Origin checks, strict CSP
   ▼
 app/server.py ──► app/runtime.py ──► engines/ (install llama.cpp, start llama-server)
   │  (server.py guards every request and serves the page and the socket; app/routes/ holds the API,
   │   one module an area)
   │                     ▲                         ▲
   │                     └── planner/ ◄── hardware/ + catalog/ + models/ + calibration.py
   ├──► app/reviewer.py (a stronger installed model reviews the work, started for it;
   │                     the planner picks it: choose_reviewer)
   ├──► app/market.py (the model store: catalog and Hugging Face models judged by the
   │                   planner, downloads beside the running model; models/market.py)
   ├──► app/github.py (issues and pull requests in the project's repository through the gh program; installs
   │                    the pinned gh when there is none; github/ holds the install and gh calls; github/listing.py
   │                    lists the pull requests the history draws, decision 117)
   ├──► app/pulls.py (pull requests Meitapo merges when they are ready: the user's tick in the pull
   │                   request sheet; a list on disk, a look about once a minute; github/merge.py judges; decision 99)
   ├──► app/preview.py (the preview of what the model built: a static site Meitapo serves itself, or a start
   │                     command the user approves, run in the sandbox; shown in a native window of its own, apart from
   │                     the app; agent/serving.py holds the process pieces shared with trial runs; decision 101;
   │                     agent/launch.py finds the command, so the user does not type it: decision 103; app/faults.py
   │                     notices what a started server answers wrongly, and one press makes it a task: decision 105)
   ├──► history.py (a project's git history for the window: commits laid out in lanes, one commit's files and
   │                diffs; gitread.py runs git with nothing the repository names, review/source.py uses it too;
   │                decision 111)
   ├──► app/explainer.py (a commit explained by the local model: streamed, one at a time, kept by hash and
   │                      language; explain.py chooses what of the diff it is given and words the question;
   │                      decision 115)
   ├──► secretfiles.py (which files hold secrets, by name: never committed by the app, their diffs never
   │                    given to the model, and their values never read or written by its tools: a command and a
   │                    trial see the sample, `.env.example`, in their place; decisions 116, 119)
   ├──► redact.py, tomodel.py (the obvious secrets hidden in every request to the model, by kind, and a note of each
   │                           request and refusal in `sent.jsonl` of the data folder: no secret, no message text;
   │                           app/routes/sent.py serves it; every place that asks the model goes through
   │                           `tomodel.current().outgoing`, which a test keeps true; decision 120)
   ├──► running.py (what runs for a project: programs that listen from its folder, found through the system's
   │                socket table, and its docker and podman containers, asked in fixed words with no environment;
   │                looking is read only, starting and stopping is the user's press; app/routes/running.py serves
   │                it; decisions 118, 124; an output explained by the model on a press: app/explainer.py, 125)
   ├──► app/jira.py (issues in Jira Cloud through its REST API, with the token from the settings;
   │                 jira/api.py holds the rules and the requests; decision 95)
   ├──► app/notifier.py (the system's notification when the window asks: a task ended or
   │                     waits while the window is not in front; decision 71)
   ├──► app/chat/    (chats, the task queue, the agent loop: service.py is ChatService, the loop's pieces are the
   │                  modules beside it; tasks in app/tasks.py, projects and their features in app/projects.py;
   │                  decision 126)
   │       ├── app/project_files.py a project's memory and skills, read and saved by the user
   │       └── app/folders.py      opens a project's folder in the file manager (a desktop action)
   │       ├── agent/tools.py      the model's tools (files, commands, web)
   │       ├── agent/workspace.py  where the model may read and write; when to ask
   │       ├── agent/changes.py    proposed edits as diffs: approve, apply, undo
   │       ├── agent/guided.py     app-led builds and repairs (narrow JSON questions)
   │       ├── agent/structured.py one narrow JSON question, with room for reasoning
   │       ├── agent/codecheck.py  what a written file shows is wrong (syntax, missing modules, stubs)
   │       ├── agent/escapes.py    line breaks a model wrote as \n, read as breaks
   │       ├── agent/permissions.py the user's rules: commands run without asking, or never
   │       ├── agent/sandbox.py     the sandbox an approved command runs in (bubblewrap)
   │       ├── agent/mcp.py        MCP servers the user adds: started, listed, called (stdio)
   │       ├── agent/supervisor.py a fresh-context review of a task's work before its result
   │       ├── agent/plan.py       the model's task plan (update_plan), read from the chat
   │       ├── agent/instructions.py the user's and a project's instructions (AGENTS.md) and memory
   │       │                       (.meitapo/memory.md) for the prompt
   │       ├── agent/skills.py     a project's skill guides (.meitapo/skills), listed for the prompt
   │       ├── agent/split.py      a big request split into features (a form from the model)
   │       ├── agent/trial.py      start a program like its user would and use it
   │       ├── agent/serving.py    start a program in its own session, collect its output, find where it serves
   │       ├── agent/launch.py     how a project is started: what its files declare, else what the model reads
   │       ├── agent/toolchains.py recipes from catalog/toolchains.toml
   │       ├── agent/facts.py      exact facts about a project (definitions, imports)
   │       └── agent/web.py        search and page text, with the SSRF guard
   └──► review/      code review of a git diff (exact checks first, then the model)

 eval/  `meitapo eval`: the same ChatService, unattended, judged from outside
 cli/   the same pieces from the command line
```

## Layers and their rules

| Layer | What it does | Rule |
|---|---|---|
| `hardware/` | detects CPU, RAM, GPUs, drivers | probes = runner (OS) + parser (text → data); never raise, unknown + `Note` |
| `catalog/`, `models/` | model specs, GGUF headers, downloads | model data in `models.toml`; architecture read from GGUF, never guessed |
| `planner/` | picks model, quant, context, placement | a pure function: profile in, plan out; tested on fixture profiles |
| `engines/` | llama.cpp install, server process, bench, tuning | children started via the spawner thread (PR_SET_PDEATHSIG) |
| `github/` | the gh program: pinned release install, probes, issue and pull request creation; `pull.py` the git side of a pull request (branch, one commit, push); `merge.py` what gh says of a pull request, whether it is ready, and the merge | no shell; the login stays in gh; git runs with prompts off and literal paths; tests use a fake gh, real git in scratch repositories and `httpx.MockTransport` |
| `jira/` | Jira Cloud issues through the REST API | the site must be https on atlassian.net; the token goes nowhere else; tests use `httpx.MockTransport` |
| `calibration.py` | measured speeds and tuned flags per machine | speeds shown are estimates unless measured; say which |
| `agent/` | tools, policy, changes, guided flows, trials, web | logic pure where possible; network takes an `httpx.Client` |
| `app/` | API server, runtime state machine, chats and the loop | the API is a security boundary (it edits files) |
| `review/` | code review | fresh context per file; fixes become proposed changes |
| `eval/` | real-model scenarios | confined auto-decider; judged only from outside |
| `frontend/` | Svelte 5 runes + TypeScript | all UI text via `lib/i18n.ts`; model output via DOMPurify |

Which layer may import which is a test, not a habit (`tests/test_layers.py`, decision 122): the machine (hardware, catalog,
calibration, download, planner, models, engines, and the leaf modules they share) knows nothing above it; `agent` knows no
window, API or command line; the services (review, github, history, explain, jira, running, settings) know no window or
command line; `app` holds the chats, the API and the window's server, and only `app/desktop.py` imports the native
window; only `cli` imports the app. A lower layer never imports a higher one, so the machine's core never jumps straight
into the window. Two imports that break it today are listed in the test as debt.

## Where state lives

`~/.local/share/meitapo` (or `$MEITAPO_HOME`): `settings.json` (main model, speed,
reasoning, trusted folders, search key, appearance), `chats/<id>.json`, `tasks.json` (every request and its stage), `projects.json` (projects, their folders and features, and the command that last served each), `changes/` (diffs with before/after for undo), `explanations/` (commits the model explained),
`calibration.json` (measured speeds, tuned engine flags), `models/`, `engines/`,
`logs/`, `eval/<model>-<quant>/<round>/` (results.jsonl and transcripts).
The model can never reach this folder (see `agent/workspace.py`).
How the interface looks (theme, accent, density, size, language, the widths of the sidebar and
the task list) is in `settings.json`
too: the window runs in private mode on a new port each launch and keeps nothing itself.
The page is served with it in a `<meta>` tag (`server.py`), applied before the first paint
(`frontend/src/lib/appearance.svelte.ts`).
A setting that changes the plan (speed) is saved at once and applies when the model
restarts; `runtime.speed` says what the running model was planned for, so the interface
can tell when a restart is due (`POST /api/runtime/restart`, refused while a task runs).

## Data flow of one chat message

1. The UI posts the message; `ChatService.send` makes it a task (`app/tasks.py`). One
   task runs at a time, in the order sent (one model serves every chat); the others
   wait as `queued` and join their chat only when they start. A running task's stage
   is `running`, `checking` (the app runs and debugs the work) or `waiting` (a request
   waits for the user; the queue waits too); it ends `done` (answered, asked, reported)
   or `stopped`. A stopped task, or one Meitapo's closing interrupted, can go on where
   it stopped (`ChatService.resume`, decision 50); the queue starts only while the model
   is ready (the runtime's `ready` event). After the computer slept, the runtime starts
   a model on a GPU again (`model_restart`, then `ready`), and the task it cut short goes
   on by itself (decision 70). The UI gets every change as a `tasks` event. A task also says which
   tool call runs now (`step`), how many it made, the stage it waits in (`waiting_in`)
   and whether the app checked the work (`checked`). The window (decision 46) lists a
   chat by its latest task (`frontend/src/lib/nav.svelte.ts`): waiting for the user,
   running, queued or done, with one line on why; the open chat shows the stages of
   that task, and a project's board puts its chats in the column of their stage.
2. `_turn` decides who leads (see [agent-loop.md](agent-loop.md)): a guided build,
   an app-led repair, or the free loop of one tool call per step.
3. Every tool call that touches the user (reads outside trusted folders, writes,
   commands, web) waits for an approval the UI shows as a card.
4. Events (`EventBus`) stream every change of a message to the UI's WebSocket.
5. The chat is saved after every step; a finished task is later sent to the model
   compacted.

A chat can belong to a project (`Chat.project`), as a chat about the whole project or as
the chat of one of its features (`Chat.feature`). Such a chat tells the model the project's
folder (and the feature) in the system prompt, the same text at every request, and the
app reads a request that names no path as being about that folder (`_placed`): it opens
the folder first, checks it after changes and builds into it. In the window a project is
a place in the sidebar: its chats and its reviews (by folder) are its tasks.

See also: [agent-loop.md](agent-loop.md) (how a task runs), [testing.md](testing.md)
(how failures are found), [decisions.md](decisions.md) (why things are the way they are).
