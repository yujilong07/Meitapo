# Meitapo — notes for agents

Read README.md first (goal, layout, roadmap). The details live in `docs/`:

| Read | When |
|---|---|
| [docs/architecture.md](docs/architecture.md) | before touching more than one module: layers, boundaries, where state lives |
| [docs/agent-loop.md](docs/agent-loop.md) | before changing `app/chat.py`, `agent/guided.py`, `agent/tools.py`, `agent/web.py` |
| [docs/testing.md](docs/testing.md) | before writing tests or reading an eval round |
| [docs/decisions-index.md](docs/decisions-index.md) | to find a decision: one line each; then read only that entry of [docs/decisions.md](docs/decisions.md) (`sed -n '/^## 45\./,/^## 46\./p'`), before reversing a design choice; add an entry for a new one, then `.venv/bin/python tools/decisions_index.py` |
| [docs/practices.md](docs/practices.md) | before adding a working habit for the models: what is done, what is next |
| [docs/branching.md](docs/branching.md) | before opening a branch or a PR: the rules, and what agents may do |

Skills in `.claude/skills/`: `handoff` (how to hand a change to the owner),
`eval-report` (how to read a `meitapo eval` round and fix whole classes of failure).

## Working agreement
- Claude writes the code; the project owner reviews every change. Keep each
  change small and coherent, with tests, and explain design decisions in the
  hand-off so the review is easy (see the `handoff` skill).
- Talk to the owner in Ukrainian. Code, comments, docs and commit messages are in English.
- Commit finished changes on a branch. Pushing a branch and opening a pull request is allowed (the owner's standing
  permission, 2026-12-17); **never push to `main` and never merge**, unless the owner says so in that message. Work goes in
  small PRs from short-lived branches: [docs/branching.md](docs/branching.md).
- **Verify before you stop.** Before finishing, check yourself that the feature you
  built works, and stop only when it does: run the tests that cover it and then the
  whole suite, and use the feature through its real code path (the CLI, the API, a
  real request, the built interface). If a check fails, fix it and check again. The
  owner should not have to find what a run would have shown. In the hand-off, say what
  was run and what it showed, and what could not be checked (and why).
- Real-model runs are slow on the owner's laptop: keep them short and bounded
  (`meitapo eval --only ID --minutes N`), and say so before starting a long one.
- Give shell commands for the owner one per code block (a pasted block runs them all).

## Lessons that bit us
- **A note that implies a result becomes a lie.** "Already done above" made a 1.7B
  model report search results that never existed. Notes and tool errors state facts
  (what failed, why) and what to do next; they never say "try again" for something
  that will fail again.
- **A note that explains becomes the topic.** Told that the computer slept and the GPU
  model was started again, Qwen3 1.7B wrote about resuming training instead of the story
  it was writing. Notes to the model say what happened to the work and what to do next;
  why is the user's to read, on the cards.
- **The laptop sleeps.** A run that hangs for no reason in the code: look for a suspend
  in `journalctl` first. A model on a GPU may not survive sleep (decision 70).
- **Small models take the easy exit**: asking the user, declaring it done, copying an
  earlier answer. The app detects it and pushes back (bounded), never trusts it.
- **Rewriting history costs minutes on a CPU** (the prompt cache keys on the prefix).
- **A worker thread that ends kills its child processes** (PR_SET_PDEATHSIG): start
  them via `engines/server.py`'s spawner thread.
- **DuckDuckGo refuses automated searches from some connections.** Never try to get
  around a bot check; use sources that allow programs (Brave's API, Wikipedia) and say
  which one answered.
- **Per-framework fixes pile up and never cover the next case.** Fix the general path.
- **llama.cpp's `-ngl` counts the output layer**: N of N layers left layer 0 in RAM, and
  every "whole on the GPU" model ran 9-15% slow until a memory check showed it. Check
  what the engine does (`llama-fit-params`, `llama-bench`), not what our flags mean to us.
- **The agent core was tuned on one machine and one model** (a 2017 CPU laptop, Qwen3
  1.7B, coding tasks only). On a stronger machine plain answers came out cut, blank or
  weak, from defects nobody had measured. Users run anything from weak laptops to
  multi-GPU boxes: check every core change on several model sizes (at least the smallest
  and the largest a plan can pick) and measure plain answers, not only coding tasks.
  Settings come from the model or the machine (headers, the plan, measurements), never
  from constants tuned on one of them.

- **The size setting zooms the page**: rectangles, pointer positions and `innerWidth` come in
  the window's pixels, CSS `left`/`top`/widths are the interface's. At size 15 the "..." menu
  opened beyond the window's edge and nobody saw it, since every check ran at 13. Divide what
  comes from the window by `uiScale()`, and check new positioning at another size.

## Conventions
- Python ≥ 3.11, src layout, pydantic v2 models (`frozen=True, extra="forbid"`) for values;
  the state the app works on (chats, tasks, reviews) is mutable (decision 40).
- An error the user sees is a `Refusal` with a code the interface translates (decision 39).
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
- The model's access (files, commands, internet) follows Claude Code's model: every
  write, command, web request and MCP call is approved (a command may be approved in advance
  by a rule only the user makes, decision 44; an MCP tool allowed "always", decision 45); secrets and Meitapo's own data are never
  reachable, nor the values of a project's `.env` and keys (decision 119); local addresses are never opened. Details: docs/agent-loop.md.
- The agent loop is app-led and a task never stops silently (result, honest report,
  or one precise question). Generated projects are checked from the outside, the same
  way in every language. Details: docs/agent-loop.md.
- Model data lives in `src/meitapo/catalog/models.toml`, not in code. Model
  architecture is read from GGUF headers (`models/derive.py`), never guessed.
- Speeds shown to the user are estimates unless `meitapo bench` measured the
  machine; say which. Agent designs must reuse the prompt cache.
- Each way a model misbehaves gets a scripted test in `tests/test_misbehaviour.py`;
  each kind of task gets an eval scenario. Tests pin behaviour, not the wording of
  instructions to the model. Details: docs/testing.md.
- Network code takes an `httpx.Client` so tests use `httpx.MockTransport`;
  tests never touch the network or need a real model.

## Commands
```bash
.venv/bin/pytest                          # tests (Flatpak sandbox: via flatpak-spawn --host)
.venv/bin/ruff check src tests            # linter (also on staged files before a commit)
.venv/bin/mypy                            # types (also before a commit that changes src)
.venv/bin/meitapo                         # the desktop app
npm --prefix frontend run check|build     # type-check / build the interface
.venv/bin/meitapo hw                      # detect this machine
.venv/bin/meitapo plan [--profile F.json] [--speed fast|balanced|quality]
.venv/bin/meitapo models list|show|pull|import|rm
.venv/bin/meitapo engine install|status
.venv/bin/meitapo serve [--model ID] | bench [--model ID] [--tune]
.venv/bin/meitapo eval [--minutes 30] [--only IDS] [--new-round] [--report]
git config core.hooksPath .githooks       # once per clone: the pre-commit checks
```
