<p align="center"><img src="src/meitapo/app/icon.png" width="144" alt="Meitapo: an axolotl on the letter M"></p>

# Meitapo

A local-first agent harness for local LLMs. The goal: get as close as possible
to cloud assistants using only models that run on your own machine — with
tools, web access, a second model that reviews the agent's actions, and an
offline desktop GUI that shows every step.

Meitapo adapts to the hardware it runs on, from a 2017 laptop with no usable
GPU to multi-GPU workstations and Apple Silicon.

> Status: early, working. The desktop app sets itself up, chats, and works on tasks
> in a project folder: it reads and edits files (each write a diff you approve, with
> undo), runs commands and web requests you approve, and checks its own work. How far
> a given model gets on a larger project is measured, not promised: `meitapo eval`
> (the `deskflow-mini` scenario scores nine business rules).

## Quick start

```bash
python3 -m venv --system-site-packages .venv   # system GTK/WebKit for the window (Linux)
.venv/bin/pip install -e ".[dev]"
.venv/bin/meitapo                              # opens the app
.venv/bin/meitapo shortcut                     # adds Meitapo to the application menu
```

On first launch the app detects the hardware, recommends a model, and after
you confirm, downloads llama.cpp and the model. Later launches start the
model straight away. Closing the window stops the model and frees its memory.
The first launch from a source checkout also builds the interface (needs
Node.js); `npm --prefix frontend run build` rebuilds it after UI changes.

Command line tools for the same pieces:

```bash
meitapo hw | plan [--speed fast|balanced|quality] [--profile F.json]
meitapo models list | show REPO [--quant Q] | pull [--plan] | import FILE|--ollama | rm ID
meitapo engine install | status
meitapo bench [--model ID] [--tune] # measure real speed (--tune: also find the fastest engine settings)
meitapo serve [--model ID]          # llama.cpp's own test page + OpenAI-compatible API
meitapo app --no-window             # the core without a window (prints its address)
meitapo eval [--minutes 30] [--model ID]  # real tasks, unattended, scored; continues next time
```

Data lives in `~/.local/share/meitapo` (Linux; set `MEITAPO_HOME` to move it):
models, llama.cpp builds, chats, settings, logs and speed calibration.

## How planning works

1. **Detect** CPU (cores, AVX2/NEON…), RAM, GPUs (vendor, VRAM, driver, usable
   backends: CUDA, ROCm, Metal, Vulkan), unified memory, and free disk.
   Driver problems are reported (e.g. an NVIDIA GPU on `nouveau` has no CUDA).
2. **Know the models.** The catalog (`catalog/models.toml`) and installed
   models; architecture comes from GGUF headers, read even remotely, so
   hybrid models (attention + SSM layers) and MoE are costed correctly.
