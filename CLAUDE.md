# Meitapo — notes for agents

Read README.md first (goal, layout, roadmap).

## Working agreement
- Claude writes the code; the project owner reviews every change. Keep each
  change small and coherent, with tests, and explain design decisions in the
  hand-off so the review is easy.
- Talk to the owner in Ukrainian. Code, comments, docs and commit messages are in English.
- Never commit or push unless asked.

## Conventions
- Python ≥ 3.11, src layout, pydantic v2 models (`frozen=True, extra="forbid"`) for data.
- Logic is pure and I/O lives at the edges: probes split into a runner (touches
  the OS) and a parser (text → data); the planner takes a profile and returns a plan.
- Probes never raise. A failed probe means "unknown" plus a `Note`.
- User-facing explanations are `Note(code, message)`. `code` is stable (the GUI
  will translate by it); `message` is the English fallback.
- Must run on everything from a weak CPU-only laptop to multi-GPU boxes and Apple
  Silicon. Never hardcode for one machine; add a fixture profile under
  `tests/fixtures/profiles/` when adding hardware-dependent behaviour.
- The GUI must work fully offline: bundle every asset (no CDNs). It is a
  native window (pywebview: WebKitGTK / WebView2 / WKWebView), never a browser
  tab; the owner explicitly does not want a browser-based UI.
- Frontend: Svelte 5 runes + TypeScript in `frontend/`. Pin exact npm versions
  at least two weeks old. Every piece of model output goes through DOMPurify.
  UI text goes through `lib/i18n.ts` (uk and en); the core sends data, not
  English sentences, for anything the UI shows.
- The local API is a security boundary (it will edit files): 127.0.0.1 only,
  session token on every request, Host and Origin checks, strict CSP.
- The internet (`agent/web.py`: DuckDuckGo's HTML page, pages as text) is approved
  per request like a command; addresses on this computer or the local network are
  never opened (checked at every redirect); page text reaches the model marked as
  information, not instructions. Evaluation runs stay offline.
- File access follows Claude Code's model, see `agent/workspace.py`: the model
  names any path; reads outside trusted folders ask (once/always), every write
  is a diff the user approves (unless the folder is trusted "auto"), every
  command is approved, secrets and Meitapo's own data are never reachable.
- System prompts for small models: short, action-oriented, name the reply
  language; nothing that changes mid-chat (it would break the prompt cache).
- History sent to the model: the current task is append-only (never rewrite it: the
  prompt cache keys on the prefix); finished tasks are compacted deterministically
  (`chat.py` `_compact`: request, one line of steps, final words).
- The agent loop is app-led (`app/chat.py` `_turn`): every step is exactly one tool
  call (grammar-enforced), including the control actions `answer`, `ask_user` and
  `build_project`. The app detects no progress (a repeated call, failures in a row,
  the step limit; a repeat only counts while no file changed) and then lets the model
  only answer or ask; code changed inside a project is checked before the final words.
  A check the app cannot fix itself (same failure, a no-op fix, out of rounds) is
  handed back to the model's tool loop with the failure. A task never stops silently:
  it ends in a result, an honest report, or one precise question. Whether a request
  is a new project is decided by its words and the disk (a named folder of code means
  existing work). Folders and files the request names are opened by the app before
  the model's first step, and the model is sent back to work once if it asks the user
  before looking at anything, or ends a repair without changing or running anything.
  A repair in a named folder is app-led like a build: the model names the command
  that shows the problem, the app runs it and debugs it (`_repair`), and the free loop
  only takes over what that cannot fix.
- Generated projects are checked the same way in every language, never per
  framework: toolchain recipes are data (`catalog/toolchains.toml`: setup,
  static check, missing-dependency patterns, start), and `agent/trial.py` starts
  the program as its user would, in a temporary copy, and uses it from the
  outside (pages, links, forms, OpenAPI). Exact facts for the model come from
  `agent/facts.py`. Framework-specific code is a last resort, as an optional
  accelerator on top of the general path.
- Child processes are started via `engines/server.py`'s spawner thread so
  PR_SET_PDEATHSIG does not fire when a worker thread ends.
- Model data lives in `src/meitapo/catalog/models.toml`, not in code. Model
  architecture is read from GGUF headers (`models/derive.py`), never guessed.
- Speeds shown to the user are estimates unless `meitapo bench` measured the
  machine; say which. On CPUs, generation slows sharply as context grows and
  prompt processing is the bottleneck (a 2017 laptop reads ~15 tok/s with a
  4B model), so agent designs must reuse the prompt cache.
- Bugs are found in batches, not one report at a time. Each way a model misbehaves
  gets a scripted test in `tests/test_misbehaviour.py` (the table at its top); each
  kind of task gets a scenario under `src/meitapo/eval/scenarios/` (request, starting
  files, an outside check, a reference solution). `meitapo eval` runs them with the
  real model in bounded sittings; read its report, fix whole classes of failure.
- Network code takes an `httpx.Client` so tests use `httpx.MockTransport`;
  tests never touch the network or need a real model (see
  `tests/fake_llama_server.py`).

## Commands
```bash
.venv/bin/pytest                          # tests
.venv/bin/meitapo                         # the desktop app
npm --prefix frontend run check|build     # type-check / build the interface
.venv/bin/meitapo hw                      # detect this machine
.venv/bin/meitapo plan [--profile F.json] [--speed fast|balanced|quality]
.venv/bin/meitapo models list|show|pull|import|rm
.venv/bin/meitapo engine install|status
.venv/bin/meitapo serve [--model ID] | bench [--model ID] [--tune]
.venv/bin/meitapo eval [--minutes 30] [--only IDS] [--new-round] [--report]
```