3. **Budget** free RAM and VRAM, keeping a reserve for the OS and other apps.
4. **Fit** every model × quantisation × context size × KV-cache type:
   fully on GPU, split by layers between GPU and CPU, every layer on GPU but
   some layers' MoE experts in RAM (`--n-cpu-moe`), or CPU only. Bytes are placed
   as llama.cpp places them (from the file's tensor table): the input embedding in
   RAM, the output matrix on the GPU with any layer.
5. **Estimate speed** at 4K tokens of context in use (an agent mid-task):
   generation = weights read at weight bandwidth + KV cache read at
   attention bandwidth; prompt processing = compute rate / active params (a
   split's prompt is read on the GPU whole, plus the time to copy the layers kept
   in RAM to it).
   The app measures all three the first time a model runs on a machine
   (`meitapo bench` does it by hand); a model of another size, and the first
   model split between GPU and CPU, are measured once more: a token's fixed cost
   and what a split adds are measured too, not guessed.
6. **Choose** the strongest main model that reaches the speed target, then a
   small *guard* model for checking risky actions, then a *reviewer* from a
   different model family — each only if memory and speed allow. Otherwise
   the guard falls back to the main model or to rules, and the reviewer to the
   main model with a fresh context.
7. **Size the context** from the model and the machine, not a fixed number: what
   agent work needs (32K) when it costs at most 15% of speed, then up to the
   model's own maximum (its header) while that costs no speed: no layer leaves the
   GPU, and generating with the whole context in use keeps half the speed.

The planner is a pure function, so it is tested against fixture profiles of
hardware we do not own (`tests/fixtures/profiles/`).

## Layout

```
frontend/       the interface: Svelte 5 + TypeScript, built into src/meitapo/app/static
src/meitapo/
  app/          desktop app: window, local API (FastAPI), model runtime, chats
  agent/        tools, access policy, proposed changes with approve/undo, web search and pages
  review/       code review: git diff, exact checks, the model as reviewer
  eval/         `meitapo eval`: scenarios (data) run with a real model, judged from outside
  hardware/     detection: types.py (data), probes.py (parsers), detect.py
  catalog/      model specs, models.toml (seed data), memory estimates
  models/       GGUF header reader, Hugging Face client, local model store, the store's judging
  engines/      llama.cpp install, llama-server process, benchmark
  planner/      budget, fitting, speed model, role allocation
  calibration.py  measured speeds per machine
  download.py   resumable, checksum-verified downloads
  cli/          command-line interface
tests/          unit tests, fixture hardware profiles, fake llama-server;
                test_misbehaviour.py: every known way a model fails, scripted
```

## Roadmap

1. ✅ Hardware profile, model catalog, planner
2. ✅ Model downloads and import, llama.cpp install and serving, benchmark; ✅ a model
   store: any GGUF model on Hugging Face, judged for this machine before it is downloaded;
   ✅ a GGUF file the user already has, added from the store where it lies; ✅ Ollama's,
   LM Studio's and Hugging Face's cache models found and used where they lie
3. ✅ Desktop app (window, automatic setup, chat) and the agent core: ✅ tool
   calls constrained by JSON schema, ✅ file access with permissions, diffs and undo,
   ✅ MCP servers the user adds;
   ✅ a task plan that outlives the context; ✅ hooks the user sets (a check after a
   write, before a command, at the end of a task); the working habits the models get
   are in docs/practices.md
4. ✅ Code review: explains a change, finds problems (exact checks first, then
   the model), teaches better practice, suggests fixes to approve
5. ✅ Web search and reading (Brave Search with your key, DuckDuckGo, Wikipedia; each request
   approved); context help (✅ finished tasks
   compacted, ✅ search in files)
6. ✅ Guard (before actions: a risk in a command's words, or a file that runs code, is asked every time; a model check is next) and ✅ review loop (after tasks: the supervisor)
7. Coding toolset (✅ sandboxed shell: commands, hooks and trial runs run in bubblewrap; tests) and ✅ evals; ✅ engine flags tuned per machine;
   ✅ tasks on a board, ✅ projects with features (✅ issues in GitHub and ✅ in Jira; ✅ pull requests with an opt-in auto-merge); ✅ a project's
   memory and skills; ✅ a big request split into features the user starts one by one
8. Images (understanding and generation) and offline voice
9. Tools inside the app, so the user never has to leave it: ✅ first a preview of what
   the model built (a site or a web service, started for the user and shown in a window
   of the app, as Claude shows artifacts: a project's menu, "Preview…", decision 101; the user
   does not have to type the start command: the one that served before, one the project's files
   declare, or one the model reads out of them, decision 103; an error it shows goes to the model
   by one press, checked with the same command, decision 105); then other tools as plugins of one shape (what
   a tool shows, what it may do, which approvals it needs). The preview is untrusted
   code: its own native window and local address, never the app's page, token or API
   (the owner's choice, 2026-12-13: a separate window, not a panel; the project runs in
   its own folder after the user approves its start command, the copy stays for the
   app's own checks). Then, as the owner agreed on 2026-12-14, roughly in this order:
   ✅ a panel of what runs for a project (programs on a port, containers, previews, their output: a project's menu,
   "What's running…", decisions 118 and 124: start, stop and restart a container, ask a program to end, by a press;
   and an output explained by the model on a press, after the text that goes is shown: decision 125); exact errors from a language
   server, as the model reads them; a terminal (xterm.js, bundled); ✅ a git panel
   (commits, branches, history: the base for GitHub and Jira; a project's menu, "Git
   history…", decision 111; ✅ the model explains a commit on request, decision 115; ✅ pull
   requests on the graph, decision 117); undo by the task's steps;
   an "explore" helper with a fresh context that sums up a large project for a small
   model; a plan mode (the plan approved before the work); ✅ a notice when a task
   ends or waits for the user; a test panel; viewers for markdown, images, CSV and PDF; a screenshot checked by
   a model with vision (for interfaces); a sandbox or container for running projects
   from elsewhere; formatters and linters as toolchain data; code search with a preview
   of the replacement; files side by side with each change approved by hunk; scheduled
   tasks.

10. Attachments and teaching a model from the user's own material (planned, after 8 and 9). The
   model is trained up to a date and may not know a practice the user works by. So the user can
   attach files (text and PDF first, then photos and video) to a chat or a project, and can
   fine-tune any installed model on them, so it learns from the material: say, the best
   practices in a FastAPI book. Plan: the attachment goes through the same rules as a file the
   model reads (the user picks it, the model never reads secrets or Meitapo's data); training
   runs on this machine within what the planner says it fits; each result is a separate model
   the user can switch to and back from, the base model stays as it was; every result is
   measured against the base model with the eval scenarios before the user is told it learned
   something. Training is for knowledge and working habits; it must not remove the base model's
   refusals of harmful requests, and the eval checks that. The user is responsible for the
   rights to the material they add.

11. Help inside the app, and research when stuck (planned, 2026-12-17). The app explains itself: every
   setting says what it is, what to put there, an example and what happens when it is left empty (an
   MCP server's "command" and "environment" were not clear); an empty screen names the next step;
   while working, one short hint at most, shown once. And when a model is stuck on a concrete error
   (the same one twice, an unknown name), the app itself searches: it builds the query from the error
   (no code, no paths, secrets masked), shows it for approval, and reads sources that need no card
   (Stack Exchange's API, official documentation, DuckDuckGo) before it hands the model an excerpt.

