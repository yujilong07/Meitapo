# Decisions

Why things are the way they are. One entry per decision: what, why, what was rejected.
Add an entry when a choice would otherwise be re-argued later; never rewrite an old
one, add a new entry that replaces it.

## 1. A native window, never a browser tab (2026-12-01)

The interface is bundled web code in the system's web view (pywebview). The owner does
not want a browser-based UI, and a local server any browser tab could reach is a risk
once the agent edits files. So: 127.0.0.1 only, a session token, Host and Origin
checks, strict CSP, every asset bundled (works offline, no CDN).

## 2. The app leads; the model fills in small pieces (2026-12-02)

Seen with Qwen3 1.7B in a free tool loop: it announced work and stopped, listed a
folder and stopped, asked the user what it could look up. Asked one narrow question
at a time with the answer's shape fixed by a grammar, the same model does far better.
So builds and repairs are app-led, every step is exactly one tool call, and the app
(not the model) decides when there is no progress. Rejected: a longer system prompt
with rules (small models do not follow long instructions, and it costs prefill time).

## 3. Projects are checked from the outside, the same way in every language (2026-12-02)

Per-framework code does not scale to "any scenario". Toolchains are data, and a trial
run starts the program as its user would and uses it (pages, forms, OpenAPI).
Framework-specific code only as an optional accelerator.

## 4. The prompt cache decides how history is sent (2026-12-02)

On a CPU, prompt processing is the bottleneck (~15 tok/s with a 4B model on the
owner's 2017 laptop). llama-server reuses the cached prefix, so the current task is
append-only and the system prompt never changes mid-chat; finished tasks are compacted
deterministically. Rejected: summarising history with the model (slow, and it rewrites
the prefix).

## 5. Failures are found in batches (2026-12-02)

The owner asked for things to work "out of the box" instead of one bug report at a
time. So: a misbehaviour catalogue of scripted tests, and `meitapo eval` with real
scenarios. The owner's laptop cannot run overnight, so runs are bounded (`--minutes`),
resumable (rounds), and at the lowest CPU priority.

## 6. Engine settings are measured, not assumed (2026-12-02)

Flash attention and batch threads changed speed by ~50% on the owner's laptop, in
either direction depending on the machine. `meitapo bench --tune` measures candidates
and stores the fastest per machine and placement.

## 7. Web search: DuckDuckGo's HTML page, each request approved (2026-12-02)

No account or key needed. Each search or page read is approved like a command, local
addresses are never opened, page text is marked as information, not instructions.
Observed the same day: DuckDuckGo answers 202 with a bot check to automated searches
from the owner's connection, even the first one. Meitapo never tries to get around a
bot check; a refusal is reported to the model as "no results, do not retry".

## 8. How the Claude docs are organised (2026-12-02)

Modelled on the Delegatus repository: a short `CLAUDE.md` with the rules and the
lessons that bit us, the details in `docs/`, recurring workflows as skills in
`.claude/skills/`, cheap checks as a git hook in `.githooks/`. No custom subagents or
orchestration: one developer and one reviewer (the owner). A fresh reviewer agent is
used for large or security-relevant changes, when the owner agrees.

## 9. Search falls back instead of failing: Brave (key), DuckDuckGo, Wikipedia (2026-12-02)

Replaces the "DuckDuckGo only" part of 7. With DuckDuckGo refusing the owner's
connection, search did not work at all. Sources that allow programs are used instead
of getting around the refusal: Brave Search's API (official, needs a key the user gets
and saves in the sidebar; it stays in `settings.json`, readable by the user only, and is
never sent to the interface) and Wikipedia's API (open, no key, but an encyclopedia,
not news). The results name their source, so the model and the user know what they
read. Rejected: a self-hosted SearXNG (setup for the user, and it lives on the local
network, which Meitapo never opens).

## 10. Every device and every model, measured, not one test machine (2026-12-03)

Modules 3–4 were tuned on the owner's 2017 CPU laptop with Qwen3 1.7B and measured on
coding tasks only. On an RTX 4060 laptop with gpt-oss 20B, plain answers came out cut,
blank or weak: no sampling settings were sent (every model ran on llama.cpp's generic
defaults), a reply cut at the context limit was shown as finished, and gpt-oss answered
nothing in the separate words step. None of it showed on the one test machine. So:
- Core changes are checked on several model sizes, from the smallest a weak machine
  gets to the largest a strong one gets (one strong machine can run them all), and
  evals cover plain answers and web questions, not only code.
- Settings come from the model (GGUF header, its repo) or the machine (the plan,
  measurements). Limits that depend on speed come from the plan, not constants.
- Hardware-dependent decisions are tested on the fixture profiles, like the planner.
Rejected: tuning for the stronger machine instead (the same mistake, the other way).

## 11. RAM is the user's; the model takes a fixed share and never grows into the rest (2026-12-03)

On a 15 GiB laptop with an editor and a browser open, the plan took all RAM free at
launch minus 1.5 GiB, then spent what was left on a 32K context. The other programs
grew, the kernel's OOM killer stopped the model and took the editor with it; before
that, swapping made the whole desktop stutter. So:
- The reserve for everything else is a quarter of RAM, at least 2 GiB (half of a tiny
  board's), at most 8 GiB (`planner.ram_reserve`).
- Leftover memory grows the context only on the GPU; RAM (and unified memory, which is
  RAM) never pays for a longer context.
- A model killed by SIGKILL (the OOM killer and systemd-oomd both send it; Meitapo
  stops it with SIGTERM) is reported as running out of memory, and the machine's
  calibration keeps a larger reserve from then on (`raised_reserve`: +10% of RAM each
  time, up to half).
Rejected: reading free memory again while the model runs and shrinking it (llama.cpp
cannot shrink a loaded context; restarting mid-task loses the prompt cache), and
lowering the model's OOM priority (the kernel would kill the user's programs instead).

## 12. Plan only on GPUs the installed build confirmed (2026-12-03)

The hardware probe sees a GPU and its driver, not whether a llama.cpp build can use it.
On an RTX 4060 laptop the CUDA build (Linux archives do not bundle the CUDA runtime)
listed no devices, so llama.cpp ran everything on the CPU, five times slower, with what
the plan meant for VRAM landing in RAM. Nothing said so. So:
- After installing, the build is asked (`llama-server --list-devices`); its devices are
  stored with the install. The planner gets the profile as the build sees it
  (`engines/devices.py confirmed_profile`).
- A GPU build that lists no GPU of its kind is replaced by the next build in
  `fallbacks` (CUDA or ROCm, then Vulkan, which needs only the GPU driver, then the
  CPU), and a note names what it could not load (`ldd`: `libcudart.so.13`).
- The server is pinned to the planned GPUs (`--device`); integrated GPUs are left out
  (their memory is the RAM the plan keeps free), except on unified memory.
Rejected: trusting the driver probe (it was wrong here), and installing the CUDA
toolkit with the package manager (needs admin rights; offered later as a download of
NVIDIA's redistributable runtime, decided by a measurement).

## 13. Use the GPU runtime that is already set up; otherwise Vulkan (2026-12-03)

Some users have the CUDA toolkit (or ROCm) installed, most do not. A CUDA build without
the CUDA runtime sees no GPU (decision 12), and downloading the build to find that out
costs ~230 MB. So before choosing a build, Meitapo reads which libraries the system can
load (`ldconfig -p` and `LD_LIBRARY_PATH` on Linux, `PATH` on Windows;
`engines/llamacpp.py system_libraries`):
- CUDA build only when both `libcudart` and `libcublas` of one major version are there,
  and then the build for that version (CUDA 12 installed: the 12.8 build, not 13.x);
  on Windows always, since llama.cpp publishes the runtime next to the build;
- ROCm build only when `libamdhip64` is there;
- otherwise Vulkan, which needs only the GPU driver, with a note
  (`engine.vulkan_without_cuda`) when an NVIDIA GPU runs through it.
A GPU with no Vulkan still gets the vendor build (nothing else could use it); the
fallback of decision 12 covers the rest. Rejected: always CUDA first (a 230 MB download
that cannot run on most Linux machines), always Vulkan (wastes a working CUDA setup).
Whether downloading NVIDIA's runtime (~450 MB) is worth it is a measurement, not a guess:
offered later with the numbers.

## 14. The first run of a model measures where it is fastest (2026-12-03)

The planner places a model on the GPU, the CPU or both from estimated speeds, and an
estimate can be far off (a small or old GPU, a slow backend on a card, RAM slower than
the tables). Users should not have to know about `meitapo bench`. So the app measures:
- The first time a model runs and a memory pool it uses was never measured on this
  machine, the configuration the planner chose is measured while it is loaded anyway
  (phase `measuring`, ~20 s on an RTX 4060 laptop, ~10 s on its CPU for a 1.7B model).
- When the CPU could be close (its estimate at least half the GPU's, or the plan moved
  to it after the GPU was measured), the CPU is measured too.
- The plan is made again with the measured speeds; if the placement changed, the model
  restarts that way. Once per pool per machine, and once per configuration (a split
  model calibrates no pool on its own): later launches start at once.
- A failed measurement keeps the estimates; a model that dies while measured is
  reported like any crash (memory: decision 11).
- On a GPU the warm-up reads a prompt as long as the measured one: Vulkan compiles
  shaders per batch shape on first use, and without it an RTX 4060 measured 58 tok/s
  for prompts instead of ~7,000 (a 512-token warm-up was not enough).
Rejected: measuring every placement and build on every machine (minutes on a weak
laptop for answers the estimate already gives: an RTX 4090 against laptop RAM), and
a separate benchmark model (another download). Comparing builds (CUDA against Vulkan)
uses the same measurement once a second build can run here (offered with numbers).

## 15. CUDA is offered, tried and kept only if it measures faster (2026-12-03)

Without the CUDA toolkit an NVIDIA GPU runs through Vulkan (decision 13). CUDA may be
faster, but on Linux its build and NVIDIA's redistributable runtime (published by
llama.cpp next to each build: `cudart-llama-bNNNN-bin-ubuntu-cuda-X-ARCH.tar.gz`) are
~700 MB, and on some cards Vulkan is as fast. So (`engines/trial.py`):
- The app offers it (setup screen and status bar) when an NVIDIA GPU with its driver
  runs another build and the CUDA runtime is not installed, with the download size and
  the speed measured now. Offline or no build found: no offer.
- On "try", the CUDA build and its runtime are unpacked into their own folder (the
  runtime's libraries next to llama-server: the build finds them through `$ORIGIN`,
  no system change, no admin rights). The current build keeps running until then.
- Both builds run the user's main model and are measured the same way; the faster one
  per typical agent step (tuning.py) stays, the other download is deleted, and the
  numbers are shown. A CUDA build that still sees no GPU is deleted and says which
  library it could not load.
- The result is kept (`engines/llama.cpp/trial.json`): the offer is made once.
Rejected: downloading CUDA without asking (700 MB, often for nothing), and guessing the
gain from GPU tables (decision 10: measure, do not tune on one machine).

## 16. Ollama's models are used where they lie (2026-12-03)

Users who come from Ollama already have good models on disk (gigabytes each), and an
app that cannot see them looks empty. Ollama's model layer is a plain GGUF file, so
(`models/ollama.py`):
- On every start the app reads Ollama's manifests (`OLLAMA_MODELS`, `~/.ollama/models`,
  the Linux service's `/usr/share/ollama/.ollama/models`) and registers each model's
  file in place (`source = "ollama:<name>"`, never deleted by Meitapo), named as
  `ollama ls` shows it; models Ollama no longer has are forgotten. Also by hand:
  `meitapo models import --ollama`.
- The quant comes from the header (`general.file_type`): the blob's name is a hash.
  Sampling: the file's own `general.sampling.*` first, else Ollama's params layer.
- Only `manifests/` and `blobs/` are read; the Ollama home next to them holds its
  private key.
- A file llama.cpp cannot load is skipped and the app says so: Ollama's own engine runs
  some vision models from one file with the image encoder inside (`v.`/`mm.` tensors),
  which llama.cpp refuses.
Rejected: copying the files (doubles gigabytes on disk) and running models through
Ollama's server (a second engine Meitapo cannot measure, place or pin to a GPU).

## 17. Sliding-window layers are counted as their window (2026-12-03)

Gemma 4 keeps a 1024-token window in 40 of its 48 layers. Counted as full layers its
cache for 32K is ~13 GiB; llama.cpp allocates 527 MiB (measured: 272 MiB for the 8
full layers, 255 MiB for 1536 cells of the 40 windowed ones). The over-estimate split a
model that fits on an 8 GB GPU between GPU and CPU. So `ModelSpec` has `swa_layers`,
`swa_window` and the windowed layers' own heads, read from the header when it says
which layers use the window (`attention.sliding_window_pattern`); a windowed layer
holds its window plus one batch (llama.cpp's n_swa + n_ubatch). Speed estimates read
the window only. Headers that give a window but no pattern (llama.cpp hardcodes some
per architecture) still count every layer in full: an over-estimate, never a guess.

## 18. A step may answer in words; the tool call is no longer forced (2026-12-03)

Replaces "every step is exactly one tool call" in decision 2. Forcing a call each step
(`tool_choice: required`, with an `answer` tool for replies) was tuned on Qwen3 1.7B
coding tasks. Measured on plain questions it made answers worse on every model tried:
- Gemma 4 12B wrote its own call format as the whole reply
  (`<|tool_call>call:answer{}<tool_call|>`): the user would have seen markup.
- Qwen3 1.7B wrote bare JSON calls into its words, invented tool results after them,
  and after reading a file had to call some tool instead of answering, so it searched
  the file again and again.
- Every plain answer cost two requests (the forced call, then the words).

So a step is `tool_choice: auto`: a tool call, or words, which are the answer (one
request). `answer` is no longer offered; a call to it still ends the task (its text is
the answer). What decision 2 guarded against is kept by the app, not by the grammar:
builds and repairs stay app-led, named files are opened first, a repair that ends
without work is pushed back, copied and looping words are cut. A call written as text
in any of the formats seen (Hermes `<tool_call>`, Gemma 4 `<|tool_call>call:…`, bare
JSON with a Meitapo tool's name) is made when it is the whole step, and cut from words
otherwise (keeping the text an answer or question carried). Rejected: choosing
`required` or `auto` per request by guessing its kind (another classifier to be wrong).

## 19. The interface: a strict, quiet look with one accent (2026-12-03)

The owner chose the look from mockups in `docs/design/`: `hybrid-mockup.html` (the
task board to come: the conversation on the left, columns for the pipeline stages,
details in a drawer) and `settings-mockup.html` (settings: search, sections, one line
on what each changes, "auto" shows the value chosen). Rejected on the way: a copy of an
existing agent board's look (too close to someone else's product) and a "metro line"
layout (looked machine-generated).

The rules, kept as tokens in `frontend/src/app.css`:
- near-black panels split by 1px hairlines; no rounded corners, shadows, gradients,
  glow, background patterns or emoji;
- one acid accent (`--acid`), only for what runs now or wants the user (the selected
  item, the action button, a pending approval, the streaming caret); amber warns, red
  fails;
- mono type for the interface, sans for prose (the model's and the user's words);
- a chamfered corner marks an action button; status is a small square;
- motion is short and plain (120–260 ms, one easing curve): new things rise a few
  pixels and fade in, a block caret blinks while the model writes, a running status
  square pulses, an indeterminate line sweeps. `prefers-reduced-motion` turns it off.
Light follows the system setting with the same rules (the accent darkens where it is
text). The first step restyles the screens that exist; the board, the drawer and the
settings screen come with tasks in the core.

## 20. An edit is made in the one file that has its text (2026-12-03)

`edit_file` with an `old_text` that is not in the named file, but is exactly once in one
other project file, edits that file and says so ("old_text is not in X; it is in Y, so
that file was changed"). Before, the tool only said where the text was; Qwen3 1.7B read
that, then sent the same wrong path again until the attempts ran out (py-average). The
text being in one file only is what the model meant; the user still approves the
change, and the card shows the real path. When the text is in several files, nothing is
changed and the model is told all of them. The rule that a failed check is never changed
to pass (agent-loop.md) applies to the moved edit too.

## 21. Words that ask are recognised by one short request (2026-12-03)

Since decision 18 a model may ask in words instead of calling `ask_user` (Gemma 4 did on
ask-vague). The task must still be known to wait for the user (the board shows it
waiting, the UI offers answers as buttons). Final words that contain a question mark
get one small structured request: does this wait for information or a choice only the
user can give, and what could the user answer? Rejected: a question mark alone (a
finished answer often ends with an offer, "want me to show an example?", and would wait
forever on the board); the app asking "what and where?" itself for any create request
without a folder ("write a function that counts words" wants the code in the reply). The
cost is one short request (a few hundred tokens of prompt), only for words with a
question mark; when it fails, the words are an answer, as before.

## 22. One task at a time, for every chat (2026-12-03)

Each request is a task (`app/tasks.py`) with a stage the board will show: queued,
running, checking, waiting for the user, done or stopped. Tasks run one at a time in the
order they were sent, across all chats. Before, each chat ran its own answer at once, so
two chats asked one model at the same time: each went at half speed, and each evicted
the other's prompt cache (minutes on a CPU). A request sent while another runs waits as
`queued` and joins its chat only when it starts, so the running task never sees it in
its history (the same chat may queue follow-ups; it no longer refuses them).
A task waiting for an approval holds the queue: running the next one meanwhile would
evict the waiting task's cache. Queued or running tasks of an app that closed load as
`interrupted`; since decision 50 they go on by themselves when the model is ready. Code review (`review/`) still
runs on its own; it joins the queue when reviews become tasks on the board.

## 23. One settings screen; appearance stays in the window (2026-12-03)

Settings were spread over the sidebar (trusted folders, search key), the composer
(reasoning) and nowhere at all (speed had no control). They now live on one screen,
opened by the gear in the sidebar, laid out as in `docs/design/settings-mockup.html`:
search, sections, one line on what each row changes, the default shown next to the
choice, a mark on rows that differ from it. Only settings that exist are shown; rows from
the mockup for features not built yet (supervisor, pipeline stages, GitHub) come with
those features. The reasoning toggle stays by the input too: it is changed per message.

Speed changes the plan (which model, how much context), so it applies on a model
restart. It is saved at once; the runtime reports which speed the running model was
planned for, and the screen shows a restart bar while the two differ. The restart is
refused while a task is queued or running: it would cut the answer off. Rejected:
restarting on every change (a misclick would cost a reload of the model, minutes on a
weak machine).

Appearance (theme, accent, density, size, language) is kept by the core in
`settings.json`, like everything else. It was first kept by the window in `localStorage`,
which broke every appearance setting in the real window: pywebview's private mode turns
web storage off, and the port is new on every launch, so the window can keep nothing of
its own (a browser tab hid this). The core serves the page with the saved appearance in
a `<meta>` tag, read before the first paint (an inline script would break the content
policy). The light theme now draws the accent in a deep shade of the chosen
colour (the bright acid was invisible on white), with white text on its fills. Size
scales the whole interface (`zoom`), text and room together, so nothing is cramped.

## 24. The board shows the pipeline as it is (2026-12-03)

The "Tasks" tab is a board with one column per stage of the pipeline: queue, execution,
check, review, done (`docs/design/hybrid-mockup.html`). A task waiting for the user
stays in the column of the stage it waits in (the core says which: `waiting_in`), marked
in the accent, so a waiting check does not look like a waiting edit. The review column
is on the board already, empty, with a line saying the stage is not connected yet:
hiding it would change the board when the supervisor arrives, and showing tasks there
would claim a check nobody made. Each card shows the tool call that runs now (a tool
and its subject, data the interface words itself) and four marks: done, running, failed,
or dashed for a stage the task did not need (a plain answer has no check).

A card opens a drawer with the task's part of its chat: the request and the messages
that followed it, drawn by the same components as the chat, so an approval can be given
from the board. The drawer loads the task's chat as the current one: one source of live
updates, no second copy of the chat in the interface. A task that ended with a question
wants the user until the user writes in that chat again; then it reads "asked a
question", not "waits for you". The current step is published, not saved on every call
(it is saved with the next stage change): it is only true while the task runs.


## 25. Structured requests make room for a model that reasons (2026-12-03)

The app asks the model short structured questions itself (a build plan, how to check a
project, a diagnosis, a review verdict) with a small `max_tokens`, sized for the answer.
gpt-oss reasons before every answer even when the template is asked not to, and the
reasoning counts against the same limit: in the owner's run a plan was cut at 700 tokens
and a check plan at 200, both inside the reasoning. The app then had no plan, and two
silent paths made it worse: a failed build ended with a note that said only "failed",
so the model described a build that never happened; a failed check plan returned
"nothing to check", so a broken project was never run and was reported as working.

All structured requests now go through `agent/structured.py`. A reply cut while the
model reasoned is asked again (the prompt is cached) with room for the reasoning it
showed, and the room is kept for that model server, capped at `MAX_ROOM`; a reply cut
without reasoning is an error, as before. The room is measured from the model, never a
constant tuned on one of them: a model that does not reason never gets it. The failures
now state facts: a failed build says why and which files were written, or that none
were; a project whose check cannot be planned is checked with what its files show (the
toolchain's setup, static check and start), and a program nobody could start is said to
be unstarted, so the model cannot claim it runs.

Rejected: a cloud model for the hard parts (Meitapo stays local: it is the point of it); raising
every budget to a large constant (a slow CPU would wait for answers it never needed).

## 26. Projects group the work; a feature is a chat (2026-12-03)

A project is a folder (often a git repository) the user works on; Meitapo keeps its
name, folder and features in `projects.json`. A feature is one piece of work in it and
owns exactly one chat: its requests, its tasks on the board and what the model did stay
together, and it maps one to one onto an issue when GitHub and Jira come. A project also
has chats about the project as a whole. Chats of a project are shown in it, not in the
list of chats, which is what made work hard to find among chats.

The model is told the project's folder and the feature (title and description) once,
in the system prompt: fixed for the chat, so the prompt cache holds. The app reads a
request in a project's chat that names no path as if it named the project's folder, so
the general path does the rest (open the folder first, check after a change, build a new
project into it); nothing per-project in the agent loop. The user's words are stored as
written. "Start" sends the feature's description as its first request; a feature is
"done" when the user says so (the app cannot know that a feature is complete).

A project may name a folder that does not exist yet (the first feature builds into it).
Its folder follows the model's access rules (never secrets or Meitapo's own data, never
the whole home folder or disk); being a project grants no access: writes and commands
are still approved. Removing a project forgets it, its features and its chats; the folder
is never touched.

Rejected: features as tasks (a feature takes several requests, each a task); a
per-project system of its own (permissions, models): one model and one queue serve all.

## 27. The window's folder dialog is opened by the core (2026-12-03)

"Choose…" (a project's folder, a folder to review, a trusted folder) never showed the
system's folder dialog: it fell back to a bare text prompt. pywebview's JavaScript bridge
(`window.pywebview.api`) builds its functions with `new Function`, and the page's content
policy (`script-src 'self'`, no `unsafe-eval`) forbids that, so the bridge never appeared.
Loosening the policy for one dialog would weaken the boundary that guards an app that
edits files. The interface asks the core instead (`POST /api/pick-folder`, with the
session token like every request); the core opens the window's own dialog
(`desktop.FolderPicker`; pywebview runs it on the window's thread and waits). It opens in
the folder already typed, or the nearest one that exists. Without a window (`meitapo app
--no-window`, a browser tab) there is no dialog: the button is not shown and the path is
typed. No JavaScript bridge is used anywhere.

## 28. The user's and a project's instructions (2026-12-03)

A model knows nothing of a project's conventions: how it is built and tested, its style,
what must not be touched. The user writes their own instructions in the settings (every
chat), and a project keeps its own in its folder: `AGENTS.md`, the file several coding
agents read, or `CLAUDE.md` when there is no `AGENTS.md` (`agent/instructions.py`). Both
go at the end of the system prompt, after the app's defaults, so they win (a project may
want answers in English); the guided build's plan and files are told them too.

They are read when a task starts and kept for the task: a model that edits `AGENTS.md`
mid-task would otherwise change the prompt's prefix, and the server would read the whole
chat again (minutes on a CPU). Their share is at most 1/8 of the running model's context,
never a fixed length; a longer file is cut at a line and the model is told which lines
are left, to read them with `read_file`.

The project file is read only from the project's folder, through the same path checks as
the model's tools: a cloned repository's `AGENTS.md` may be a link to `~/.ssh/id_rsa`, and
whatever is read is shown to the model. Instructions grant nothing: writes and commands
are still approved.

Rejected: reading the file at every step (breaks the cache mid-task); a fixed length
(tuned on one context size); instructions in a user message (compacted away with the
task).

## 29. A task goes on while it makes progress (2026-12-03)

A whole project spec ("write it all yourself") ended after 16 steps and waited for
"continue"; the owner compared it with Claude Code, which works until the request is
done. Claude Code, Codex (and Delegatus, which runs them) have no step count: no
progress ends the work. So does Meitapo now: a repeated step or failures in a row end a
task; `MAX_STEPS` (200) only stops a loop nobody noticed.

A long task outgrows the context. When a step's context passes 70% of the model's, a
checkpoint goes into the task and the steps before it are sent one line each (the
request whole, every step and file written, the model's latest words); the latest two
messages stay whole. The prompt cache is rebuilt once there, not at every step.

Rejected: a bigger count (any count cuts a big request in the middle); a summary written
by the model (a small model drops what it did; the app knows it exactly).

## 30. What a written file shows is wrong is said at once (2026-12-03)

Gemma 4 12B wrote DeskFlow's routers with a syntax error, imports of twenty modules it
never wrote and functions whose body was `pass`, and each write said only "Created".
Delegatus's builders and Claude Code's hooks check after an edit; Meitapo now reads every
written Python file (`agent/codecheck.py`, `ast`, nothing run) and the write's result
names the problems: syntax, a project module or name that does not exist, a stub body.
Packages from outside the project are never judged. The model fixes them while the file
is in front of it, and writes the modules it imported.

Words that announce more work ("Continuing.") are read before the project is checked:
the check runs when the work ends, not at every stop. In a project's chat the project's
folder is checked even without a manifest.

Next, from Delegatus's pipeline: a reviewer with a fresh context and findings, a fix
round, and a verifier of the model's claims (the supervisor stage).

## 31. The supervisor is a fresh-context review that can send work back (2026-12-04)

The model that wrote the code judges it poorly: Gemma 4 12B called DeskFlow's stub
`get_stats` (fixed numbers) "implemented". Delegatus gets its quality from a reviewer
that sees only the request and the change, a fix stage, a new reviewer after it (three
rounds), and a verifier that labels the builder's claims. Meitapo does the same with the
one local model, as a separate request after the work and its check
(`agent/supervisor.py`): no chat, no reasoning of the work, only the requests, the
project's instructions, the changed files and the last words.

The reviewer fills a form (requirements, claims, findings P0-P3); the verdict is the
app's, from the form, so a model that writes "looks good" after listing a missing
requirement does not pass it. Blocking items go back to the model as one note; a review
that cannot be read is shown as "not reviewed". A task that ends with the supervisor
still blocking has its own outcome (`rejected`), so the board marks the supervisor's
stage, not the check, as the one that failed.

The same model reviews: a second model in memory does not fit a weak laptop. The review
reads its own prompt (up to 60% of the context: minutes on a weak CPU); the server's RAM
prompt cache (`--cache-ram`) keeps the task's prefix, so the task does not read it again
after the review.
Rejected: a self-review in the same chat (the model defends its own words); a pass/fail
answer (a small model says "pass"); reviewing every answer (plain answers have their own
checks and would pay for a review they do not need).

## 32. The whole chat is shortened, and only what the model did is sent back (2026-12-04)

In DeskFlow (Gemma 4 12B, 16K context) the model answered with "(Writing
app/core/config.py)" and called nothing. Its history taught it to: a finished task was
sent back with all the words between its steps, joined into one turn with no calls, and
tasks that ended in words alone ("I am going on with the services") looked like work
done. Those earlier tasks also took 10K of the 16K context and were never shortened, so
the task's own steps were shortened at every step (the prompt read again each time), a
big write ran out of room, and the server refused the next prompt as too long, which
ended the task.

Now a finished task is its request, its steps (all files written named) and its last
words; a task that called nothing says so in a chat that works on files. A checkpoint
covers the whole chat: earlier tasks behind it are clipped, except the chat's first
request (the spec). A new checkpoint waits until a fifth of the context was added since
the last. A prompt refused as too long is shortened and sent again.

Rejected: a summary written by the model (decision 29); dropping earlier tasks entirely
(the spec and the design are in them); a larger context alone (it delays the problem,
and the history would still teach the model to narrate).

The next DeskFlow run showed two more holes. The "fifth of the context" was measured from
an earlier task's checkpoint, so the new task was shortened only after its context was
full; now only this task's checkpoints count, and past 85% it is shortened regardless.
And a write cut at the end of the context ran as "unterminated string" and was sent back
with broken arguments, which llama-server refuses with HTTP 500: now a cut call is not
run, its result says why, the chat is shortened, and history never sends arguments that
are not JSON. Last words judged to announce work (`goes_on`) are sent back as that fact.

## 33. Agent work gets a 32K context when it costs little speed (2026-12-04)

At 16K a whole-project spec (DeskFlow, Gemma 4 12B on an 8 GB laptop GPU) left about 5K
for the work: the chat had to be shortened every few steps, and a file written whole ran
out of room. The 16K was a constant preference, never weighed against what a longer one
costs. Gemma 4 keeps a full cache on 8 of 48 layers with one KV head, so 32K costs one
layer moved to the CPU: ~7-10% generation speed (estimated).

The plan now grows the main context to `agent_context` (32K) when that costs at most 15%
of generation speed (`AGENT_CONTEXT_COST`), within the memory already set aside for
models. Decision 11 stands: leftover RAM never pays for more; past 32K (up to 64K, the
new maximum) only spare GPU memory grows it, at 95% of the speed or better. Strong
machines keep the strongest model they ran before at its context; CPU-only laptops whose
share of RAM has no room for 32K stay at 16K.

Rejected: raising the preferred context in the score (a gentle factor let a 32K option
win even at half the speed); a setting first (the plan should get it right; a setting can
come when someone needs another trade).

## 34. Read before overwrite; a project's task starts from its map (2026-12-04)

DeskFlow went in circles: over five "continue"s Gemma 4 12B wrote files 53 times and read
one. Each rewrite of rules.py, repository.py or a service invented new names
(validate_slot, then is_within_opening_hours, then validate_granularity), so the files
that imported the old ones broke and were rewritten in turn. It never saw what it had
written: each task started from the folder's top level (`app/`, `templates/`), and the
history holds a line per earlier write, not the content.

As Claude Code does, a write_file over a file that exists is refused unless the file was
read in this task (or written by it) and has not changed since; the refusal names its
lines and definitions and says to read it, then change what is needed. A task in a
project's chat starts from the project's map (facts.outline: every code file and what it
defines) instead of a bare folder listing.

Rejected: refusing edit_file too (its old text must match, so it already needs the
content); a summary of the design written by the model (it drifts the same way); a plan
tool first (it does not stop a blind rewrite; it comes with the harness's task plan).

## 35. A task plan the app keeps, read from the chat (2026-12-04)

DeskFlow, a spec with nine deliverables, went in circles: at each "continue" the model
decided the work again from a shortened history, redid parts that were done and left
others. What was missing was state that outlives the context: Claude Code keeps a todo
list (TodoWrite), Codex an `update_plan`; the model writes the whole list with a status
per step, and the harness shows it back.

Meitapo offers `update_plan` (agent/plan.py). The plan is the last update that went
through, read from the chat's own tool calls: no store of its own, the same chat always
gives the same prompt (the cache holds). It is said whole where the history is shortened
and carried into the next request while steps are open. Ending with open steps is pushed
back (bounded, re-armed only by work); re-planning three times in a row is refused. The
board shows progress (`plan_done`/`plan_total`), the chat shows the list, and the
supervisor checks each step marked done as a claim.

Rejected: a plan the app writes (it cannot know the parts of a request better than the
model; the orchestrator that splits big specs is a later stage); marking steps done by
the app (only the model knows a step's meaning; the supervisor checks it); refusing to
end with open steps (a step may truly be impossible: the model says so in words); a
plan required before any work (one more forced step for plain questions and small fixes).
One more tool costs small models some accuracy: to be measured on the smallest model.

## 36. A change names the files that import what it removed (2026-12-04)

The other half of DeskFlow's circles: renaming validate_slot in rules.py broke booking.py,
which the model found only later, by a failure, and fixed by rewriting booking.py with
new names. The write-time check (decision 34's neighbour, `agent/codecheck.py`) now
compares the names a Python file defined before and after a change; when names other
files of the project import are gone, the result names those files and lines at once.

Only `from X import name` is followed (the common case; `import X` then `X.name` would
need usage analysis). The project's files are searched only in a project: the chat's
project folder, or a folder with a .git or a manifest, never the home folder.

Rejected: refusing such a change (a rename across files is legitimate: the next edits
fix the importers); renaming in the importers by the app (it would edit files the user
did not approve as one change).

## 37. What the app read outweighs what a reviewer says (2026-12-04)

The first real run of the supervisor (Gemma 4 12B on py-multi-part) passed, but its
reviewer reported a P0 "syntax error" in a file that parsed, in two rounds; the model
edited the line back and forth until the same step was refused. A local reviewer is the
same small model: its findings are claims, as the executor's words are. Where the app has
the fact, the fact wins: the reviewer is told which files parse, and a finding of kind
`syntax` (a new field of the form) in such a file is dismissed, kept in the form for the
interface, never sent to the model.

The same run showed the model marking its plan done in words ("[x] Create report.py")
after the push, which changes nothing; the push now says that only update_plan does.

Rejected: a second reviewer to check the first (twice the time on a weak machine for one
class the app can settle exactly); dismissing findings by matching words in them (the
reviewer writes in the user's language).

## 38. The past is sent as facts, not as the model's turns (2026-12-04)

After all the fixes above DeskFlow still stopped at "продовжи": Gemma 4 12B wrote
"*(Виконую запис app/templates/availability.html)* Продовжую виконання." and no call,
was pushed, and wrote the same again. The history it was sent held twelve turns of its
own, one with a call and eleven of words, among them "*(Виконую запис …)*" three times
(last words from before decision 32's flag). It saw itself as a narrator and went on in
that way; after the push, its own narration was the last turn it saw.

In a chat that works on files, a finished task's last words now go into its facts as a
quote ("The reply that ended it, quoted (only the steps above were done)"), as Claude
Code's compaction sends the past as a summary, not as the model's turns; in the current
task, words that announced work and did none are left out. A plain chat (no tools) keeps
its answers as the model's turns: there they are the conversation. A project's chat
works on files from the start. A plain chat turns to the facts form once, after its first
task that called a tool, and its earlier tasks are sent that way from then on: one prompt
the cache misses, per chat. Deciding per task would keep that prompt cached but leave
earlier narration ("(Writing app.py)" with no call) as the model's own turns for good.

Measured on Gemma 4 12B with the real DeskFlow history, four samples each: at the start
of "продовжи там де зупинився" the old history gave a tool call in 1 of 4 replies, the
new one in 4 of 4; after the push, 1 of 4 against 3 of 4.

Rejected: past steps as real tool calls with their arguments cut (the model would copy
calls with no content); dropping the last words (a question about an earlier answer
would lose it); matching narration phrases (they change with the language and the model).


## 39. A refusal names a code; the interface says it (2026-12-04)

The review found the core's refusals ("the model is not ready yet", "there is a
project for … already") shown to the user in English, though CLAUDE.md says the core
sends data, not English sentences, for anything the interface shows. Each was a
`str(exc)` passed through the server to a toast.

An error the user can see is a `Refusal` (`meitapo/errors.py`): a stable `code`, the
values its text needs (`params`), and the English message as `str(exc)` for the log, the
command line and the fallback. ChatError, ProjectError, SourceError, ChangeError and
RuntimeBusy are refusals. The server's error handler adds `code` and `params` to the
answer when a refusal is the cause (walking the chain, so a ChatError raised from a
ChangeError keeps the change's code); `notify` in the interface says `refusal.<code>`
in the user's language, or the English text for a code it has no words for. A test reads
every code the core raises and checks both languages have words for it. Stored failures
the interface shows later (a review's or a file's `error`) keep the English detail and
add an `error_code` beside it; the interface says the code and shows the detail on hover.

Rejected: translating the English messages in the interface (they change with the
wording and carry values); a code on every HTTPException call site (thirty places to
keep in step, where the error itself already knows what it is).

## 40. Values are frozen; the state the app works on is not (2026-12-04)

CLAUDE.md asks for pydantic models with `frozen=True, extra="forbid"`. That holds for
values: hardware profiles, plans, catalog entries, notes; they are built once and never
changed. Settings are replaced whole (`update_settings`, a copy per change) and read with
`extra="ignore"`, as stored state is (below). The state the app changes as
work goes on (Chat, Message, ToolCall, Task, Review, Change, Project) is mutable on
purpose: a step updates the message it streams into and the task it belongs to many
times a second, and a copy per change would cost time and break the identity the loop
relies on (the answer it appends to is the one in the chat). Stored state also keeps the
default `extra="ignore"`, so a file written by a newer or older Meitapo still loads.

## 41. A web connection goes only to an address that was checked (2026-12-05)

check_url resolves a page's name and refuses local addresses, but the connection
resolved the name again: a name answering a public address to the check and 127.0.0.1
to the connection (DNS rebinding) reached a local service. A first fix checked the
address after connecting; a review showed the request (a GET with its side effects) had
already been sent by then, and that behind a system proxy every page was refused.

The web client (`web.client()`) connects through a network backend that resolves the
name, refuses it unless every address is public, and connects to a checked address
(TLS still names the host). Nothing reaches a local address, not even a TCP connection.
Proxies are read as httpx reads them (environment and system settings, NO_PROXY
included) and mounted on the client, since httpx drops them when a transport is given:
the proxy resolves the name, and check_url's check still applies.

The interface's Referrer-Policy is "same-origin", not "no-referrer": under no-referrer
the Fetch standard makes a same-origin POST send `Origin: null`, which the API's Origin
check refuses (WebKitGTK sends the origin either way; Chromium's WebView2 follows the
standard). Nothing is sent to other sites either way.

## 42. Line breaks written as `\n` are read as line breaks (2026-12-05)

Qwen3 1.7B failed py-multi-part: its edit_file new_text arrived with a backslash and an
`n` where it meant line breaks, all on one line. The file got
`def load_items(path):\n    with open(...)` as one line, a syntax error; the repair it
sent had the same escaping in old_text and new_text, was refused as "the same as
old_text", and the task ended stuck. Its write_file of the same code had real breaks: the
model mixes the two up, and a note does not cure it.

A text with no real line break and a `\n` outside every string literal is read as
having line breaks there (`agent/escapes.py`); a `\n` in quotes, a character literal or
a regular expression is the language's own and stays, and a text escaped twice whole is
decoded once more. Where the file's language can be checked (Python now), the reading is
used only if the file it gives parses and the text as written would not. The result says
what the app did ("taken as line breaks"), as a fact, so the model sees its mistake. The
same applies to write_file's content and to old_text (when only the read text matches).

A tool result's `note` now reaches the model however the change ends: applied at once,
approved by the user, or rejected; before, "old_text is not in X; it is in Y" was lost
when the change waited for approval.

A syntax error in a write's result now shows the numbered lines around it, the line
itself marked: told only "line 18: '[' was never closed", Qwen sent the same edit three
times; the lines show the missing bracket and the copy of the code its edit left.

Rejected: a sentence in the tool description (the model already writes breaks right in
write_file); decoding every `\n` (it breaks `print("a\nb")`); per-language parsers for
strings (quotes are the same in the languages the models write).

## 43. A loop is caught by its characters, not only its sentences (2026-12-05)

Qwen3 1.7B, at the first step of py-multi-part, wrote "то якщо він існує, то якщо він не
існує, …" with no full stop: 59,000 characters, 20 minutes, until the context ended. The
loop check (`_looping`) compares finished sentences and never ran; a step with tools has
no token limit (a whole file may be written in one call), so nothing stopped it.

Every growing text of a reply (its words, its reasoning, each call's arguments) is also
checked as it grows past each 256 characters: when its last 240 characters are in it
three times, it is going round, and it is cut after their first appearance (`_repeating`).
Measured on real text: code, an HTML table of 300 rows and a long prose answer do not
trip it. Words that went round in a step are not an answer: the model is pushed back
once (`looped`). A call whose arguments went round is not run, and its result says why
(LOOP_CALL), as a call cut at the end of the context is.

Rejected: a token limit on steps (a long file in one write is legitimate, and the limit
that fits a 1.7B model on a laptop cuts a 30B model's work); more sentence-end marks
(commas end clauses in working text too).

## 44. Command rules: the user's approval given in advance (2026-12-05)

Every command waited for the user, so a task that runs its tests twenty times asked twenty
times. As Claude Code's `permissions.allow` / `deny`, the user can now keep rules
(`agent/permissions.py`, in the settings): `pytest *` runs without asking, `git push *`
is never run and the model is told which rule refused it, as a fact (the same command will
be refused again, so nothing says "try again").

- **A pattern is words, not text.** The command is read as the shell reads its quoting;
  a last word `*` is any further words. `pytest *` never matches `pytestx` or
  `pytest; rm -rf ~`.
- **A line runs without asking only when the app reads all of it** and every simple command
  in it is allowed (`cd` needs no rule, when it surely runs before the next part: joined by
  `&&`, `;` or a line break; `cd x & y` runs cd in the background, `cd x | y` in a subshell). Variables, `$(...)`, backquotes, subshells, file
  redirections (`>`, `<`; `2>&1` and `>/dev/null` are fine) and an assignment before the
  command (`LD_PRELOAD=...`) are always shown to the user: their words are not known, or
  they write files outside the diffs.
- **A rule never opens a secret.** A word that names a secret or Meitapo's data, as written,
  as its pattern expands (`~/.ss*`) or after `=` and `:` where bash expands `~` too
  (`dd if=~/.ssh/id`), or a folder that holds one (`grep -r key ~`, `ls ..` from a project,
  a command run in the home folder), sends the command to the user, who still decides. `>&2file` writes
  a file and is asked; only `>&N` alone is a stream.
- **A deny rule is wider than an allow rule, on purpose**: it refuses any part, matches
  the program however it is named (`/bin/rm`, `RM.EXE`, `npm.cmd`, `r[m]`), looks past
  wrappers and shell keywords (`time rm`, `sudo -u x rm`, `xargs rm`, `if …; then rm`,
  `{ rm x; }`), into the code a shell is given (`bash -lc '…'`, `cmd /c`, `pwsh -c`),
  and its words may have options between them (`git -C . push` is `git push *`). A line
  the app cannot read is still refused by its plain words. It wins over an allow rule.
  Refusing what it meant to allow costs a step; running what it meant to refuse costs more.
- **"Always allow" on a command card** keeps the rules the card shows, one per part, each
  for the folder its part ran in (after any `cd`; in or out of the home folder), or the
  chat's project when it ran in it; everywhere only for the home folder or the disk's root.
  Never wider than the command's own code: `prog *` only for programs whose words choose
  what they look at or test (`pytest *`, `ls *`, `grep *`), `tool sub *` for tools with
  subcommands (`git status *`, `npm run build *`), the script for a runner (`python3
  report.py *`, `python3 -m pytest *`, `go run main.go *`, `uv run python x.py *`, judged
  again for what a runner runs), else the exact command (`rm build`, never `rm build *`;
  `git -C x status`, never `git *`; `find`, `awk`, `sed` whose words hold code). Nothing
  for a program that runs what it is given (`bash -c`, `node -e`, `cmd /c`, `sudo`,
  `time`), a program named by a pattern (`r[m]`), or a rule a deny rule covers. A `cd` to a
  folder that is not there is asked: the next command would run where it was.
- **Only the user makes rules**: they live in the settings, which the model can never
  reach. The API changes one rule at a time on the rules as saved (a rule kept from a
  card meanwhile is never lost to an older list), takes it strictly and checks its pattern
  (`rule.bad_pattern`). Settings read rules one by one: a rule this version cannot read
  never resets the others, and one whose effect it does not know is kept as a deny rule.

Rejected: rules in the project's own files (as `.claude/settings.json`): the model writes
those files, so a project could allow itself anything. Matching the command as text
(`startswith`): `pytest; rm -rf ~` starts with `pytest`.

Not solved by rules: an allowed program runs with the user's rights, so `pytest *` runs
whatever the tests do, and in a folder trusted "auto" the model writes the tests without
asking. A rule decides whether to ask, not what the code may touch; that needs a sandboxed
shell (README roadmap, point 7). Trial runs keep their own card and always ask.

## 45. MCP: servers the user adds, over stdio, every call approved (2026-12-05)

The owner asked for the harness Claude Code has, MCP among it: programs that give the
model tools (a database, an issue tracker, a browser) without Meitapo writing each one.
Meitapo is now an MCP client (`agent/mcp.py`).

- **Only the user adds servers**, in the settings (the model can never reach them), as a
  command and environment lines. A server is a program that runs with the user's rights;
  the settings say so. Its environment (tokens) is kept by the core and never sent to the
  window: the window sees the names only.
- **stdio only**, the transport every local server speaks; our own small JSON-RPC client
  (initialize, tools/list with pages, tools/call, cancel, ping), not the SDK: one more
  dependency for ~300 lines we test against a real server process
  (`tests/fake_mcp_server.py`). Servers start through the engine's spawner thread (a child
  of a worker thread that ends is killed with it) and in the background, so a task does
  not wait for `npx` to download one; a task waits `TASK_WAIT` for those still starting.
- **Tools are named `mcp__SERVER__TOOL`**, as Claude Code names them, and offered with
  their input schema cut to types, properties, required, items, enums and descriptions:
  llama-server refuses a whole request whose tool schema it cannot turn into a grammar,
  so one server's `$ref` would have failed every step. At most `MAX_TOOLS` (40) in all,
  descriptions cut: each tool costs prompt on every step, and many make small models pick
  worse. The set a task starts with stays until it ends (the prompt cache keys on it).
- **Every call is approved** like a command: reject, allow everything in this task, allow
  this tool "always" (kept in the server's settings, undone there), or run. A result is
  marked as information from a program, not instructions, as page text is; images are
  named, not shown; a result is cut at `RESULT_CHARS`.
- **A failure is said**: a server that does not start shows its error and its own words
  (stderr) in the settings, with a restart; a server that died mid-task is said to have,
  with its exit code; a tool the task does not have is answered with the ones it has.
  The window gets a code (`mcp.error.*`, translated) and the server's words, not English.
- **A tool acts outside the files**: an MCP call that succeeded counts as work (no "not
  done" push after a fix made through one), and after it the same call is not a repeat
  (a page looked at again after a click is a new page); right after itself it still is.
- **A server ends with what it started**: it runs in a process group of its own, and
  closing it signals the group (`npx`, `uvx` and shells start the real server as a child).
  A name cut to 64 characters ends in a short hash, so two long names stay two.
- **Measured** on Qwen3 1.7B and Gemma 4 12B through a real llama-server: both called the
  tool with the right arguments; Gemma answered from the result in one step.

Rejected: HTTP transports for now (remote servers bring OAuth and a network boundary of
their own; local stdio servers are what the owner's plan needs first); offering client
features (sampling would let a server use the user's model, roots and elicitation need
UI); a per-tool choice in the settings (the cap and the per-server switch first; measure
before adding).

## 46. One workspace, a calm look, and every action shown (2026-12-06)

Using the app, the owner found it hard to work in: four separate modes, a mostly empty
board, raw task titles, nowhere that said what waits for them. They asked for the
organisation Delegatus has (not its look) and for a calmer, Apple-like design with smooth
animations, and chose `docs/design/apple-mockup.html` as the target. It replaces the
hybrid and settings mockups.

- **One window, three columns**: the sidebar (search, "Нова задача", "Чекають на вас"
  with a count, "Працює зараз", projects, the model), the list of the chosen place, the
  open task. A task row is one line plus why it is where it is; finished tasks fold and
  group by day; the board is a second view of the same list, not a mode.
- **Every action is shown as it happens, in detail** (the owner: "якщо наша модель робить
  якусь дію, неважливо яку, користувач повинен бачити це"). Each tool call and each thing
  Meitapo does on its own (a push, a trial run, the supervisor, compaction, diagnosis) is
  a row in a timeline: verb, target, result, then the output, file text or diff, cut to six
  lines with "show all". A running action streams its output. A request for approval is
  the same row, and it becomes the record of what was done. A setting shows rows only; the
  details are shown by default.
- **The look**: system-like colours in light and dark, one accent (blue by default, five
  to choose from), soft shadows, motion on transform and opacity with one easing curve,
  none with reduced motion. Animated layers are removed when they end (WebKitGTK keeps
  stale ones).
- **Built in stages**, each its own commit: tokens and shared components; the window
  shell; the conversation and its action timeline; settings, first run and review; task
  titles. Until a screen is redrawn, the names of the first look (`--acid`, `--rule`, ...)
  point at the new tokens, so every screen keeps working.
- **Appearance settings**: the accents are now blue (the default), teal, purple, pink and
  graphite; each reads as text on the window, and in dark the light ones carry dark text
  on their fills. A saved accent of the first look becomes the nearest new one (cyan →
  teal, magenta → pink, white → graphite, acid and amber → blue). Text size goes up to
  16 px, and "reduce motion" turns animations off as the system setting does. A part of
  the look a version cannot read falls back to its default alone: before, it reset every
  setting, folders and rules included.
- **The shell on the core's data** (`frontend/src/lib/nav.svelte.ts`): a task in the list
  is a chat, placed by its latest request (waiting for the user, running, queued, done)
  with one line on why; a review is a task of the project whose folder it reviewed. A
  chat nothing was written in is not listed. Features of the first project view stay: one
  not started is "not started", and the task menu marks it done. A new task is a new
  chat with the request sent, in the chosen project or none. Rows are one keyed list, so
  a task that changes group slides to its new place and the highlight follows it.
  Not yet: "next in the queue" (the
  core's queue has no order to change), and showing a folder or AGENTS.md in the system.
- **The conversation as a timeline** (`frontend/src/lib/feed.ts`, `components/talk/`): the
  chat's messages become blocks in the order things happened. Each tool call, each step
  of reasoning and each note of Meitapo (a push, a diagnosis, compaction, stopping the
  attempts, a cut or stopped step) is a row; rows that follow each other are one timeline.
  A row says what was done in the model's tense (asks, runs, done, refused), to what, how
  it ended ("240 рядків", "код 0 · 1,2 с", "+12 −3") and who allowed it. Output, file text
  and diffs fold to six lines (a command shows its end, where errors are). After a request:
  the files it changed (with undo), the pages it read, speed and tokens.
  For this the core now keeps, per call, who allowed it (`ToolCall.approved`: once, the
  whole task, always, a folder trusted with changes), what a read or search found as numbers
  (`ToolCall.counts`: the window never parses the English the model reads), how long a
  command ran, and sends a running command's output as it comes (every 0.25 s; not saved
  until it ends). `run_command` still ends when the output closes, as `communicate` did,
  so a server a command leaves running with the output open is stopped at the timeout.
- **Settings, first run and review in the same look** (`Settings.svelte`, `SetupScreen.svelte`,
  `ReviewView.svelte`): the settings are a sidebar of sections (each with its coloured icon
  and a highlight that slides to it) and the open section as rounded groups of rows; the
  search looks through every section at once and shows what matches under each section's
  name. A setting that differs from its default says "changed", and a click on it returns
  the default. Instructions are a section of their own; System shows the hardware and the
  engine (where the model runs, its context, its speed marked as measured or estimated).
  The brief view is a setting of the look (`Appearance.detail`, "full" by default, kept by
  the core like the rest): a row of the timeline is one line, a click opens its details,
  and a request for approval always shows everything. First run takes the whole window
  (the icon, a welcome, the hardware, the models that fit, a progress bar); changing the
  model later is the same choice as a dialog. The review keeps its layout (decision 49) on
  rounded cards, with soft severity tags and green/red diffs.
- **Task titles** (`chat.title_of`, `ChatService.rename`, `PATCH /api/chats/{id}`): a task is
  named after the first line of its request that says something, without the marks of a
  heading or a list, cut where a word ends (it was cut at 48 characters in mid-word). The
  user renames it from the task's menu or by a double click on its title: Enter or leaving
  the field keeps the name, Escape does not, and an empty name is refused. The task of a
  feature is the feature, so renaming one renames the other. Once the chat's first request
  is done, the model names it (the owner's decision, 2026-12-07; `ChatService._name`):
  one short request with the last step's history and tools and a note after it, so the
  prompt cache holds and only the note and the name are new tokens. Thinking is off for
  it: with the common templates (Qwen3, Gemma, gpt-oss) the flag only changes the
  generation prompt, while reasoning would cost hundreds of tokens per name; a template
  that puts the flag in the system prompt misses the cache once per chat. A reply that
  is not a name keeps the request's line (`titles.named`): a sentence, markup, a
  question, the start of its own answer said again, a name in another writing system
  than the request, reasoning, or a reply cut at the limit (room for a title's length
  at a token per character); a one-word label ("Відповідь: …") is taken off. The note
  quotes the request (300 characters): asked to name "this conversation", Qwen3 1.7B
  named its own answer ("Підпис програми"). Measured: Gemma 4 12B gives good names
  ("Різниця між списками та кортежами", "Казка про аксолотля"); Qwen3 1.7B often gives
  none that passes, and the request's line stays. The note costs only its own tokens
  (220-400 new prompt tokens on a warm cache, 1711 on a cold one). `Chat.named` says who
  named it (a chat saved before has it worked out: a title that is not its request's
  line is the user's); the user's name is never replaced,
  and a feature's chat keeps the feature's title. Only the app does it (`name_chats`),
  not eval runs or the tests that do not ask for it.

Rejected: keeping separate screens for chat, tasks, board and review (the owner's main
complaint); hiding steps behind a "Steps · N" summary (the owner wants to see everything).

## 47. A trial never runs against the original project as a fallback (2026-12-06)

`agent/trial.py` normally copies a project before starting it. If that copy exceeded
200 MiB, it used to start the program in the original folder, where generated code could
write into the user's project or other absolute paths. Now a project that cannot be
copied is reported as an unverified, skipped trial; the app never silently changes the
execution target. A full OS sandbox remains separate work (README roadmap, point 7).

WebSocket events carry a sequence number. If the bounded queue drops an event, the window
detects the gap and reloads the current state instead of applying an incomplete stream.
The task board marks a review complete only after it receives a usable reviewer result.

## 48. Task-specific guidance stays short and outside the system prompt (2026-12-06)

The system prompt already carries the general rules and is part of every cached request.
Loading a large skill collection would spend prompt tokens on guidance irrelevant to the
current task and make the cache harder to reuse. `agent/workflows.py` derives one concise
note from each user request (answer, analysis, change, debug or review) and adds it to the
same user entry every time. This keeps history deterministic and the system/tool prefix
stable. The routing is heuristic; evals across model sizes must show its effect before
the habit is considered measured.

## 49. Code review starts with findings and keeps fixes under user control (2026-12-06)

The review backend already checks changed code and keeps suggested edits as proposed
changes. The review screen now makes those results easier to scan: a summary separates
bugs/security findings from all findings, category filters narrow the list, a file index
jumps through the review, and selecting a finding's line opens and highlights that line
in the diff. Suggested changes still require explicit approval and can be undone. This
keeps triage quick while the user remains in control of edits.

## 50. A stopped task goes on where it stopped; Stop leaves the queue alone (2026-12-07)

Stop used to end the running task and drop the requests the chat had waiting after it;
an interrupted task could only be followed by a new request ("ask to continue"), which
made it a finished task in the history (compacted to a few lines: the model lost the
steps it had made). The owner decided otherwise:

- **Stop stops one task.** Requests that wait their turn keep it; each still has its own
  "remove from the queue".
- **Resume in place** (`ChatService.resume`, `POST /api/tasks/{id}/resume`): the task is
  queued again with the same request message; when it starts, a `resumed` note (what
  stopped it, facts only) and a new answer join the chat, and the turn goes straight to
  the model's steps. The history keeps its prefix, so the prompt cache still holds. The
  files the task changed before the stop are collected again (`_earlier_work`), so they
  are checked and reviewed at the end as if this run had changed them; a repair's
  context (its command and the check lines it must not change) comes back from its
  handoff note, and the files read in this session stay read (`_seen`, checked against
  the file as it is now). Only the chat's last request can go on: after a later one, the
  model would answer two things at once.
- **Closing Meitapo interrupts, it does not cancel.** Tasks that waited or ran when it
  closed are queued again on the next start and begin when the model is ready (the queue
  now waits for a ready model; the runtime's `ready` event starts it, via
  `EventBus.listen`). At most `AUTO_RESUMES` (2) times per task (`Task.auto_resumes`;
  the user's own resumes do not count): a task that makes the app close must not start
  forever. After that it waits for the user's "continue", and so do the chat's requests
  after it. Only the app does this (`resume_interrupted`): an eval sitting shares its
  round's tasks.json and must not run a scenario an earlier sitting left.
- Rejected: resuming a user-stopped task by itself on the next start (the user stopped
  it on purpose); keeping "ask to continue" as a new request (it loses the steps).

## 51. The user chooses the part of the machine models may use (2026-12-07)

On a laptop with 16 GB of RAM and 8 GB of GPU memory the plan took nearly all of both (a
30B MoE: 7.2 GB on the GPU, 9.1 GB in RAM) and every core, and anything else the owner
opened made the computer stall. The reserve for other programs (decision on
`ram_reserve`: a quarter of RAM, 512 MiB per GPU) is right for a machine that only runs
Meitapo, not for one in daily use, and only the user knows which it is.

- **Settings → Models → "Part of the computer for the model"**: all, 75%, half or a
  quarter (`Settings.share`, `planner.SHARES`). It caps the plan's budgets (`_budget`):
  RAM at that part of the total, each GPU's memory at that part of its size, on top of
  the usual reserves, so a smaller part picks a smaller model or puts less on the GPU
  (on the laptop above: half gives Qwen3 8B, 3.9 GB GPU + 2.2 GB RAM).
- The model server gets that part of the cores (`threads_for`, also for prompts) and,
  below all of it, a lower priority (`nice 10`, Windows' below-normal class): the
  user's programs get the CPU first, an idle machine still runs the model at its speed.
- It applies when the model restarts, as the speed preference does (the same bar).
  A speed measured with the whole machine is shown as an estimate under a smaller part,
  and nothing is measured then (a measurement with fewer cores would calibrate the
  machine as slower than it is); a build trial (CUDA) measures with the whole machine.
  The CPU's estimated prompt speed falls with its cores (compute); its writing speed
  does not (memory reads): measured on the owner's i5-12450H + RTX 4060, Gemma 4 12B
  wrote 21.9 tok/s with all of the machine, 7.9 with half (22 of 48 layers left on the
  GPU, 4 of 8 threads; scaling the cores linearly had estimated 2.5), and a quarter ran
  Qwen3 1.7B whole on the GPU at 120 tok/s with 2 threads. A smaller part costs speed
  mostly through the layers that leave the GPU. The priority is set from Meitapo right after the start
  (`lower_priority`), not in the child before exec.
- Rejected: a free percentage (four steps say the same and stay readable); lowering the
  priority for everyone (not asked for; costs some speed under load).


## 52. A tag named after a tool is a call; a refusal says what to do next (2026-12-07)
- Qwen3 1.7B answered a plain question with `<List_dir>` and nothing else; the app
  showed the tag as the answer. An HTML-like tag whose name is a Meitapo tool (case and
  `-`/`_` ignored; never `answer`), outside code (fences, inline, indented), now counts
  as a written call (`_tag_calls`); shown as code it is a call only as the whole step.
  Its arguments come from attributes, then a JSON body or the first required argument
  still missing (a body that fits none, as text for an array, leaves the tag as text, so
  nothing it says is lost). An unclosed tag counts only alone on its line or as the
  step's only line (cut before its closing tag); in prose ("I can use <read_file>") it
  names a tool. It is made when it is the whole step, and cut from words like any other
  written call.
- A call the user did not allow now returns one note (`NOT_ALLOWED`): the fact, that
  neither asking again nor getting the same another way will change it, and the next
  step (do what does not need it, then answer from what is known and say what could not
  be done). An earlier wording, "do it another way", invited the same effect by another
  command and asked the user again. With only "the
  user rejected this" the model, refused a `list_dir`, wrote English text about what it
  would do next instead of answering. Every kind of refusal (a change, a command, a
  folder, a search, an MCP call) gets this note.
- After a refusal the answer is left alone: a refused call does not make a plain chat
  one that works on files (its answer is not judged "going on", which a small model got
  wrong and was pushed into writing a file), and the words said with the refused call,
  said again as the answer, are no copy (only answers to earlier requests are compared;
  the note on a copy no longer claims those answers were wrong).
- Rejected: any unknown tag as a call (`<br>`, `<div>` in real answers); stripping the
  tag only (the question stays unanswered and the user sees an empty reply).

## 53. A task ends only when it is done, waits, or is stopped (2026-12-07)
- The owner: a task ends only when the user must decide something, when the user stops
  it, or when everything asked is done. Gemma 4 12B on DeskFlow (207 messages) was sent
  back about 25 times, each shown as "the model wanted to finish".
- Words while the model's own plan has open steps are a report on the way: the task goes
  on with the next step, as often as there was work since the last report (no total
  limit; a model that only talks ends, as before). The words are read by the model (one
  short request) only when they may ask the user something. The interface calls it a
  report, not a wish to finish.
- Words that tell of tool calls the model never makes ("Виконую `edit_file`. Помилка."
  for 4480 characters) are cut where the calls are first told of (`_narrating`: one
  tool's name NARRATED_NAMES times, no call made); the note says nothing ran and nothing
  came back. Naming each tool once (an answer about what Meitapo can do) is not that.
- A change of comments and blank space only (`codecheck.same_code`: Python by its
  tokens, other languages by whole comment lines, unknown kinds never judged) is said
  in its result, and is no work: it does not re-arm the pushes, and the same failing
  check is not run again as if the code had changed.
- The model is told not to apologise (say what failed and make the next step) and not to
  write a call or its result in words.
- Rejected: a bigger push limit (the owner wants no stop while work remains; progress
  already bounds it); stripping apologies from the words (the model would still spend
  its steps on them).
- (Added the same day.) A reviewer's finding copies the line it is about (`code`); one
  whose line is not in the file as it is now is dismissed like a syntax error the app
  does not find. Qwen3 1.7B, reviewing a fix that had passed its check, reported the old
  line as still there, and the model broke the working code after it.
- (Added the same day.) A repeated write is refused with the fact that the file holds
  that change already and that a change with other content is applied. Told only "not
  run again" with the earlier "Changed (+4 -1 lines)", Gemma 4 decided the system blocks
  writes, said so for the rest of the task, and proposed a comment "so the system sees a
  change". A defect of the app inside a task ends it with a note saying so (`app_error`),
  never in silence.
- (Added the same day.) Words that say the model will go on ("I will run the test to
  confirm the fix") after a repair are checked first: the failing command runs, and when
  it passes the task ends. Pushed on in this case, Qwen3 1.7B rewrote a program whose
  check had just passed and broke it (eval round 20261207, py-average).

## 54. A model store: any GGUF model, judged for this machine before it is downloaded (2026-12-07)
- The owner: choosing a model opens a store where any model can be installed, with
  recommendations for the user's hardware. The old picker offered only the catalog.
- Three tabs (`app/market.py`, `models/market.py`, `ModelStore.svelte`): the catalog
  judged here (the planner's own pick first and marked, one quantisation recommended
  each); a search of Hugging Face (repos with GGUF files, most downloaded first); what is
  installed. A repo is judged without downloading it: its files are listed, and the
  smallest file's header is read over HTTP ranges, so the architecture is the file's own
  (never guessed from the name).
- Each quantisation is judged by the planner (`assign`), the same code that launches it.
  It "fits" only with a context the work can use (`Preferences.min_context`, or the
  model's whole context if shorter). The one recommended is the best quality that reaches
  the speed the user chose, else the fastest that fits. A speed is called measured only
  when this very configuration ran here with all of the machine; a speed scaled from
  another model's measurement is still an estimate.
- A repo the catalog downloads from is offered and installed under the catalog's id
  (`market.identity`), so its card knows it is installed.
- Downloads run in their own threads beside the working model and never stop it; the
  user chooses the new model when it is there. A cancelled download deletes what it left
  (the partial file and finished parts of a split model no installed model uses). One
  download of a file at a time in the app: the store and the runtime may both pull the
  same quantisation, the second waits for the first and can be cancelled while it waits
  (`ModelStore.pull`). A `meitapo models pull` in a terminal at the same time is not
  covered (a file lock would be; not needed so far).
- Removing refuses the model that runs, waits while the runtime prepares any model
  (which files it opens is decided as it goes: a retry or a CUDA try picks them; workers
  are held off during the removal, `ModelRuntime.idle`), and refuses Ollama's models
  (Ollama lists them again: they are deleted in Ollama). Guard and reviewer models are
  listed but not offered as the main model (`Offer.main`).
- Gated repos (an agreement on the website first) are shown but not downloaded: Meitapo
  holds no Hugging Face account, and getting around the agreement is not done.
- The CUDA offer, the model run instead of the saved one, and the build's notes are shown
  in the store too (`EngineNotes`, `SubstituteWarning`, shared with the first-run screen).
- Rejected: Ollama's library as a source (another registry and format for the same
  GGUF files; possible later); downloading files to read their header (gigabytes to judge
  one model); a separate "advanced" quantisation list (the select lists them all, the
  recommended one marked).

## 55. A stronger model reviews the work, started only for the review (2026-12-07)
- The supervisor was the main model with a fresh context. Qwen3 1.7B reviewing its own
  fix invented findings (a line "still there" that was gone, a wrong verdict on a test),
  and the model broke working code to satisfy them. Quoting the line (decision 53) drops
  invented lines, not wrong judgements: those need a model that knows more.
- The reviewer is the strongest installed model at least REVIEWER_MIN_GAIN (1.5) times as
  strong as the main one (score by parameters, weighted by the quantisation), with the
  reviewer role, that reviews at REVIEWER_MIN_TPS (3 tok/s, the "quality" speed: a review
  runs once or twice per task) or faster (`planner.choose_reviewer`). Same strength: one
  that fits beside the main model first, then another family. A stronger model of the same
  family is taken over a weaker one of another (the planner's old reviewer rule wanted only
  another family at 0.6 of the strength: "different mistakes", not fewer).
- It runs only for the review and stops after it: its memory is the user's the rest of
  the time. Beside the main model when both fit in the memory the main model leaves;
  otherwise the main model makes way: its prompt cache is saved (`--slot-save-path`,
  `/slots/0?action=save`), it stops, the reviewer runs alone, and the main model starts
  again with the cache restored, so the task does not read its conversation again
  (minutes on a CPU). While it is away, no task step runs (`base_url` is None).
- Only installed models: nothing is downloaded without the user. The store says who
  reviews, or that a stronger model would.
- No stronger model fits at that speed (a weak CPU-only laptop): the main model reviews
  with a fresh context, as before. The note on a review names who reviewed; a reviewer
  that does not start leaves the review to the main model and says so.
- `meitapo eval --reviewer auto|none|ID` runs the same pipeline; a reviewer gets its own
  rounds (the label names both models).
- Rejected: keeping the reviewer loaded (its memory taken for a step that runs once per
  task); a reviewer chosen by family before strength; downloading one unasked.

## 56. The catalog follows the newest generation; the work's context comes before helpers (2026-12-07)
- A review of the store asked why it offered Qwen3 when Qwen3.5 and Gemma 4 were out.
  The catalog was typed in by hand once and never followed new releases.
- Qwen3.5 (0.8B to 397B-A17B) and Gemma 4 (E2B to 31B) were added from their GGUF headers
  read over HTTP ranges (`models.hub.remote_spec`): parameters, layers, which layers keep
  a KV cache (Qwen3.5: one in four), the sliding-window layout (Gemma 4), exact file sizes.
  Gemma 4 E2B/E4B count their per-layer embedding tables as parameters (4.6B, 7.5B); those
  are looked up, not multiplied, so `active_params_b` is the "E" size of their names.
- A model of an old generation has `superseded_by`: it is not recommended while its
  successor is in the catalog. Installed, it stays the user's to choose (the setup lists
  it, and it is planned by id); the recommendation is the new generation (updated
  2026-12-09: Qwen3.5 2B passed 6-8 of 11 eval scenarios where Qwen3 1.7B passed 3). The ranking is still by size (`ModelSpec.score`), which cannot tell generations
  apart; superseding says it where it is known instead of inventing quality numbers.
- Qwen4-35B-A3B was not added: its GGUF (`qwen4exp`) needs llama.cpp b13024 or newer and
  is 35 GB at Q4_K_M (56B parameters with its n-gram embeddings), more than a 16 GB laptop
  holds. It joins when an engine update and a machine that holds it are both there.
- Quantisations offered for the new models: Q4_K_M, Q6_K, Q8_0 (Unsloth's "UD-" files are
  found under the same names, `find_quant`).
- The main model's context grows to `agent_context` (32K) before the guard and reviewer
  take memory. Gemma 4 31B on a 24 GB GPU kept 16K (about 5K for the work) so that a guard
  fitted beside it; room for the work is worth more than a helper alongside.
- An installed model is kept over a download that is not `DOWNLOAD_GAIN` (1.25) times as
  strong (`planner._keep_installed`, added 2026-12-09): Gemma 4 12B from Ollama (Q4_0) was
  installed, and the setup recommended 7 GB more for Gemma 4 12B Q4_K_M, the same model.
- Rejected: a hand-written quality score per model (no measurement behind it); removing
  Qwen3 (users have it installed, and can still choose it).

## 57. A task contract, read from the request before the work (2026-12-08)
- The owner's pipeline (task → contract → research → plan → branch → work → self-review →
  second reviewer → tests → human review) had a step Meitapo lacked: the contract. Without
  it the reviewer read the requirements from the request after the work, next to the
  model's last words. Qwen3.5 2B, asked what `greet("Оля")` returns, removed the "!" from
  the function; its own review then required what its words claimed ("returns `;`"), and
  the model broke the code to match.
- The contract (`agent/contract.py`): one narrow request, from the request alone: whether
  it asks for any change, and 1-6 conditions true when it is done. Made when the work
  starts (the task's first write), not for every request: a plain answer costs nothing
  more, which matters on a CPU where one request takes seconds. The app's own build makes
  it before its first file, so the user sees it before the work there too; when nothing
  made it earlier, it is made before the review. It shows as a step of the app's, item
  by item.
- The review judges its items by number (its schema has no free-text requirement), so a
  requirement cannot come from the model's words. A small model's contract can be wrong
  ("the code is not changed" for a repair): the reviewer marks such an item `not_asked`,
  shown, not blocking.
- A write is refused when the request is a question by both its words (`workflows.mode`)
  and its contract: either alone is a small model's or a regex's reading, and a change the
  user asked for must never be refused on one of them.
- The user edits the contract in its row while the task runs (running, checking or
  waiting for an approval): the items, one per line, and whether changes are asked. The
  row is marked as edited; the model gets one note with the new contract before its next
  step (history is not rewritten: that would cost the prompt cache minutes on a CPU), and
  the review judges the new items. Only the latest task's contract can be edited; an
  edit after the task ended is refused (`contract.not_running`).
- Not yet: stopping for the user's agreement before the work starts (it would add a wait
  to every change; editing while it runs covers a wrong reading); the board's feature
  carrying the contract.
- Rejected: a contract for every request (seconds per plain answer on a CPU); the
  supervisor's old free-text requirements next to the contract (the same invented ones).

## 58. A MoE model too big for the GPU keeps only experts in RAM (2026-12-09)
- A MoE model that did not fit the GPU was split by whole layers, so every token ran
  part of the attention and all the active experts of those layers on the CPU. llama.cpp's
  `--n-cpu-moe N` keeps every layer on the GPU but the expert weights of the first N; a
  token reads only a few experts, so little is read from RAM. Measured on an RTX 4060
  Laptop (8 GB), gpt-oss-20b: 27.5 tok/s by layers (6.5 GB VRAM), 30 tok/s with the experts
  of 14 layers in RAM (6.1 GB), 35 tok/s with 10 (7.9 GB). The planner's command, run
  for real, loaded in 5.8 GB and generated 29.5 tok/s (estimated 21.6).
- The planner offers both placements and keeps the faster one. It needs the experts'
  bytes per quant: read from the GGUF header (tensor types and shapes; `models/gguf.py`
  `TYPE_SIZES`, checked against the data offsets of real files), not from the share of
  parameters: in a mixed file they differ (gpt-oss: experts 84% of the bytes, 91% of the
  parameters, so the share of parameters would put 1 GB on the GPU where 1.9 GB is
  needed). A tensor of an unknown type leaves it unknown: then only the layer split.
  `expert_used_share` (experts per token / all) comes from the same header, and the
  active bytes per token are counted from them (the share of parameters was used before).
- The catalog's MoE entries carry `expert_size_gb` for each quant, read from their remote
  headers; an install adds its own. Installs from before keep the catalog's figure.
- Effect on plans: the main model changes only where a MoE model is now the best fit (the
  2x RTX 3090 server: Qwen3.5 122B-A10B with experts of 22 layers in RAM instead of
  Gemma 4 31B whole; its cards are then full, so the review is the main model's, with a
  fresh context). The model store shows MoE models as faster on mid-size cards.
- Rejected: a placement kind of its own (`split` already means both pools; the expert
  count says which split, and calibration records it); `--cpu-moe` for all experts (the
  count is chosen to fill the card).

## 59. A GGUF file the user has is added from the store, where it lies (2026-12-09)
- People who tried other apps (LM Studio, a download from a model page) have GGUF files
  already; only the CLI could add them (`meitapo models import`). The store's "Installed"
  tab now adds one: in the window through its own file dialog (opened by the core, as
  for folders: the page's content policy forbids pywebview's JavaScript bridge), in a
  browser tab by a typed path.
- The file is registered where it lies, never copied (a model is gigabytes) and never
  deleted by "remove" (it is unlisted). Only its header is read; the answer is the same
  judgement as for a download (how it would run here).
- Refused with a reason the interface translates: no such file, not `.gguf`, a part of
  a split model whose other parts are missing, an image add-on (`mmproj`, architecture
  `clip`, which LM Studio keeps beside the model) or a model with one merged in (llama.cpp
  does not load either), and a header that cannot be read. The quant comes from the file
  name, else the header's file type.
- LM Studio's and Hugging Face's cache models are found by themselves at each start, as
  Ollama's are (`models/apps.py`; one registration path for all three, `sync_found`):
  `~/.lmstudio/models` and `~/.cache/lm-studio/models` (`<publisher>/<repo>/<file>`), and
  the cache `huggingface_hub` uses (`HF_HUB_CACHE`, `HF_HOME/hub`, the XDG cache), the
  revision `refs/main` names first. A file from a repo the catalog downloads from takes
  the catalog's id and name. Image add-ons are passed over; a split model still missing
  parts (downloading) is not listed. "Remove" is refused for them with where to do it
  (`market.other_app`): unlisted, the next start would find them again. A folder the
  user chose in LM Studio is not read from its settings (not documented): such a model
  is added from a file.
- Not yet: a vision model's mmproj used for images (step 8).

## 60. Hooks: the user's checks at points of the model's work (2026-12-09)

- Claude Code runs the user's commands at points of the work; a project needs the same
  checks every time (a linter after a write, the tests before a commit or at the end).
  Meitapo has three events, the ones that change what the model does next:
  `after_write` (a file pattern, `{file}` the file written), `before_command` (a command
  pattern) and `task_end` (the model says a task that changed code is done).
- Only the user makes hooks: they live in the settings, as command rules do (decision 44),
  added and removed in the settings page through the API. Rejected: hooks in the
  project's own files (as `.claude/settings.json` holds them): the model could write
  one, and a cloned repository would run its commands on the first task.
- A hook runs without asking: the user wrote the command for this. It counts in one
  folder (a project) and runs there, so a hook for one project never runs in another.
- `before_command` matches as a deny rule does (`permissions.holds`): `git commit *` is
  found in `git add . && git commit -m x` and `git -C . commit`, never in `echo git
  commit`. It gates only the model's commands; the app's own checks only look at the
  work, and a refusal there would end the check as if the user had said no. It runs
  before the command is asked about: the user sees whether the tests passed first.
- What a hook prints reaches the model as facts and what to do: after a write in the
  hook's result (the file stays written: a hook is a check, not an approval); before a
  command as its refusal; at the end as a note that sends the task back, at most 3
  times, then the model reports (`stuck: hook_failed`). End hooks run before the
  supervisor: no review of work the user's own check refuses. An app-led build (and,
  since decision 72, an app-led repair) that passes its check runs the end hooks too; a
  failure hands its files to the model as the task's changes, with any write hook of the
  build that still fails (no model read those steps).
- Each run is a step of the app's (`ToolCall` named `hook`, `approved="always"`), shown
  like a command with its output live, and stopped with the task. A hook has 5 minutes
  (a test suite), not the 2 of a model's command. `{file}` is quoted for the shell the
  runner uses (bash; cmd on Windows), so a file name the model chose can never add a
  command: it must stand outside quotes (`"{file}"` is taken as `{file}`), and on Windows
  a name holding `%` or `!` (cmd expands them even in quotes) is not passed: the step
  says so. A hook a settings file holds that fails these checks, or has a field this
  version does not know, never runs.
- A hook that formats the file (`ruff format {file}`) changes it after the write: "undo"
  then refuses, saying the file was edited since (`change.edited_since`), as for any
  later edit.


## 61. Models trained for code join the store, ranked last until measured (2026-12-11)
- The owner asked to compare models trained for code with Gemma 4 12B on deskflow-mini.
  Qwen3-Coder 30B-A3B (`qwen3moe`) and Devstral Small 2 24B (`mistral3`) were added from
  their GGUF headers (parameters, layers, KV heads, exact file and expert sizes) and their
  authors' sampling settings.
- Each has `quality = 1.0`. This is not a quality estimate (decision 56 rejects those): it
  puts an unmeasured model below every other in the planner, so no recommendation changes
  (27 of 27 fixture plans are the same) while the store offers it to anyone who wants it.
  Without it, the size score picked Devstral for the RTX 3060 desktop and the MacBook,
  on no evidence, and before `mistral3` was seen loading in the bundled llama.cpp.
- The number is replaced, or removed, by a measurement: deskflow-mini runs of each model
  against Gemma 4 12B on the same machine.
- Not handled yet: Qwen3-Coder's `repetition_penalty` 1.05 (no setting for it).
- Rejected: leaving them out until measured (the owner would have to edit the catalog to
  try them); trusting the size score (it would change three recommendations unmeasured).

## 62. Lint and types are checked before every commit (2026-12-11)
- The project had neither. mypy found 59 errors in 20,000 lines; ruff, about twenty
  findings. Most were names used for two things (a `result` that was a check in one branch
  and could be None in another; `earlier` both the resumed work and a string) or
  annotations that meant a method named `list` instead of the builtin.
- Rules (pyproject.toml): ruff's rules that find bugs and dead code (default + B, UP, C4,
  PIE, RUF), not a style guide; mypy's default checks plus `possibly-undefined` (a name
  bound in one branch and read in another). Both pinned (`ruff==0.17.6`, `mypy==2.4.1`):
  a new version adds findings, and a commit should not fail because a tool updated.
- The pre-commit hook lints the staged files and type-checks the package when `src`
  changed (seconds). The tests stay before the hand-off, not in the hook.
- `mypy --strict` (226 errors) is not on: most are missing annotations in old code,
  which the strict mode would demand everywhere at once. Each module can opt in later.
- Learned on the way: a rename that mypy accepted broke the agent loop (95 tests failed);
  types do not replace the suite.

## 63. A library is loaded to check it; code that repeats its setup is not a loop (2026-12-11)
- First deskflow-mini runs (Gemma 4 12B, Qwen3.5 9B, each its own reviewer) scored 0/9
  and 2/9; neither number measured the model:
  - The request did not say what `resources` is; Gemma took a dict, the check passes a
    list. The scenario now says "список Resource". With that and one import bridged,
    Gemma's code passes 7/9.
  - The app built Gemma's package and called it done with nothing run: a library has
    no program to start, and Python has no static check (its files are parsed as they
    are written, which sees missing modules, not missing names). `__init__.py` imported
    BookingService from `.models`, so nothing imported at all.
  - Qwen3.5 9B's test file was cut as a loop three times (once at 1,356 characters): its
    tests built the same service, and 240 characters seen three times counted as going
    round. The task then stopped as stuck.
- Fixes, in the general path:
  - A toolchain may say how to `load` a library (`toolchains.toml`; Python: import its
    own modules, not its tests). It runs for a library only: importing a program could
    run its top-level code (wait for input, start a server).
  - The exact import fix handles relative imports (`from .models import X`), resolved to
    the module that defines X and written back relative.
  - A tool call's arguments are cut as a loop only when the text between the repeats
    repeats too, unit after unit, at the end. Words and reasoning keep the plain check
    (a sentence said three times is a loop there).
- Rejected: a larger window or more repeats for code (boilerplate grows with the file;
  any fixed number is wrong for some test file).

## 64. The context comes from the model and the machine, not a fixed maximum (2026-12-13)
- The plan stopped at 64K (`max_context`), a number written down with no measurement
  behind it, while the models' headers allow 128-256K. On a 24 GB card Gemma 4 12B and
  Qwen3.5 9B fit 256K whole on the GPU; the cap gave that away for nothing.
- Memory is not the only cost. Each token reads the cache of every token before it, and
  the chat's history fills the context before it is shortened (at 70%). Qwen3.5 9B with
  a full 256K would generate ~4x slower (estimated); on a CPU, attention is slow enough
  that an 8B model caching every layer halves its speed at 16K.
- So past what agent work needs (`agent_context`, decision 33), the context grows up to
  the model's own maximum while it costs no speed:
  - no layer or expert leaves the GPU (the speed at the working context is unchanged);
  - generating with the whole context in use keeps half the speed at the working context
    (`FULL_CONTEXT_SPEED`), or a comfortable speed anyway (a fast model that loses much
    of its speed is still quick: gpt-oss 20B on an RTX 4090 keeps ~36 of 163 tok/s
    with 128K in use);
  - memory from the budget only: a GPU's free memory, and RAM within the share set
    aside for models. Decision 11 kept leftover RAM (and unified memory) out entirely;
    the reserve it added keeps the user's programs safe, and a CPU's slow attention now
    stops the growth where it would hurt. A Mac's unified memory grows the context.
  How far that is follows from the model's cache layout (sliding windows, layers that
  keep no cache) and the machine's measured bandwidths, not from a size.
- `Preferences.max_context` is now the user's limit (None: the model's). `meitapo eval
  --context N` sets it, so a round measures exactly that context.
- A chosen model (`assign`) starts from the preferred context and grows like the plan's
  main model. It used to try every context up to the maximum and break a tie between two
  comfortable speeds by context: gpt-oss 20B on a 12 GB card took 64K with more experts
  in RAM (~27 tok/s) over 32K (~35 tok/s).
- A chosen model grows in the plan's two steps: first to `agent_context`, then past it.
  Growing from the model's maximum alone skipped 32K for Qwen3 1.7B (40,960 at most:
  halving tried 40,960 and 20,480), which then kept 16K. Any longer context is tried,
  not only a doubled one.
- Growing may switch the cache to q8_0 (1% by the score, half the memory). Before, the
  type chosen at 16K stayed: Qwen3.5 9B on the owner's 8 GB laptop kept 32K with f16
  where 64K with q8_0 fits whole on the GPU; it now gets 64K. Gemma 4 12B there stays at
  32K: 64K would move one more layer to the CPU.
- Fixture plans that changed (27 plans, 5 chosen models on 9 machines): each gained
  context at the same estimated speed: Gemma 4 31B on an RTX 4090 and on the M3 Max
  (unified) 32K -> 64K, small models on CPU laptops 16K -> 32K, chosen models on 24 GB
  cards up to their 128-256K.
- Rejected: a larger fixed maximum (wrong for the next model or machine); bounding the
  context by the time to read it again (prompt speed is not measured on GPUs until the
  first run, and splits read prompts on the GPU, which the estimate does not know).

## 65. A token's fixed cost and a split's cost are measured, not folded into bandwidth (2026-12-13)
- The calibration took each pool's bandwidth from the biggest model measured on it alone,
  as if a token were all reading. On the owner's laptop (RTX 4060 8 GB, llama.cpp b13024
  CUDA) that made the GPU read at 171 GB/s (Qwen3 1.7B) where Qwen3.5 9B reads at 214:
  ~1.6 ms of every token is fixed (kernel launches, synchronisation). With one small model
  measured, big models on the GPU were estimated a quarter too slow, so a split, whose CPU
  part was estimated right, looked cheap next to them: Gemma 4 12B with 45 of 48 layers on
  the GPU was estimated at 81% of its speed whole (19.9 against 24.6 tok/s); measured, 73%
  (23.5 against 32.0).
- Now each pool's figures come from a line through every model measured on it alone,
  `t0 = fixed + bytes / bandwidth`, once two sizes SIZE_SPREAD (2x) apart were measured
  and the line is physical (a fixed cost >= 0 and below every token's time, a positive
  cost per byte); else from the biggest model as before. A split is measured with its
  GPU share (`gpu_read_share`, the planner's own), and what splits take beyond their two
  parts is their cost per token (median, >= 0).
- The app measures once more only to learn these: a model of another size class on a pool
  measured with one size class only (two at most), and the first split once both pools
  were measured alone (a split recorded before shares were kept, once again).
- Measured on the owner's laptop through `meitapo bench`: GPU 227 GB/s and 1.6 ms per
  token; CPU 36 GB/s; a split costs 0.0 ms beyond its parts. Estimates then: Qwen3.5 9B
  36.0 tok/s (measured 37.6), Gemma whole 30.9 (32.0), 45 of 48 layers 23.5 (23.5).
  The split cost stays: on a slower link it is not zero, and it is measured, not assumed.
- With better estimates, a split's speed came near the comfortable one, and the score's
  gentle speed factor let an f16 cache with layers on the CPU (22 tok/s) beat q8_0 whole
  on the GPU (30): the cache type's 1% outweighed the layers. A better cache type is now
  offered only at the fastest placement for that context. Fixture plans that changed
  are faster (one or two more layers on the GPU; gpt-oss 20B on a 12 GB card 40 tok/s
  at 32K over 35 at 64K).
- Not fixed, found on the way: a split's prompt speed is estimated at ~150-290 tok/s where
  Gemma measured 1,047 (llama.cpp runs a prompt's matrix products on the GPU even for the
  layers kept in RAM). And Gemma 4 12B does not fit whole on the laptop's 8 GB by the
  plan's memory estimate (7.39 GiB at 16K against a 7.1 GiB budget), while it ran whole
  there at 16K: the estimate or the 512 MiB GPU reserve is too large. Both need their own
  measurements.

## 66. A file longer than one answer goes on where it was cut (2026-12-13)
- The guided build asked for each file with 3,000 tokens and failed the build when an
  answer was cut there. deskflow-mini with Gemma 4 12B scored 7, 0 and 7 of 9 in three
  runs (at 16K, 32K and 64K; its build used under 3K of context): in the second, its
  service ran past 3,000 tokens, nothing was built, and the task ended stuck. A file that long is ordinary (a service with nine rules).
- Now an answer cut at the limit is continued: the request is sent again with the
  answer so far as the assistant's message, which llama-server continues (it prefills
  the assistant's last message by default), and the prompt is cached. It ends when the
  answer ends, when the server says the context is full (the model's context is the
  limit, not a number), or when the text goes round (`agent/loops.py`, moved there from
  the chat so the agent layer can use it). llama-server b13024 sends the whole message
  back (the prefilled part, then the new text); both forms are read.
- Checked: on the laptop a file asked with 200 tokens per request came back whole in
  three (37 lines that compile); two deskflow-mini runs at 32K built the project (5 of
  9 rules each), one of them after its service was cut at 3,000 tokens and continued
  for 2,729 more.
- Rejected: a bigger number (a longer file fails the same way); the whole context as
  `max_tokens` (a model that loops would run until the context ends with no check
  between). The write still shows nothing while it runs (`writing...`); streaming
  the guided writes is the next step.

## 67. A library is used, not only loaded (2026-12-13)
- The guided build checked a library by importing it. deskflow-mini with Qwen3.5 9B at
  64K imported fine and scored 0 of 9: a method called `dt.tzinfo.utcnanoseconds()`,
  which does not exist, and every rule went through it. Importing runs no method, so a
  library could pass with any error inside its functions.
- Now, once it loads, the model writes a short script from the request and its contract
  (`guided.usage_script`): it imports the library by the names the request gives and
  calls each thing it asks for, catching only the errors the request says a call raises.
  The script is a file of the project, written with the usual approval card (the user
  sees it and can run it again), and the app runs it (the toolchain's `usage`/`use`,
  data like `load`). A failure goes through the same debugging as any other.
- It finds code that crashes, not wrong values. The first design asserted what the
  request states and kept a failing assert, like a user's test. The first real run
  (Qwen3.5 9B) showed why not: its script asserted 1 credit for 30 minutes of a 12-seat
  room, which the request prices double; the library was right, the script wrong, and
  the model spent the run fixing its own script. The model that wrote the code misreads
  the request the same way in a check. So the script runs with its asserts off (Python's
  `-O`, in the toolchain's `use`: the next run's model wrote asserts though told not to,
  one of them wrong again), and its lines are not kept: it is the model's code. Values
  are judged by the supervisor, against the contract, with a fresh context.
- That run shows the use: the script hit `NameError: timezone` inside a method that
  importing never ran; the app's debugging fixed one cause, the model the rest.
- The cost is one request per library build. A model that writes no script, or one the
  user refuses, leaves the library checked by loading it, and the card says so.
- Rejected: a test framework (pytest is not in the standard library; a project need not
  have one), and a script outside the project (the user could not see or keep it).

## 68. A split's prompt is read by the GPU (2026-12-13)
- A model split between the GPU and RAM was estimated to read a prompt at each pool's
  speed in turn: Gemma 4 12B with 3 of 48 layers in RAM at ~290 tok/s. It measured
  1,047; Qwen3.5 9B whole on the GPU measured 1,693. llama.cpp runs a prompt batch's
  matrix products on the GPU even for the layers kept in RAM, copying their weights to
  it batch by batch (op offload, batches of 32 tokens and more).
- Now a split's prompt token costs the GPU's time for the whole model plus the copy:
  seconds per GB kept in RAM (`estimate.ram_weight_bytes`: the layers off the GPU and
  the experts kept in RAM), fitted from measured splits once the GPU was measured alone
  (`Calibration.split_prompt_seconds_per_gb`; the laptop: 0.39 ms per GB, about 5 GB/s
  per 512-token batch). Until a split was measured the prompt speed is shown as
  unknown, not guessed; the first split a user runs is measured (decision 65).
- It only changes what the user is shown (the plan picks by generation speed).

## 69. Every planned layer on the GPU, and bytes placed as llama.cpp places them (2026-12-13)
- Found while measuring memory with llama-fit-params: llama.cpp counts the output layer
  in `--n-gpu-layers` and fills from the last layer down, so `-ngl N` of N layers kept
  layer 0 and its cache in RAM. Every model "whole on the GPU" was a split, each token
  crossing to the CPU. llama-bench on the laptop (RTX 4060): Qwen3 1.7B 162.7 -> 182.8
  tok/s, Gemma 4 12B 30.0 -> 32.8, Qwen3.5 9B 39.0 -> 44.7; through the app Qwen3.5 9B
  37.6 -> 43.4. Part of why Ollama, which offloads every layer, felt faster.
- The server now gets the plan's layers and the output layer (`server.engine_layers`).
- The memory estimate follows llama.cpp's layout, read from the file's tensor table
  (`ModelSpec.embedding_size_gb`, `output_size_gb`): the input embedding stays in RAM,
  the output matrix goes to the GPU with any layer (a copy of the embedding when the
  model reuses it as its output). Against llama-fit-params: Qwen3.5 9B at 64K 6,431 MiB
  estimated, 6,515 projected (before: 6,978, its 545 MiB embedding counted on the GPU);
  Qwen3 1.7B at 32K 4,938 and 4,978. A split's GPU part now holds the output matrix
  (spread over the layers before, a small split of Gemma was ~0.6 GB short).
- A token reads one row of the input embedding: a model with an output matrix of its own
  does not read the embedding's bytes. Counted, the GPU line through Qwen3 1.7B and
  Qwen3.5 9B gave 265 GB/s, above the card's 256; now 232 GB/s and 1.1 ms per token
  (1.6 before; part of that was the hop to the CPU).
- Results measured before (`BenchResult.layers_as_planned` false) are kept as history
  and count for nothing; the figures are fitted again when loaded, so each pool is
  measured once more on the next launch. An install from before reads its embedding and
  output once from its file.
- The earlier claim that the memory estimate was too cautious (Gemma 4 12B "would fit
  whole" on the laptop) was wrong: whole at 16K it needs 7,605 MiB by llama-fit-params,
  where CUDA reports 7,690 free, inside the 512 MiB reserve (llama.cpp's own default
  margin is 1,024). The reserve stays.
- Rejected: running llama-fit-params when planning (a process per configuration, and a
  model not downloaded yet has only its header): the tensor table gives the same layout.

## 70. After the computer slept, a model on a GPU starts again (2026-12-14)
- Seen on the owner's laptop (RTX 4060, CUDA), 2026-12-13: the system slept for 17
  minutes during an eval with Qwen3.5 9B. The driver could not save the GPU's memory
  (`NV_ERR_NO_MEMORY` in the journal, little RAM free), and after waking llama-server
  spun in `cudaStreamSynchronize` at 100% CPU with the GPU idle and `/health` still "ok".
  The app reads a model's answer with no time limit (a weak CPU may need minutes before
  its first token), so the request would never end; the user's stop ends the task, and
  the next request hangs again. The eval did not reach its time limit either: the loop's
  clock stops in sleep.
- `engines/sleep.py` tells a sleep by two system clocks, one that runs in sleep and one
  that stops (Linux `CLOCK_BOOTTIME` and `CLOCK_MONOTONIC`; Windows `GetTickCount64` and
  `QueryUnbiasedInterruptTime`; macOS `CLOCK_MONOTONIC` and `CLOCK_UPTIME_RAW`), so a
  clock set forward is no sleep. A thread of the runtime looks every 2 s, whatever runs;
  after a sleep of 5 s or more, a model with layers in a GPU's own memory is stopped and
  started again on the same port, so an address a long check holds stays good. A model
  in RAM, or on Metal (Apple's GPUs use the same RAM), goes on as it was. `/health`
  cannot tell a hung server, and a probe request would wait behind the hung one: the
  restart is the test. Any failure to start again ends in an error the user sees. A
  process stuck in the driver even when killed is said so, never waited for: `stop()`
  raises, so nothing is started while it holds its port and memory (a reviewer stuck so
  still gives the main model back; closing Meitapo goes on).
- A model on an integrated GPU (Vulkan on an AMD or Intel APU) is started again too,
  though its memory is RAM: whether its driver keeps it through sleep is not known, and a
  restart costs seconds where a hang costs the task. Metal is the one exception, because
  macOS keeps a model on it as RAM.
- The chats hear it first (`model_restart`): the task that talks to a model or runs a
  command stops and goes back in the queue, and nothing starts until the runtime says the
  restart is over (`model_restarted`, whatever came of it; not any "ready": the runtime
  publishes its whole state on every change, while the old model may still hang); then
  it goes on after a note, the same way a stopped task is resumed. A review in
  progress ends with it: its reviewer stops, the main model runs again if it made way,
  and only then does the runtime go on (it holds the same lock as the review); a main
  model started after the sleep is not started twice. A main model that made way for the
  review holds no memory: with the reviewer in RAM nothing is cut. A task that waits for
  the user is
  not stopped: the user may have walked away from a question, and the answer goes on
  once the model is back (a step taken during the restart would find no model, and a
  check would be skipped as if there were nothing to check). The user's stop is final,
  whatever stopped the task before.
- A review session stopped while it opens is closed once open, by the user's stop as by
  the sleep, or both, one after the other: left open, its reviewer kept the GPU and the
  main model never ran again (a defect from before, found by the review of this change).
  A task stopped while its session closes ends once it is closed, still stopped.
- Calls the restart cut short say so: the model reads "the task was stopped here", never
  "the user stopped the task" (a lie it acts on: it asks the user, or gives up), and the
  card says "stopped: the computer slept". An MCP server is told "the task was stopped",
  true of both.
- The note to the model says what happened to the work and what to do next, not why.
  The first note explained the sleep and the GPU; Qwen3 1.7B, asked for a story, wrote
  about resuming training after sleep. With the short note it went on with the story
  (2 of 2, and Qwen3.5 9B); the user reads why on the cards.
- The eval does the same (`run_scenario(restart=...)`), for a main model or a reviewer on
  a GPU: it waits for the cut task to end (a review it ran gives the main server back)
  before it restarts that server, not when that review's end started it after the sleep;
  a server that died in the sleep is started. Its time limit counts the time awake.
- Checked through the real path, the sleep played by `SIGSTOP` on llama-server mid-answer
  plus a sleep reported by the watch: Qwen3 1.7B and Qwen3.5 9B on the GPU, restarted on
  the same address and the task answered, 12 to 38 s from the wake. A sleep during a
  review was checked by tests only: with the models installed here no real run reached a
  review (Qwen3 1.7B's tasks ended app-led or stuck; Qwen3.5 9B has no stronger
  reviewer). A real sleep was not
  part of the check (the machine is not put to sleep by an agent), nor the Windows and
  macOS clocks (no such machine here).
- Rejected: a time limit on reading an answer (a weak CPU may need minutes before the
  first token; any limit is tuned on one machine), and watching the server's progress
  (`/slots`: a slow prompt and a hung server look alike for minutes).

## 71. A task that ended or waits for the user is said with a sound and a popup (2026-12-14)
- The owner: when the model has finished, or needs a confirmation, there should be a
  notification whether or not the user looks at the window, with a sound and a popup; the
  sound can be turned off in the settings.
- What is said: a task that began to wait for an approval, and one that ended by itself
  (answered, a question, a report, an error). The user's own stop and an interrupted task
  are silent. The window works it out from the tasks the core already sends
  (`lib/alerts.svelte.ts`), so the core sends data, not sentences; nothing is said for
  the tasks found when the window opens.
- A popup in the window, always (`Alerts.svelte`): a banner at the top right that opens its
  task. An approval stays while its task waits; the others leave 8 s after the user can
  see them (one raised while they were away waits for them).
- While the window is not in front (behind other windows, minimised), the system says it
  too: the window asks the core (`POST /api/notify`, in the user's language), and the core
  shows it the system's way (`app/notifier.py`): Linux the freedesktop service over D-Bus,
  in process through GLib (else `notify-send`), macOS `osascript`, Windows a toast through
  PowerShell. The text goes as data (arguments, the environment), never inside a command;
  a later notification of a task replaces its earlier one where the system can. Never
  raises: a desktop without notifications keeps the popup.
- The sound: a short tune the window plays itself (Web Audio, synthesised: no file to
  bundle, the same on every system), in front or not: Web Audio plays in a hidden or
  minimised WebKitGTK page (measured). Three kinds, so the ear knows which without
  looking: rising when a task is done, a call when the user is wanted, falling when not
  all went well. The owner asked for something pleasant and a little playful, in the
  spirit of the games they like (JoJo, Minecraft, Deltarune); the tunes are Meitapo's
  own, in a style, never a melody taken from a game or a show (that is someone else's
  work). Three styles in the settings ("Notifications", "Tune"): 8-bit (a pulse wave with
  a triangle bass, the default), music box (sine with an overtone and an echo), bell (two
  soft notes). The system notification goes silent while our tune plays (two sounds at
  once would be noise); the system's sound stays the fallback when the tune did not start
  (before the page may play, a sound card gone after a sleep: the page waits up to a
  second for it, and schedules nothing that would play late). Several tasks said at once
  (after a reconnect) get one tune, the most urgent, and a notification each. Turned off
  in the settings, neither plays.
- Each list of the tasks is numbered by the core (`revision`, counted from the clock so a
  core started again counts on from above): the state and the events come on different
  channels, and an older list that arrived after a newer one made a task end twice in the
  window's eyes ("Task done" twice, seen in WebKitGTK). Only a newer list is compared.
- WebKitGTK starts Web Audio only after the user's own click or key; started once, it may
  start again by itself (also in a hidden page), but a context made without one stays
  silent. So the first click or key starts it and lets it rest at once, and it rests
  again after each tune (a running one keeps the sound card busy). Until that first click
  or key, the system's notification sound says it instead.
- Checked through the real path: the core and a real model (Qwen3 1.7B) with the window in
  WebKitGTK (offscreen, private mode): a write waiting for approval raised its popup and,
  the window not in front, one D-Bus notification (seen with `dbus-monitor`): before the
  first click with the sound "message-new-instant", after it with `suppress-sound` while
  the page's own call played; in
  front, the tune played and no system notification; the end raised "Task done"; the
  switch and the tune saved the setting. The tunes, recorded from a private PulseAudio
  sink and read back by pitch, play the written notes (8-bit done 0.7 s, call 0.6 s,
  falling 1.1 s; music box about 1.2 s with its echo; bell 0.45 s). Not checked: how
  they sound to a person (no one listened), macOS and Windows (no such machine here), and
  clicking a system notification (it does not open the task yet).

## 72. The app's own build and repair are reviewed like the model's work (2026-12-14)
- Found while checking decision 70: no real run on this machine reached a review,
  because Qwen3 1.7B's tasks ended app-led. A build the app led (`_guided`, at a task's
  start or through `build_project`) ended at its passing check with the user's end hooks
  only; a repair the app led (`_repair`) ended with the model's words, with neither the
  end hooks nor the review. The same files written by the model's own steps went through
  both. So the work of the smallest models, which the app leads most, was the work the
  supervisor never saw.
- Now one round (`_review_round`) ends the work in all three places: the app's build, the
  app's repair, and the model's loop. The files the app's steps changed count as the
  task's (`_app_changes`), the user's end hooks run first (no review of work they
  refuse), then the review; what blocks goes to the model's loop as the usual note, and
  the rounds count on there (`MAX_REVIEWS`), so a task still ends in a result or an honest
  report. A file the app wrote is read before the model writes it whole (the `UNREAD`
  rule holds: the model's own context never saw it).
- Rejected: reviewing only builds (a repair changes code the user did not see written,
  more so than a build); trusting the app's check instead of a review (the check proves
  that the code runs, not that it does what was asked: a stub that prints a fixed number
  passes it).
- Checked through the real path (`meitapo eval --only py-new-wc,py-average`, a new round
  each): Qwen3 1.7B, reviewed by Gemma 4 12B in its place, and Gemma 4 12B reviewing
  itself (the smallest and the largest model here). Qwen3 1.7B's app-built `wc.py` passed
  the app's check but printed words, characters, lines: the new review found it (P1, the
  order the request gives), the model swapped it, a second review passed it, and the
  scenario's check passed (`3 9 45`); before this change the task ended there with the
  wrong program. Gemma 4 12B: the review after its app-led build and after its app-led
  repair passed both; 0.5 min each, both passed. Seen too, not changed here: on Qwen3
  1.7B's repair, handed to the model's loop, the reviewer called the fix of the code under
  test wrong ("the request asked to fix check_stats.py ... if check_stats.py is the entry
  point, the wrong file was targeted"), and the model, sent back, asked the user which
  file to change.
- So a repair's review is told it is one, and the check that showed the problem
  (`supervisor.prompt(repair=...)`, from the repair's command): the code that check runs
  is what is changed, and its assertions stay. Replayed on Gemma 4 12B with that review's
  inputs, 5 times without the fact and 5 with it: all 10 passed the fix, so the mistake
  did not come back outside the eval (another GPU split, a 16K context) and the fact's
  effect is not measured; it is kept as a fact the app has, the one the reviewer's
  reasoning lacked. Two more Qwen3 1.7B runs of py-average failed before any review (it
  edited the check, then repeated an edit whose text appears twice: `stuck: repeat`), as
  most of its earlier runs of that scenario did (4 of 12 passed on 2026-12-03).

## 73. A text file is no program: a plan of text documents runs nothing (2026-12-15)
- Seen in the app with Qwen3 1.7B, for "Створи файл hello.txt з одним рядком: привіт": the
  plan named the program `python3 hello.txt`; the check failed on the text (a traceback),
  the diagnosis and the handoff went to the model, and it rewrote the file as
  `print('привіт')`. The owner saw two write approvals turn a text file into code.
- Cause: `guided.start_command` took the plan's command without checking what it runs. A
  document is never a program, whatever the plan calls it.
- Fix: a command that names a text document (`facts.DOCUMENT_SUFFIXES`: `.txt`, `.md`,
  `.rst`, `.csv`, `.log`) is not a start. The toolchain's start is used, or none: then the
  check has nothing to run, as for a library. A plan with a program beside its text file
  keeps the program's start.
- Rejected: skipping the check for any plan without code files (a site served by
  `python3 -m http.server` has only HTML and is a program); asking the model for a better
  start (the rule is exact and costs no model call).
- Not covered: the model's own `run_command` on a text file, which is its step and passes
  the owner's approval like any command.
- CHECKED: the misbehaviour test `test_plans_a_text_file_as_a_program_and_rewrites_it_as_code`
  and `test_the_start_command_comes_from_the_plan_or_the_toolchain` (both fail without the
  rule); the new eval scenario `txt-new-hello` on Qwen3 1.7B through the real app: on the
  old code the file became `print('привіт')` and the check failed; with the fix it passed
  in one step. Full suite 896 passed; ruff, mypy clean.

## 74. An ambiguous edit to a failed check is a check edit (2026-12-15)
- Seen in the eval: Qwen3 1.7B, py-average, failed in 2 of 3 runs with `stuck:repeat`. It
  repeated `edit_file` on `check_stats.py` with old_text `average([2, 4, 6])`, which the
  file has twice. The edit tool refused each time ("found 2 times; include more surrounding
  text"), and the model sent the same call again.
- Cause: `_breaks_check` decides from `_edited_content`, which uses `guided.apply_edit`. That
  returns None for a text found more than once, so the check guard never saw the change and
  the model got only the count.
- Fix: for an ambiguous edit, `_edited_content` applies the replacement to every place. A
  failed check's text among them is then refused as a check edit (`CHECK_EDIT`), the same as
  an unambiguous one. Where no failed check is touched, the edit tool names the lines the
  text is on ("found 2 times, at line 3 and line 7"), so the model can give more of the text.
- Rejected: taking the first place (the edit would change a place the model did not name, and
  the refusal exists for that reason); refusing every ambiguous edit to a check file (a check
  file may need one edit in two places, and the line list is enough for that).
- RUN ONCE (2026-12-15, Qwen3 1.7B, py-average, 2 minutes, no reviewer): PASS in 22 steps. The
  refused check edit came twice, with its reason, and the model went on to `stats.py`. But 11 of 23
  calls failed, and `stuck:repeat` came from another repeat: it sent the same write to `stats.py`
  with a literal `\n` in it. The loop on the failed check is gone in this run; the scenario still
  repeats calls. One run is not a rate. The scripted tests pin the refusal and the lines
  (`test_repeats_an_ambiguous_edit_of_the_failed_check_until_stuck`,
  `test_says_on_which_lines_an_edit_text_is_found`).

## 75. A search that finds nothing says what it searched (2026-12-15)
- Seen in the eval: Qwen3 1.7B, py-average, searched `~/.cache/meitapo-eval/py-average` for
  `check_stats.py`; the answer was "no matches", and the model wrote that the file is not in
  the directory and that `stats.py` should be changed. The file was there: the check had just
  run it.
- Cause: `search_files` looks for text in the lines of files, never in file names, and its
  "no matches" did not say what it searched or where.
- Fix: the answer names the place and the text, and says that file names are not searched
  and `find_files` finds a file by its name. A search that finds a line is unchanged.
- Rejected: searching names too (two different questions under one tool; the model would stop
  reading which one it asked).
- Not done: `find_files` still answers "no files found" without the pattern and the place.
- CHECKED: `test_searches_a_file_name_as_text_and_takes_the_file_for_missing` (fails on the
  old "no matches"); `test_agent.py` pins the new text. Full suite 900 passed; ruff, mypy clean.

## 76. A click on a system notification shows its task (Linux, 2026-12-15)
- Seen by the owner: a notification said a task ended or waits for an answer, and a click on
  it did nothing. The app's own popup in the window already opened the task; the system's
  notification did not.
- Fix: the notification asks for the `default` action (a click on the notification itself, no
  button, so no words of ours in it). The core listens for `ActionInvoked` (`notifier.dbus_listen`),
  subscribed in the main thread before the window's loop runs: GLib delivers the signal in the
  context it was subscribed in. `Notifier.clicked(id)` maps the notification's id to the task it
  was shown for; a notification a newer one for its task replaced is no longer that task's.
  `desktop._revealed` restores and shows the window and publishes `reveal` with the chat id; the
  interface reveals it. The store does not import the navigation module (it registers a handler
  with `onReveal`, and navigation registers its `reveal`): no import cycle, no dynamic import.
- Rejected: an "Open" button (its label would be words in the core, or a translation of ours the
  core would send); listening from the API's worker threads (the signal would reach a loop nobody
  runs); naming the sender by its unique name (the service's name is stable, its unique name is not).
- Not done: macOS and Windows. The notification still shows there, but a click is not heard.
- CHECKED: `test_notifier.py` (14 pass, including the click mapping and the window and event path);
  the D-Bus part on the real session bus: `dbus_listen` did not hear a signal that `gdbus emit` sent
  (a sender other than the service's name owner); a process that owns a name received its own signal
  through a subscription by that name (Gio's sender filter is right). `dbus_listen` itself was not run
  against an owner's click.
  NOT CHECKED: a real click on a notification the desktop showed: no one clicked it in the test
  run (`click_check.py` waits 30 s for one). The interface build has no warnings; svelte-check 0 errors.
  Full suite 903 passed; ruff, mypy clean.

## 77. A project's memory is a file the model keeps and the user approves (2026-12-15)

- Problem: a fact the model learns in one chat (how the project runs or is tested, where a
  thing lives) is gone in the next. The owner's plan asked for memory across chats.
- Fix: `.meitapo/memory.md` in the project's folder, read when a task starts like the project's
  instructions ([instructions.py](src/meitapo/agent/instructions.py)): shown in the system prompt,
  cut at a line, within half the instructions' room. Where there is no file yet, the model is told at
  each task start that it may save a fact there, with write_file. A save is an ordinary write, so the
  user sees it as a diff and approves it. Only a file inside the project and not a link to secrets or
  Meitapo's data is read (the same check as the instructions).
- Rejected: facts in Meitapo's own data folder (the project would lose them when moved, and the user
  could not review them as files); the app writing facts from the model's last words (words are not
  facts, and no change may reach the file without the user's approval); a `remember` tool (one more
  tool on every request, when the write already shows the diff).
- NOT MEASURED: whether a real model saves a useful fact without being asked. A short real run would
  show it; the scripted tests pin the prompt, the cut and the approved write.
- CHECKED: [test_memory.py](tests/test_memory.py) (5 pass: shown and cached, told how to start, a link to
  secrets not read, cut at a line, a write saves it); [test_instructions.py](tests/test_instructions.py)
  still passes.

## 78. A project's skills are its own guides: listed in the prompt, read on demand (2026-12-15)

- Problem: the owner's plan wanted reusable guidance for a kind of work (a release, a migration, a
  checklist for a review) that the model follows when a task is that kind. Decision 48 keeps task
  guidance out of the system prompt, so the guidance cannot simply be loaded into it.
- Fix: `.meitapo/skills/<name>.md` in the project's folder. The system prompt lists each skill by its
  name, its first line and its path (at most 20; the rest are said to be in the folder). When a task
  is that kind of work, the model reads the skill with read_file. No new tool: the list and read_file
  are enough, and the tool list stays the same ([skills.py](src/meitapo/agent/skills.py)).
- The room: memory takes at most a third of it, the skill list a sixth, and the project's own
  instructions keep at least half, so the three together stay within it (decision 77).
- Rejected: every skill's body in the prompt (decision 48); a `load_skill` tool (one more tool on every
  request, when a skill is only a file the user already reads); the model writing skills (a skill is
  the user's guidance; the model may propose a change like any other write, and the user approves it).
- Not done: starting a skill with `/name` in the composer. The model judges from the one-line
  description whether a skill fits.
- NOT MEASURED: whether a small model reads the listed skill when it should. The scripted tests pin
  the listing, its cut, the cached prompt and the read.
- CHECKED: [test_skills.py](tests/test_skills.py) (the naming rule, links to secrets and files that are
  not .md left out, the listing, a long listing cut and said, the prompt, read_file); memory and
  instruction tests still pass.

## 79. A big request is split into features the user starts one by one (2026-12-15)

- Problem: a big request (a whole booking service) runs as one long task in one chat, and its
  context grows with every step. The owner's plan asked for an orchestrator that splits such a request
  into features, each with a fresh context.
- Fix: `POST /api/projects/{id}/split` with the request. The model answers a form of at most eight
  features (title and details, from the request only); each becomes a feature with its own chat, none
  started. The user starts each with the existing start, so every feature begins with a fresh context
  and no run begins without a click. In the new-task sheet, with a project chosen, "Split into features"
  sends the request there instead ([split.py](src/meitapo/agent/split.py), [projects.py](src/meitapo/app/chat/projects.py)).
- Refused, never cut: a request longer than 12000 characters ("split it in parts"); no model running;
  a form with no feature. Nothing is created in those cases.
- Rejected: starting the features one after another (a run the user did not choose; each start stays
  a choice, and a queue can come later as an option); one long chat that summarises between features
  (a fresh context per feature is the point of the split).
- Not done: the model does not check that the features cover the request (the user edits them, or
  splits again); the order is the model's, not enforced; a feature that depends on another is only
  as safe as the order the user starts them in.
- NOT MEASURED: the quality of a real model's split. The scripted tests pin the form, the refusals and
  the features made.
- CHECKED: [test_split.py](tests/test_split.py) (13 pass: the form parsed with blanks dropped and at most
  eight features, a bad form refused, the model asked for a form, the features with their own chats none
  started, the three refusals making nothing, the API refusal while no model runs); ruff and mypy clean;
  the frontend type check (0 errors) and build (no warnings). NOT CHECKED: the new-task sheet in
  WebKitGTK; a split with a real model.

## 80. Every asset the interface loads is a file from 'self' (2026-12-15)

- Problem: a small font was inlined by Vite as a `data:` URI (its default limit is 4 KB), and the
  content policy (`font-src 'self'`) refused it. In the window the monospace face lacked that subset and
  fell back to other fonts, silently.
- Fix: `build.assetsInlineLimit: 0` in [vite.config.ts](frontend/vite.config.ts): every asset is written as
  a file. The content policy is unchanged.
- Rejected: `data:` in the policy (it loosens the policy for every asset to save one request); a font
  list without the subset (the look differs by platform, silently).
- CHECKED: a WebKitGTK window (private session) loads the page with no content policy violation (a probe
  at document start records them: none; before the fix: `font-src data`).

## 81. A move up is the user's: the feed stops following, and comes back only at the end (2026-12-15)

- Problem: the feed followed the work while the user was less than 80 px above the end. A wheel notch up
  (about 60 px) was pulled back down by the next word, so the user could not read a chat while the model wrote.
- Fix: following is a state with a rule, in [Feed.svelte](frontend/src/components/talk/Feed.svelte). A wheel
  up or a touch moving the text down stops following at once, before the next word lands. A scroll
  that moves up and ends more than 48 px from the end stops it too. A move down into the last 48 px, or the
  pill "Донизу" (jump to latest, shown while not following), brings it back. The browser's own clamp
  (the text re-wrapped after a pane was dragged) is no move away from the end, and a view that follows
  stays at the end when its width changes.
- Rejected: a larger threshold (it stops the view for anyone who scrolled a little, and keeps pulling
  a reader near the end); following by "scrolled to the very end" only (the text grows while the user
  scrolls, so the very end is never reached).
- Not done: the scrollbar being dragged up by less than 48 px, within 48 px of the end, does not stop
  following (a wheel and a touch do). Keys in the feed are not handled (the feed takes no focus).
- CHECKED (WebKitGTK, private session, stub core streaming 260 deltas): 60 px and 300 px moves up during
  streaming stay where they were (before: 60 px snapped back to the end); the pill shows; a click on it goes to
  the end and the view follows again; a move down to the end resumes following; a pane drag does not
  stop following.

## 82. The widths of the sidebar and the task list are part of the look, dragged at the edges (2026-12-15)

- Problem: the three columns had fixed widths (236, 336 px), and the owner could not make the sidebar or
  the task list narrower or wider.
- Fix: each edge between the panes is a separator ([Splitter.svelte](frontend/src/components/ui/Splitter.svelte)):
  dragged with the pointer, moved with the arrow keys (Shift for a larger step), Home and End for the
  smallest and largest, a double click for the usual width. The widths are `sidebar_width` (180-320) and
  `list_width` (260-560) in [settings.py](src/meitapo/settings.py) `Appearance`, kept by the core like the rest
  of the look and served with the page. The task list's largest width leaves the work pane 360 px.
- Why the core and not the window: `localStorage` does not survive a launch in private mode (a new port
  each time), so the widths follow the look's own route.
- Rejected: reordering or detaching the panes (a larger change, not asked: the owner asked that they can
  be resized); collapsing a pane (one more state to keep; the arrow keys and Home already reach the
  smallest width).
- Not done: moving a pane to another side.
- NOT MEASURED: a real mouse drag. The checks dispatch pointer events in WebKitGTK (pointer capture is
  shimmed there, since a synthetic pointer has no capture).
- CHECKED: [test_app.py](tests/test_app.py) `test_the_pane_widths_are_kept_by_the_core_within_their_range`
  (kept, refused out of range, a saved out-of-range value falls back alone); WebKitGTK: drag +40 px, drag
  -60 px, Shift+Right +32 px, double click back to 236 px, and the widths after a reload.

## 83. The sidebar shows what the work depends on, and the list header counts its tasks (2026-12-15)

- Problem: the sidebar had a large empty part below the projects, and nothing in it said how the model
  was doing for the open chat.
- Fix: [Gauges.svelte](frontend/src/components/shell/Gauges.svelte) above the model card: the context the open
  chat uses (from its last answer, as "1.4K of 16K", the bar turns orange near full), the model's memory of
  the computer's RAM, and the mode and share of the machine the user chose. Every figure is one the core
  already sends; no speed is shown here (the model card keeps it, with "measured" or "estimated" from the core).
  The task list's header counts its tasks by group (waiting, running, queued, not started, done), in the
  groups there are.
- Rejected: a live RAM reading (the core does not send free memory; adding it needs a measure in the
  runtime, a separate change); a speed here (it would repeat the model card).
- Not done: free RAM and swap as the owner's reference shows them; per-account usage meters.
- CHECKED: WebKitGTK window: the card and the counts render with the stub data, the values do not cut in a
  236 px sidebar (the name above the value); the board view in the narrowest list (260 px) stays readable.

## 84. The ⋯ menus hold what the board and the composer do not already offer (2026-12-15)

- Problem: the task menu repeated actions the cards and the composer have (copy, stop, cancel), offered
  "continue in a new task" as an empty sheet, and lacked what the owner does after the model works: reopen
  the request, run a waiting task next, open the folder. The project menu offered writing AGENTS.md while the
  banner above the list offers the same.
- Fix: the task menu is rename, new task with this text (the chat's last request), run next (a waiting task
  that is not first), open folder (a project's task), the feature's done or reopen, and delete at the bottom.
  The project menu is project memory, open folder, review changes, rename, and remove at the bottom. Stop
  stays on the composer, cancel and run next on the queued card, copy on each message
  ([WorkPane.svelte](frontend/src/components/shell/WorkPane.svelte), [TaskList.svelte](frontend/src/components/shell/TaskList.svelte)).
- Rejected: moving the feature's done or reopen to a header chip (a layout change not asked for; it stays in
  the menu for now).
- CHECKED: WebKitGTK, the menu items per task and per project, with the items that are gone checked absent
  (see decision 85 for the memory sheet).

## 85. A project's memory is read and saved by the user; the save is the approval (2026-12-15)

- Problem: the model adds to `.meitapo/memory.md` only through a change the user approves, one line at a
  time in a diff. The user could not see the whole file, nor delete a line that was wrong.
- Fix: `GET` and `PUT /api/projects/{id}/memory` (the whole file as text) and `GET /api/projects/{id}/skills`
  (name and first line of each skill). The memory sheet shows the file, lets the user edit and delete lines,
  and saves with the button or Ctrl+Enter; the skills are listed under it, not edited
  ([project_files.py](src/meitapo/app/project_files.py), [ProjectMemory.svelte](frontend/src/components/ProjectMemory.svelte)).
  The user's save is their approval, so no diff is shown. The model reads the memory when a task starts
  (decision 77), so an edit reaches the next task, not the one running.
- Limits: a memory over 64 KiB (65536 bytes) is refused, not cut, so a save cannot drop what was never shown;
  a file or a link that leads to secrets, to Meitapo's data or outside the project is refused; a missing
  project folder is refused (a save does not build it back).
- Rejected: a delete button per line (a line is deleted by deleting it in the text; the sheet is one text);
  editing skills here (a skill is a file the user writes; the list is enough for now); a live update while
  a task runs (the prompt is cached; decision 48).
- CHECKED: [test_project_files.py](tests/test_project_files.py) (round trip, no temporary file left, the size
  limit both ways, links to secrets and outside refused, a folder where the file should be, a missing folder,
  skills listed and links left out, the routes and their codes); WebKitGTK: the sheet shows the file and the
  skills, Save is off until a change, saving writes the file in the project, Ctrl+Enter saves, Discard puts
  the saved text back.

## 86. A waiting task can be put next; the one put next most recently runs first (2026-12-15)

- Problem: the queue ran in the order the requests were sent. The owner wants a request to run after the
  one that runs now, without cancelling and sending it again.
- Fix: `Task.first_at` is set by `POST /api/tasks/{id}/next` (for a waiting task only). `TaskStore.queued()`
  sorts the waiting tasks by the time they were put next, the latest first, then by number; the interface
  sorts the queue the same way ([tasks.py](src/meitapo/app/tasks.py), [service.py](src/meitapo/app/chat/service.py) `run_next`,
  [store.svelte.ts](frontend/src/lib/store.svelte.ts) `inQueue`). A request cannot be put next while an earlier
  request of its own chat waits (`task.chat_order`): the chat's messages would be answered out of order. A
  task sent back to the queue (after a stop) is back in the order it was sent.
- Rejected: a numeric priority (a number asks the user to order everything; "next" is the one thing asked);
  pausing the running task (not asked); dragging in the queue (not asked).
- CHECKED: [test_tasks.py](tests/test_tasks.py) (the order with a running task, the latest put next first, the
  refusals `task.not_queued`, `task.chat_order`, `task.missing`); [test_app.py](tests/test_app.py) (the route's
  404 code); WebKitGTK: run next from the menu of the second task and from the queued card of the third; the
  queue order in the core after each.

## 87. Opening a project's folder is the user's action, not the model's (2026-12-15)

- Problem: after a model works in a project the most common next step is to open the folder, and the
  interface had no way to do it.
- Fix: `POST /api/projects/{id}/open` shows the project's folder in the file manager: `open` on macOS,
  `xdg-open` elsewhere, `os.startfile` on Windows. The command gets the folder as one argument, with no shell,
  and the folder comes from the project store, never from the request. The desktop passes the opener to the core
  (`desktop.py`); a test passes a recorder ([folders.py](src/meitapo/app/folders.py)).
- The model has no tool for it: the model is not involved, nothing is read, changed or run, so no approval.
- Rejected: opening files in an editor (a different action); a model tool to open a folder (the point is the user's).
- Not done: a message when the file manager fails to start beyond "no program can open the folder" (the
  refusal says so; the exit status of the started program is not read).
- CHECKED: [test_project_files.py](tests/test_project_files.py) (the route with a recorder, the refusal code
  when there is no opener, 404 for a missing project); WebKitGTK: "Open folder" from the task menu reached the
  core's opener with the project folder. Not checked: a real file manager opening on the owner's desktop.

## 88. The work pane keeps its width in a narrow window; below the sum of the minimums the page scrolls (2026-12-15)

- Problem: in the owner's window the work pane is squeezed to a sliver where only its ⋯ button shows. The
  pane widths (decision 82) protected the work pane only from 860 px up: the task list gave way, but the
  sidebar never did, and below about 800 px the work pane got what was left (0 to about 100 px). The window's
  minimum size (860 × 580, [desktop.py](src/meitapo/app/desktop.py)) is a request to the window system; where it
  does not hold, the layout has to stand by itself.
- Fix: [App.svelte](frontend/src/App.svelte) shows the sidebar narrower first (down to 180 px), then the task
  list (down to 260 px), so the work pane keeps 360 px. The saved widths are not changed; only the shown ones
  are. Below 800 px, the sum of the minimums, the grid keeps its minimums and the page scrolls sideways.
- Rejected: hiding the sidebar below a width (a new mode the owner did not ask for, and a choice for the owner);
  a smaller work pane minimum (the header and the composer then wrap a word per line).
- NOT MEASURED: a real window narrower than 860 px on the owner's system (the owner's window size is not known).
- CHECKED: WebKitGTK, the work pane's width at 1180 × 760 (608 px), 860 × 580 with the default widths (360 px)
  and with the largest saved widths (360 px, the sidebar gives way to 240 px), 600 × 580 and 520 × 580 (360 px,
  the page scrolls); the sidebar edge dragged +40 px at 1180 (236 → 276 px) and stopped at the minimum width
  where the work pane keeps 360 px; the 20-check click-through still passes.

## 89. GitHub actions go through the gh CLI; Jira waits for its own decision (2026-12-15)

- Problem: the owner wants the app to open issues and pull requests, and later to merge after a review.
  That needs a GitHub login. A token in `settings.json` would put a secret in Meitapo's own data (which the
  model never reaches) and send it with each request, one more thing to protect.
- Decision: GitHub actions run through `gh`, which keeps the login itself. Meitapo runs `gh` only for an
  action the user approved (its draft shown first), passes the arguments without a shell, and never reads
  gh's own login file (a secret place). When `gh` is missing, Meitapo installs it itself, into its own folder,
  the way it installs the llama.cpp engine: the official release, checked against its checksum, no root needed.
  It then shows the user what it did (the version, the source, the path). This is the owner's instruction for
  `gh` only (2026-12-15); every other download still needs the user's approval, as CLAUDE.md says.
  The owner chose this over an offer to install: "можеш і сам встановлювати замість юзера, просто показуй це йому".
- Jira is decided later. It has no standard CLI, so it will need an API token kept the way `search_key` is.
- Rejected: a GitHub token in `settings.json` (a secret in Meitapo's data, sent with every request).
- Not done: a system package manager (`dnf`) needs the user's root password, which Meitapo does not ask for, so it is not used.
- Built in decision 91 (issues). The install it asked for is built there too.

## 90. UI checks are developer tools in tools/ui-check, outside the test suite (2026-12-15)

- Problem: the interface was checked by hand each time, and the layout bugs (a squeezed work pane, a blocked
  font, a scroll that jumped) were found by the owner's screenshots. Unit tests and svelte-check do not see
  them: they need the page in the engine the app uses.
- Fix: [tools/ui-check](tools/ui-check/README.md): scripts that open the built interface in WebKitGTK, offscreen
  and private, against the real core, click through it and check what it shows. `check_panes.py` measures the
  panes at four window sizes and drags the sidebar edge; `check_projects.py` clicks through the task menus, the
  run-next queue and the project memory sheet. They are for developers and the owner, not part of the app.
- Not part of pytest: they need a display, GTK 3 and WebKit2 4.1. The desktop window itself is not tested here.
- Not a preview or a browser for the user: that is roadmap item 9, not built.
- Rejected: running them inside pytest (no display in the test runs; a slow step for every change).
- CHECKED: `check_projects.py` 19 of 19 and `check_panes.py` 13 of 13 on the current code; the pane script
  fails 9 of 13 on the layout before decision 88 (the work pane at 104 px at 600 px wide, 280 px at 860 px with
  the largest widths), so it does catch that layout.

## 91. An issue is drafted from a task and created with gh only when the user approves the draft (2026-12-15)

- Problem: the owner wants the app to open GitHub issues from its tasks (decision 89 chose gh for it). The model
  must not open anything by itself, and the user must see exactly what goes to GitHub.
- Decision: the model drafts a title and a Markdown body from the task's request, as a form the app reads
  ([issue_draft.py](src/meitapo/agent/issue_draft.py), the same way as [split.py](src/meitapo/agent/split.py)). The
  user sees the draft in a sheet, edits it, and presses create. That press is the approval; the model has no
  tool that creates an issue. The repository is the GitHub remote `origin` of the project's folder (github.com
  only); a folder without one is refused before anything runs.
- gh: the program on the system's PATH when there is one. Otherwise the release pinned in
  [github.toml](src/meitapo/catalog/github.toml) (version and sha256 of each archive) is downloaded, checked, and only
  its `bin/gh` program is kept, in Meitapo's own tools folder for that version. Nothing else is written and no package
  manager runs. The answer says what was installed (version, source, path). This is the owner's instruction for gh
  alone (decision 89); other downloads still need the user's approval.
- The login is gh's. When gh is not logged in the app says so (`github.not_logged_in`) and does not log in. The body
  goes to gh on stdin, the arguments are a list (no shell), and gh runs with prompts off, so it cannot wait for a
  terminal. A draft writes the user's home folder as `~`.
- Rejected: a model tool that creates the issue (no approval point); a GitHub token in `settings.json` (decision 89);
  installing gh with `dnf` (it needs the root password); a version check of gh at each run (the install folder is
  per version, and the system gh is used as it is).
- Language: issues are in English, as the owner's rule says for GitHub; the user edits the English text in the sheet.
- Drafts come from a task, a feature (its title and description, as it starts), or one finding of a review (decision 92).
  Not done: the pull request and its merge (step 3 of the plan);
  Jira (decision 89); editing or closing an issue.
- CHECKED: [test_github_install.py](tests/test_github_install.py), [test_github_cli.py](tests/test_github_cli.py),
  [test_github_service.py](tests/test_github_service.py), [test_issue_draft.py](tests/test_issue_draft.py) (no network:
  `httpx.MockTransport`, a fake runner). Real install: the pinned gh 2.107.0 for linux/amd64 was downloaded by the
  real install path into a scratch folder, its sha256 matched, and `gh --version` printed 2.107.0; a gh that is not
  logged in exits with 1 (measured). Real gh 2.87.3 on this machine: the status says logged in, the remote of a
  scratch repo parses, and an issue against a repository that does not exist was refused by gh itself
  (`github.failed`, nothing created). Not checked: a real issue on a real repository (it would publish to GitHub).
- CHECKED, features: the draft from a feature sends its title and description to the model (test and the click-through).
  The install path with no gh on PATH (the app's own flow, real download): the pinned gh 2.107.0 was installed into a
  scratch folder, checksum matched, the program ran and reported logged in, GitHub refused a nonexistent repository,
  and the folder holds only `bin/gh`; the status then reports source `meitapo`.
- CHECKED, interface: [check_issue.py](tools/ui-check/check_issue.py) in WebKitGTK, 11 of 11: the menu item, the sheet
  with the model's draft and the repository, nothing created before create, empty title disables create, the body
  reaches gh on stdin, the address shown; the sheet screenshot read. `npm run check` 0 errors 0 warnings; pytest 1008 passed.

## 92. A review's finding becomes one issue, drafted and approved the same way (2026-12-15)

- Problem: the owner wants the issues from a code review, not only from tasks. A review is not part of a project:
  it has its own folder, so its issue has to know where it goes.
- Decision: one issue per finding, chosen by the owner (a review with 15 findings makes 15 issues if each is
  created). The model drafts the title and body from the finding: its file, line, severity, words and code
  ([issue_draft.py](src/meitapo/agent/issue_draft.py) `finding_request`). The sheet is the same as for a task; the
  repository is the review's folder's `origin`. Nothing is created until the user presses create.
- Each draft answers with `scope`: the route the approved issue is created at (`/projects/<id>` or `/reviews/<id>`),
  so the sheet does not guess where it goes.
- Rejected: one issue for the whole review (not what the owner chose; a list of findings can be made later);
  a button that creates without the sheet (the approval is the point).
- Not done: a review's findings that are already fixed in the code (the issue is still made); editing an issue
  after it is made.
- CHECKED: [test_issue_draft.py](tests/test_issue_draft.py) (the request's text, the draft and its refusal when the
  finding is missing, the routes: draft, create, 404 for a missing review or finding); pytest 1015 passed; WebKitGTK
  [check_issue.py](tools/ui-check/check_issue.py) 14 of 14, including a seeded review: the finding's button opens the
  sheet, the draft asks the model about that finding, and the issue is created once (the fake gh records one call).
  The finding screenshot read: the button sits under the title in a narrow pane, not hidden.
- REVIEW (code-review, medium, branch against main; no fixes applied by the review): four findings. Fixed: a missing
  task is 404 (was 409); a folder that cannot be written, a timed-out git, and the home scrub that matched a longer
  folder name (`/home/ann` in `/home/annie`). Not done: the remote is checked after the model drafts (a nit: a
  project without a GitHub remote waits for the draft before the refusal). Not a finding: the codes reach the
  window through the cause chain (a test pins `model.not_ready` and `task.missing` in the response).

## 93. An approved command runs in a sandbox: the system read-only, the work writable, secrets hidden (2026-12-15)

- Problem: a command the user approved ran with the user's full rights. A rule that allows `make *` still let
  the command read `~/.ssh`, write anywhere, or reach a gh login. Decision 47 named a sandbox as the separate work
  that was missing; the rules only decide whether to ask, not what the code may touch.
- Decision: [sandbox.py](src/meitapo/agent/sandbox.py) runs each command in a bubblewrap mount namespace (no root).
  The system is read-only. Writable: the command's folder, the project's folder, and `~/.cache`. Hidden: the secret
  places (`SECRET_PLACES`) and Meitapo's own data; a hidden folder is emptied, a hidden file has /dev/null bound
  over it (its reads are refused). `/tmp` is private to the command, so a socket there (ssh-agent's) is not
  reachable. Network is not confined: each command and each web request is still approved.
- Probed once, at the first command ([execution.py](src/meitapo/app/chat/execution.py) `_sandbox_result`): bwrap must be on PATH
  and make a sandbox here. Where it does not (missing, or a container that forbids user namespaces) the command
  runs as before, and its card says so with the reason's code (`sandbox.missing`, `sandbox.failed`). A probe never
  raises.
- `.config/gh` joins the secret places: gh keeps its login there, and the model must not read it either.
- Rejected: refusing to run commands without a sandbox (it would stop the app on machines that forbid namespaces,
  and the user approves each command anyway); a read-only home with no `~/.cache` (pip, npm and pytest caches would
  fail); a shared `/tmp` (a command's /tmp file would reach the host, and an ssh-agent socket with it).
- Not done (the trial runs and the hooks: done in decision 96): the app's trial runs (`agent/trial.py`: the
  generated program started in its copy) are not sandboxed yet: they start with `Popen`, not through `run_command`.
  Their copy is in the system's temp folder, so the next step is to start them through the same confinement with the
  copy as the writable folder. Hooks (the user's own commands) run without a sandbox. The model is not told in its result that a command is sandboxed (a "Read-only
  file system" error is what it sees). Folders under `/tmp` other than the work's are invisible to a command (a
  limit of the private `/tmp`).
- CHECKED: [test_sandbox.py](tests/test_sandbox.py) 18 of 18 with bubblewrap here (the mounts, the secrets hidden
  from a real `cat`, the project written, `/` mounted read-only, a `/tmp` file not on the host, a hung command
  stopped at its timeout, the card's state). pytest 1037 passed by default; with `MEITAPO_TESTS_SANDBOXED=1` (every
  command in a sandbox) 1036 passed and 1 skipped (a test whose home sits under `/tmp`). ruff clean, mypy clean (97
  files), `npm --prefix frontend run check` 0 errors 0 warnings, build OK. WebKitGTK
  [check_sandbox.py](tools/ui-check/check_sandbox.py) 3 of 3 (the card reads "in a sandbox" and "without a sandbox:
  ..."; screenshot read).

## 94. The guard: a risk in a command's words asks the user every time, whatever the rules allow (2026-12-15)

- Problem: a rule of the user's matches the words of a command, not what it does. `rm *` allows `rm -rf ~` as
  well as `rm build`; `curl *` sends data out on the same terms. The rules decide whether to ask (decision 44), so a
  broad rule let a risky command run unasked, and the sandbox (decision 93) limits only what it can touch.
- Decision: [guard.py](src/meitapo/agent/guard.py) reads the words of every command a line runs, wrappers included
  (`xargs rm`, `sudo …`, `git -C repo push`), and names the risks it finds: `deletes` (rm, find -delete, git clean,
  git reset --hard), `sends` (curl, wget, ssh, scp, rsync, nc, gh, git push, npm publish, docker push…), `elevates`
  (sudo, doas, su, pkexec), `installs` (system package managers, npm install -g), `stops` (kill, pkill, shutdown…).
  A command with a risk is asked every time, whatever the rules say, with its risks on the card; no rule is offered
  for it, so nothing is kept that would never run unasked. The user's deny rules still refuse first.
- A command the app cannot read (`$(…)`, `bash -c`) is asked by the rules as before; the guard does not judge it.
- Rejected: letting a kept rule allow a risky command (that is the case this guards against); refusing risky commands
  outright (the user may want `rm` for build output: they are asked, not stopped); a model that judges every command
  now (no model is guaranteed alongside, and the planner's guard role is for when one fits).
- Not done (files that run code and the longer list: done in decision 96): the model check (the planner's guard
  role: a small model reads the proposed command when one fits); writes to files that run code later
  (`.github/workflows`, `.githooks`) in folders trusted with "auto" are not guarded yet; `dd`, `chmod -R`,
  `git checkout -- .` are not in the list; a rule the user keeps for a risky command is not kept (by design), so
  `curl` asks every time.
- CHECKED: [test_guard.py](tests/test_guard.py) 32 of 32 (the risk table, wrappers, a line the app cannot read, a
  rule that allows `rm *` but the user refuses: the file stays, no rule is offered; the user allows it once; a safe
  command still runs by its rule); pytest 1069 passed by default and 1068 passed with 1 skipped with
  `MEITAPO_TESTS_SANDBOXED=1`; ruff and mypy clean (98 files); WebKitGTK [check_sandbox.py](tools/ui-check/check_sandbox.py)
  4 of 4 (a card with the risks reads "asked each time: deletes files, sends data out"; screenshot read).

## 95. Jira issues: Jira Cloud through its REST API, a token in the settings, created on approval (2026-12-15)

- Problem: the owner wants issues in Jira as well as in GitHub. Jira has no CLI here, so an account is needed. The
  owner asked whether the site is Jira Cloud or the owner's own server, and left the choice to me; the owner had
  already chosen a token kept in the settings.
- Decision: Jira Cloud only: a site on atlassian.net, REST API v3, basic auth with the account's email and an API
  token ([api.py](src/meitapo/jira/api.py)). The token is kept in `settings.json`, as the Brave key is. The site must
  be https on atlassian.net and nothing else, so a typo in the settings cannot send the token to another host. A
  Jira issue is drafted by the model exactly as a GitHub one (the same sheet, with the Jira target) and created only
  when the user presses create ([jira.py](src/meitapo/app/jira.py)). The project key is kept in the settings or typed
  in the sheet. The issue type is "Task" when the project has it, else its first type that is not a subtask. The
  description is plain text in Jira's document format (paragraphs and line breaks).
- The settings never carry the token back: the window gets `token_set`. A site or a project key that cannot work is
  refused when it is saved (422), not at the first issue. A field left empty keeps what is saved.
- Drafts no longer depend on a GitHub remote: the draft says why there is no repository (`repo_code`, e.g.
  `github.no_remote`), so a Jira issue works in any folder; the GitHub sheet shows that reason and keeps create off.
- Why Cloud: it has API tokens, so no OAuth flow (which would need a registered app and a redirect back to a local
  address). Server and Data Center use other hosts and tokens; a second host rule is added when the owner needs one,
  not guessed now.
- Rejected: OAuth (see above); the OS keyring (the GitHub login stays in gh; a keyring is a new dependency, and the
  owner chose the settings); a list of the projects from Jira (the key is typed once, and a list would be more calls
  the user did not ask for).
- Not done: a check against a real Jira site (no site or token was used: the REST answers are the documented ones,
  and the tests use a mock transport, so the owner must try one issue with their own site before relying on it); the
  issue types other than Task; reading issues back; attachments.
- CHECKED: [test_jira.py](tests/test_jira.py) (the site rules, the project key, the title and body limits, the
  document format, the issue type, the request with the token in basic auth only, nothing sent for a refused title or
  site, each Jira answer as its code, the token in no message, the settings view, the routes, a patch that keeps or
  removes fields) and [test_issue_draft.py](tests/test_issue_draft.py) (a draft without a GitHub remote); pytest 1115
  passed by default and 1114 passed with 1 skipped with `MEITAPO_TESTS_SANDBOXED=1`; ruff and mypy clean (101 files);
  `npm --prefix frontend run check` 0 errors 0 warnings; build OK. WebKitGTK [check_jira.py](tools/ui-check/check_jira.py)
  13 of 13 (the settings form saves, the token is never shown, the sheet takes the key, nothing is sent before create,
  the address is shown, the mock Jira got the title and body); [check_issue.py](tools/ui-check/check_issue.py) 14 of 14
  (the GitHub sheet unchanged), and the other checks pass (projects 19, panes 13, sandbox 4). Screenshots read: the
  settings form and the sheet.

## 96. Trial runs and the user's hooks run in the sandbox; the guard reads more commands and files that run code (2026-12-15)

- Problem: three gaps left by decisions 93 and 94. The app's trial runs started the program with `Popen`, outside
  the sandbox, and so did the user's hooks, though both run what the model wrote (a program, a test suite). The guard
  did not know `dd`, `chmod -R` or `git checkout -- .`, and a file that runs code later (a CI workflow, a git hook)
  was written without asking in a folder the user set to "auto".
- Decision, sandbox: a trial run starts through `sandbox.argv` ([trial.py](src/meitapo/agent/trial.py)) with the
  copy as the only writable folder: `sandbox.confine(…, project=False)` leaves out the project's own folder, so the
  program cannot touch the original, and a write to an absolute path (a database at `/home/…`), which the copy could
  not redirect before, is refused. A server in the sandbox is still reached on 127.0.0.1 (the network is not
  confined). A hook runs in the same confinement as a command in its folder ([execution.py](src/meitapo/app/chat/execution.py)
  `_run_hook`). Both cards say "in a sandbox" or "without a sandbox" and why, through the same `_sandbox_state`.
- Decision, guard: `deletes` now also covers `dd`, `truncate`, `mkfs*`, `wipefs`, `fdisk`, `parted`, and git
  commands that throw work away (`checkout -- …` and `checkout .`, `restore` of the working tree, `stash drop` and
  `stash clear`, `branch -D`); a new risk `rewrites` is `chmod`, `chown` and `chgrp` with `-R`. A file that runs code
  by itself (`.github/workflows`, `.githooks`, `.husky`, `.gitlab-ci.yml`, `.circleci`: `CODE_RUNNERS` in
  [workspace.py](src/meitapo/agent/workspace.py)) is never written without approval, even in an "auto" folder
  (`Policy.check_write` is False for it); its card carries the risk `runs_code`.
- Not touched on purpose: `git checkout main` (it moves, it throws nothing away), `git restore --staged` (it only
  unstages), `chmod +x file` (one file), `sed -i`, `mv` (too common: asking each time would teach the user to press
  through).
- Rejected: leaving hooks outside the sandbox because the user set them (what a hook runs is mostly the model's
  work: tests, linters over its files, and the user can still make a hook that needs more by working outside the
  app); the project's folder writable for a trial (the copy exists so the original stays as it is).
- Not done: the model check of the guard. It needs a second model resident beside the main one: the planner can
  assign the guard role, but the runtime does not serve it yet, and a prompt on the main model would replace its
  cache (minutes on a CPU). It can only add questions, never remove one, so it is safe to add later; it needs a
  bounded run on a real model (the smallest and the largest a plan can pick) to be believed. Limits that remain: a
  program that needs `~/.npm` or another cache outside `~/.cache` fails read-only in the sandbox, as a command does;
  the files that run code are a list (`CODE_RUNNERS`), not every file a tool may execute (`Makefile`, `package.json`
  scripts: a command the user approves runs those).
- CHECKED: [test_sandbox.py](tests/test_sandbox.py) 27 of 27 with bubblewrap here (a trial writes only its copy and
  cannot read `~/.ssh`: it fails when the sandbox is switched off; a server in the sandbox is reached; a hook writes
  the project and not home and cannot read a secret; the cards, with and without a sandbox);
  [test_guard.py](tests/test_guard.py) (the longer table, and a write to a workflow or a git hook asked in an "auto"
  folder, refused and allowed, while `.github/CODEOWNERS` is written as before); [test_agent.py](tests/test_agent.py)
  (`check_write` and `runs_code`); pytest 1154 passed by default and 1153 passed with 1 skipped with
  `MEITAPO_TESTS_SANDBOXED=1`; ruff and mypy clean; `npm --prefix frontend run check` 0 errors 0 warnings; build OK.
  WebKitGTK [check_sandbox.py](tools/ui-check/check_sandbox.py) 7 of 7 (the trial run and the chmod and write cards;
  screenshot read).

## 97. A fresh review of the sandbox, the guard and Jira: what it found and what was done (2026-12-15)

A reviewer with no memory of the code (`/code-review`, high, the commits after `952cf57`) reported nine findings.
Each was measured before it was fixed; one was not what it said.

- Not a bypass: the guard did not see risks inside `bash -c '…'`, `eval` or `find -exec`, and the finding said a
  rule such as `bash *` would let them run. Measured: `judge` asks for every one of those lines whatever the rules
  say (a command that is given another command is never allowed by a rule). What was missing was the card's badge
  and the rule offered for it. The guard now reads the inner code (`bash -c`, `eval`, `find -exec`, past `env`).
- Confirmed and fixed, security: (1) the project's `.git/hooks` and `.git/config` and the files of `CODE_RUNNERS` were
  writable inside the sandbox, so an approved command could plant a hook that runs with the user's full rights at the
  next commit: they are bound read-only inside the writable folders (`sandbox.protected`; git's own writes, a commit
  and a branch, still work; `git config` and `git remote add` fail in a sandbox, a limit that is stated in the
  module). (2) The environment passed whole: variables that look like secrets (`*_TOKEN`, `*_API_KEY`, `*_PASSWORD`,
  `SSH_AUTH_SOCK`, `AWS_*`…) are not passed on (`--unsetenv`); the session's credential sockets under
  `$XDG_RUNTIME_DIR` (`gnupg`, `keyring`, `gcr`, `ssh-agent.socket`) are hidden. (3) `git -C repo stash drop` was not
  seen (the subcommand was filtered out of its own arguments): the words after the subcommand are taken by
  position; `checkout -f`, `switch -f` and `checkout <rev> <file>` are now risks. (4) `scrub` left the home path
  whole when a full stop or a comma ended a sentence, so the home path reached GitHub or Jira.
- Confirmed and fixed, smaller: `CODE_RUNNERS` also lists `.github/actions`, `.pre-commit-config.yaml`, lefthook,
  `Jenkinsfile`, `.travis.yml`, Azure and Bitbucket pipelines, `.envrc`, `.vscode/tasks.json`; `npm i -g`, `npm add -g`,
  `pnpm add -g` and `yarn global add` are `installs`; the `runs_code` badge is shown only where the folder would not
  have asked (a "read" folder asks anyway); a Jira site is one plain host name (`[a-z0-9-]+`), `httpx.InvalidURL` is
  `jira.unreachable`, and a rejection whose `errors` is not an object is a refusal with no detail.
- Not done, and said in [sandbox.py](src/meitapo/agent/sandbox.py): the network is shared, so the session's D-Bus (an
  abstract socket) is reachable and a program written to get out could. The sandbox limits what a command does by
  mistake or from a prompt it was fed; it is not a wall against hostile code. An `unshare-net` would stop `npm
  install` and a server a trial uses; the user approves each command, which stays the first line.
- CHECKED: each new test fails when its protection is removed (a mutation: no read-only runners, no unset variables,
  no hidden sockets); [test_sandbox.py](tests/test_sandbox.py) 54 of 54 with bubblewrap here (a command cannot write
  a hook, the config or a workflow but `git commit` and `git branch` work; a token variable is not seen and a plain
  one is; the agent socket is not a socket inside), [test_guard.py](tests/test_guard.py), [test_jira.py](tests/test_jira.py),
  [test_issue_draft.py](tests/test_issue_draft.py), [test_agent.py](tests/test_agent.py).

## 98. A pull request: a branch, one commit of the files the user chose, a push and gh, on the user's approval (2026-12-15)

- Problem: the owner wants the app to open a pull request for a finished piece of work (and later to merge it). That
  changes the user's checkout and publishes code, so it must show exactly what it will do and do nothing before the
  user presses create.
- Decision: the sheet ([PullSheet.svelte](frontend/src/components/shell/PullSheet.svelte)) opens from the menu of a task or a
  feature. The model writes the title and description from the request, the chosen files and the diff
  ([issue_draft.py](src/meitapo/agent/issue_draft.py) `derive_pull`; the diff is cut to what the model's context allows, like
  the review's prompt). The sheet shows the repository, the branch, the base, the files that differ from HEAD (the work's
  ticked; the user's own file unticked; a file that looks like a secret listed struck out and never committed), and one line
  saying what will happen. Pressing create runs, in this order, and only then: checks that change nothing (names, files,
  the remote, gh and its login, git's identity); `git switch -c <branch>` from where the user is; `git add` and one
  `git commit` of the ticked files; `git push --set-upstream origin <branch>` (never forced); `gh pr create`. The user
  stays on the new branch (the base is not touched); the sheet says so.
- Why this checkout and not a plumbing commit that leaves it alone: the changes stay uncommitted on the user's branch
  when the commit is made on the side, and the later pull of the merged work then meets them. On the new branch the
  state after the merge is the ordinary one: switch back and pull.
- Failures: until the commit exists every step is undone (the files unstaged, the branch removed, the user back where
  they were; a detached HEAD too). After it nothing is deleted or switched, because the commit would be the only copy.
  A push that fails keeps the commit on its branch and says so (`github.push_failed`, with git's own reason line); the same
  sheet pressed again carries on from the push, with the same files (they are committed now) or with none. A pull request
  that already exists for the branch is returned as the made one. A second commit onto a branch the user is on is refused
  (`github.branch_exists`).
- Safety: the files in the request must be among those that differ from HEAD in the project's folder (a symlink that leads
  out is not), and none may look like a secret (`.env`, keys, `.npmrc`, `credentials.*`, but `.env.example` is allowed); the
  branch and base names are letters, digits, `.`, `_`, `-` and `/` between parts, so a name cannot be taken for an
  option; paths are literal (`--literal-pathspecs`); the title goes as an argument and the body on stdin; git and gh start
  without a shell, with prompts off and in a session of their own, so ssh has no terminal to ask a passphrase on and
  fails at once (the user's own ssh command is never replaced: decision 100). The user's own git hooks run on the commit as they would
  for the user. Status codes: what the user chose that cannot work is 422, a state of the repository 409, a push or gh that
  failed 502.
- Rejected: committing every changed file (a user's own work-in-progress file would go to GitHub); a force push (it can
  destroy a remote branch); `--no-verify` (the project's own checks are the user's); `gh auth setup-git` (it changes the
  user's git settings); choosing the base by a network call (`origin/HEAD` is known locally, and the user can edit it).
- Not done: auto-merge (done in decision 99); a pull request for a code review; a draft pull request; assigning reviewers or
  labels; a base other than a branch on `origin`; a repository that is not on github.com.
- CHECKED: [test_github_pull.py](tests/test_github_pull.py) 97 tests with real git in scratch repositories (a bare
  repository stands in for GitHub, a fake gh records its calls): the names, the changed files (modified, new, deleted,
  renamed, a folder inside a repository, a symlink out, an unfinished merge), the commit of only the chosen files with the
  user's own file untouched, the undo when a hook refuses (also from a detached HEAD), a file named like a pattern, the
  push and its failure, the sheet pressed again, every refusal before anything changes (no branch, no gh call), and the
  routes with their status codes and the session token. Each of four protections fails its test when removed (literal
  paths, the undo, the secret check, the folder filter). WebKitGTK [check_pull.py](tools/ui-check/check_pull.py) 17 of 17;
  screenshots read (the sheet, the failed push, the result at the top). Not checked: a real pull request on GitHub (it
  would publish a branch to a repository): gh is a fake, and git pushes to a local bare repository.

## 99. Auto-merge: Meitapo merges a pull request when it is ready, only when the user ticked it (2026-12-15)

- Problem: the owner wants a pull request merged "after a successful review and green checks", and wants it optional.
  A merge publishes to the repository's main line and cannot be taken back, so it must be the user's act, for one pull
  request, on facts GitHub reports, and never on a guess.
- Decision: a tick in the pull request sheet, off at first, with the method (squash by default, merge commit, rebase).
  The tick is the approval, and it is for that pull request, the commit that was pushed and that method. The watcher
  ([pulls.py](src/meitapo/app/pulls.py)) keeps the list on disk (`pulls.json` in Meitapo's folder, which the model cannot
  reach, so a watch can only come from the sheet), looks at each pull request about once a minute with `gh pr view --json`,
  and when it is ready runs `gh pr merge --<method> --match-head-commit <the pushed commit>`. It runs while the app is
  open; the list is looked at again when the app starts. The state is shown in Settings > Integrations (what it waits for,
  the checks, a button to merge now, to stop, to remove), and a popup, the tune and a system notification say when it was
  merged or why it was not. The user's own stop is silent.
- Ready ([merge.py](src/meitapo/github/merge.py) `judge`, pure): the pull request is open and on the commit the user
  approved; no check failed, none still runs, and at least one was reported; nobody asked for changes; the review the
  repository requires, if it requires one, is given; the branch has no conflict and is not behind; GitHub says it is
  mergeable. A check conclusion that is not known is not green. Everything else is a stop that says what (`checks_failed`,
  `changes_requested`, `conflict`, `behind`, `head_changed`, `closed`) or a wait that says what for (checks, review, a draft,
  the branch rules, GitHub still working it out). A wait of a day is given up and said so (`gave_up`).
- No checks at all is not green: after three minutes for the first check to appear it stops (`no_checks`) and says it
  will not merge without the user's word; the user's "merge now" is that word. The repository that has no CI is the
  ordinary case here, so the button asks a second time, naming the base and the method, and then merges.
- "Review": GitHub's own review decision is respected where the repository asks for a review (`REVIEW_REQUIRED` waits,
  `CHANGES_REQUESTED` stops). Where it asks for none, no approval is demanded: the author cannot approve their own pull
  request on GitHub, so demanding one would make a solo repository's auto-merge useless. A stricter mode can be added.
- Safety: the merge names the approved commit, so a push made after the check is refused by GitHub, and the watch also
  stops at once when the branch holds another commit (`head_changed`). Meitapo never uses `--admin` (it would skip the
  repository's rules), never `--auto` (that needs the repository's setting), and does not delete the branch (the repository
  may). "Merge now" still stops at a failed check, a change asked for, a conflict and a changed commit. A pull request the
  user stopped is never merged, even when the stop came while gh was being asked. gh that is logged out ends the watch
  (`not_logged_in`); gh that cannot be asked is tried again and ends it only after ten looks in a row (`error`). A merge gh
  refuses is a stop with gh's own words (`merge_failed`) and is not retried by itself.
- Rejected: GitHub's own auto-merge (`gh pr merge --auto`: it needs "allow auto-merge" in the repository settings, and it
  would act when the app is closed, without the commit check this does); polling faster than a minute (the checks take
  minutes, and the rate limit is shared with the user's own use). A merge that gh accepts and GitHub shows as still open (a
  merge queue) is marked `requested`: the watch says "merging", does not ask again (decision 100), and ends when GitHub
  says merged or closed, or after the day.
- Not done: a stricter mode that demands an approval; merging while the app is closed (a GitHub Action would be needed, and
  that is the repository's, not ours); pulling the merged work into the user's checkout (the user switches back and pulls,
  as decision 98 says); a pull request that was not made by the sheet.
- CHECKED: [test_github_merge.py](tests/test_github_merge.py) 123 tests (what each kind of check and status is read as, the
  judgement table, the exact gh calls, the watcher over a fake GitHub: a green merge once, a failure, no checks, a changed
  commit, a login lost, ten failed looks in a row, a merge refused, a merge queue, a restart, a stop during a look, merge now
  and its refusals, the list file) and the routes in [test_github_pull.py](tests/test_github_pull.py) (the watch made with
  the pull request, refused before anything is made when there is no watcher, the token on every route). Sixteen
  protections each make a test fail when removed (the commit named in the merge, the head check, an unknown conclusion,
  no checks, a required review, a change asked for, a running or a failed check, the user's stop, the count of failed
  looks, being due). WebKitGTK [check_merge.py](tools/ui-check/check_merge.py) 26 of 26 and the screenshots read.
  The field names and the merge flags were checked against the real gh 2.87.3 (offline). Not checked: a real merge on
  GitHub (it would change a repository): gh is a fake.

## 100. A second fresh review of the pull request and the auto-merge: what it found and what was done (2026-12-15)

`/code-review high 9eae4ed..HEAD` returned six findings. Each was reproduced with a test that failed, then fixed.

- **A project that is a folder of a bigger repository could not make a pull request.** The changed files are named from the
  repository's top (git's porcelain), and git was run in the project's folder, where `sub/in.py` is `sub/sub/in.py`: the
  add, the commit, the diff for the model and the undo all missed the file. The calls that take file names now run from
  the repository's top.
- **The undo lost what the user had staged.** When the commit failed (a pre-commit hook says no, which is ordinary), the
  chosen files were unstaged, including a version the user had staged on purpose. The index entries of the chosen files
  are saved before the add (`ls-files -s -z`) and put back (`update-index --index-info`).
- **A merge queue made a false failure.** gh accepts a merge into a queue, the pull request still reads open, and the
  next look asked for the merge again, which gh refuses: a "merge failed" alert for a pull request that was merging. A
  watch whose merge gh accepted is `requested`: it waits as "merging", is not asked again, and ends on merged, closed or
  after a day.
- **The app replaced the user's ssh command** (my decision 98): `GIT_SSH_COMMAND=ssh -o BatchMode=yes` beats a project's
  `core.sshCommand` and `GIT_SSH`, which I measured with marker scripts, so a push could use the wrong key. It is gone. What
  it was for (no passphrase prompt waiting on a terminal) is done by running gh and git in a session of their own.
- **Watching failed after the pull request was made.** The route now keeps the answer (the address) and says in the sheet
  that the pull request could not be watched.
- **A watch stopped before its first look was never forgotten.** It ages out a week from when it was made.

Each fix has a test that fails when the fix is removed (nine mutations, all caught). Not changed: GitHub's merge queue has
not been tried for real; a queue that ejects the pull request leaves it "merging" until the day is over.

## 101. The preview of what the model built: its own window, its own address, started on the user's press (2026-12-15)

- Problem: the model builds a site or a service, and the user has to leave the app to see it. The owner's choice (2026-12-13):
  a window of its own, not a panel; the page is untrusted code and must never be the app's page, token or API; the project
  runs in its own folder after the user approves how it starts.
- Decision: a project's menu has "Preview…" ([PreviewSheet.svelte](frontend/src/components/shell/PreviewSheet.svelte)). The sheet
  offers what the project declares: a `Procfile`'s `web:` process or `package.json`'s `start` / `dev` script as a start command
  (`suggest`, no framework is known by name), else a static site when there is an `index.html`; the user can write the command.
  The press of "Start" is the approval, and the sheet says what will happen first. The page opens in a native window of its own
  (`PreviewWindows` in [desktop.py](src/meitapo/app/desktop.py): pywebview, no `js_api`, so no bridge to the core), on the preview's
  own port on 127.0.0.1.
- Two kinds, in [preview.py](src/meitapo/app/preview.py). **Static**: Meitapo serves the folder itself (`StaticSite`) and runs nothing
  of the project. It answers GET and HEAD only, for the host names of this computer only (a rebound name is refused), lists no
  folder, serves no file or folder whose name starts with a dot or looks like a secret (`is_secret`, the same rule the pull request
  uses), nothing that leads out of the folder (a link included), and sends `Cache-Control: no-store` so a reload shows the files as
  they are now. **Command**: run in the project's folder through the same sandbox as the model's commands (the project's folder
  writable, the home folder read-only, secrets hidden; without bubblewrap it runs with the user's rights and the sheet says so), with
  `$PORT` (and `{port}` in the command) naming a free port. The server is found by the address it prints, `$PORT`, or a common port,
  the way a trial run finds it ([serving.py](src/meitapo/agent/serving.py), moved out of `trial.py` and shared). The project's own tools
  (`node_modules/.bin`, `.venv/bin`) come first on PATH: the command itself exports it, because the login shell it runs in
  may set PATH again (Debian's /etc/profile does) and the environment alone would be lost.
- Untrusted page: its address is another origin than the app's, so it has neither the app's token nor its storage, and the API
  refuses a request that carries another origin or no token. [check_preview.py](tools/ui-check/check_preview.py) loads a page in a
  real WebKit window that tries to read the API (blocked) and to send it a blind POST (refused, nothing started).
- The window is the preview: closing it stops the server (my choice; no server is left running unseen). One preview per project
  (a new one stops the old), four in all. A server that ends by itself is `ended`; one that exits or opens no port within a minute
  is `failed` with the reason and its output. A removed project's preview ends with it. Every preview ends with the app: the process
  is started through `engines/server.py`'s spawner thread with `PR_SET_PDEATHSIG` (`spawn_bound`) and bubblewrap's `--die-with-parent`,
  so a thread that ends does not take it down early and the app that ends does not leave it behind. The app's own window closing
  closes the preview windows, so the app ends with it.
- Why not the model's command: the plan with the verified start command is not kept after the task (`guided.start_command`), so
  the sheet offers what the project declares, and the user can write the rest. Offering the verified command is next.
- Rejected: a panel inside the app (the page would share the app's origin or a frame of it; the owner chose a window); serving a
  command's output through Meitapo (a proxy would make the page the app's neighbour again); starting the server when the task ends
  (the start is the user's, decision 44); keeping a closed window's server alive (unseen processes).
- Limits, said plainly: the sandbox shares the network and the session's D-Bus with the user (decision 93), so a command can reach the
  network; a grandchild that escaped its process group could outlive a SIGKILL of Meitapo; the static site does not answer Range
  requests; the real pywebview window was not opened in these checks (a second WebKit window stands in for it).
- CHECKED: [test_preview.py](tests/test_preview.py) and [test_preview_api.py](tests/test_preview_api.py) 104 tests: the suggestion from
  each manifest, the static site over a table of names (dot files, secrets, traversal in every spelling, links in and out, hosts) and
  over real HTTP, the service with real servers (a start by `$PORT` and by `{port}`, stop ends the whole process group, a command that
  exits, one that opens no port, one that ends by itself, a spawn that fails, a stop or a failure racing the start), a real bubblewrap
  run (the project writable, the home folder and `~/.ssh` not), the routes with their codes and statuses, the token and the origin on
  every route, the window class over a fake pywebview. Thirty-three mutations each make a test fail when removed (the secret and
  dot denial, traversal, the host check, the stop of the process, the site and the window, the window close, the replace of an old
  preview, the limit, the bound start, the command's checks, the port, the sandbox on the start route, the thread of the close
  callback, no js_api, and more). WebKitGTK [check_preview.py](tools/ui-check/check_preview.py) 35 of 35, the screenshots read.

## 102. A fresh review of the preview: what it found and what was done (2026-12-15)

`/code-review high 94ce900..HEAD` returned six findings. Each was reproduced with a test that failed, then fixed.

- **A server could be left running while its preview was marked failed.** After the process was started, an exception (a server
  printed "port 70000", and probing it raised `OverflowError`, which is not an `OSError`) ended the thread and the preview was
  `failed`, with nothing to stop it. Whatever goes wrong after the start now stops the process; `host_of` no longer raises for a port
  that is no port. A trial run shares this code and had the same hole in the probe.
- **The static site's name rule did not hold after a link was followed.** `ln -s .git g` served `/g/config`: the rule looked at the
  requested names, and the file it landed on was checked by its own name only. It now holds for every part of the resolved path, so
  a link with a harmless name to `.git`, to `.env` or to a folder named like a secret is not served.
- **A server that ended by itself left its window open on a dead address**, and the view still said there was a window. Ending (and
  failing) now closes the window.
- **Ending a server held the service's lock for seconds.** The interface's reads (the list, the sheet) take that lock, and a server
  that ignores SIGTERM takes five seconds to be killed. Now the preview is marked stopped under the lock and its server, site and
  window are ended after it is let go; a window is opened outside it too, and one made for a preview that was stopped meanwhile is
  closed again. The app ending ends all servers at the same time.
- **A long Procfile command was cut and offered as the project's own.** It is offered whole and `start` refuses it by its code.
- **The project's tools were not first on PATH where the login shell resets PATH** (Debian and Ubuntu; the trial run had the same).
  The command now exports PATH itself.

Each fix has a test that fails when the fix is removed (thirteen mutations, all caught; two survived at first, and a test was added or
a redundant guard removed). Not changed: a real Debian machine was not available, so the PATH reset was reproduced with a
`~/.bash_profile` that sets PATH.

## 103. The user does not type the preview's start command (2026-12-16)

The owner opened the preview of a FastAPI project that had no Procfile or package.json, typed the field's grey placeholder
(`npm run dev`) as if it were the suggestion, and got `ENOENT`. They asked that the app work out how a project starts.

The sheet now offers, in this order:

1. **The command that served the project before**: a task's trial run that passed (the check already starts the server and uses
   it), or a preview that reached "running". It is kept on the project (`Project.start`). A preview of that command that fails
   forgets it, so a command that stopped being right is not offered for ever.
2. **What the project declares**: Procfile `web:`, package.json `start`/`dev`, a Dockerfile's ENTRYPOINT and CMD, a Makefile's
   `run`/`start`/`serve`/`dev` target. These are ways to declare a start command, not frameworks. A Dockerfile's command is made
   to run here: 127.0.0.1 instead of 0.0.0.0, the exposed port replaced by a free one, paths under WORKDIR taken in the folder,
   the image's own wrappers left out, nothing offered when it runs a program that exists only in the image.
3. **A static page** (`index.html`).
4. **The model**, when there is none of these: asked by the sheet itself, in one narrow JSON question, from the file list, the
   commands in the notes, the manifests and the heads of entry files (`main`, `app`, `server` ...), within the model's context.
   This is the general path for any language; a per-framework table was rejected.

Nothing changes about who approves: a command found any of these ways is only put in the field, the user can change it, and
"Start" is the press that runs it, in the sandbox. A command the user did not type shows what `agent/guard.py` sees in it
("deletes or overwrites files"), and the model's answer is said to be the model's. The facts the model gets never include a file
that starts with a dot, looks like a secret or is a link leading out; the same holds now for the files the declarations are read
from. The placeholder is no longer a command.

A bare file server (`http.server`) is never remembered: it would hand out `.env` and `.git`, which the preview's own static
server hides. Remembered and Procfile commands listen on this computer only. The model has one slot, so while a task runs the
sheet does not ask it by itself (the button does), and an answer about the same files is kept.

Trying candidate commands until one opens a port was rejected: it would run code the user had not approved.

Tried on a copy of the project that failed: the Dockerfile's command, rewritten, started it in the sandbox. Not tried with a real
model: how often a small one gets the command right is unmeasured.

## 104. A fix that only changes how the check runs becomes how the check runs (2026-12-16)

In the owner's FastAPI build the check ran `pytest`, which could not import the project. The diagnosis chose `run_command`:
`export PYTHONPATH=$PYTHONPATH:. && pytest …`. Run as its own command it got 6 of 8 tests to pass; the next round ran plain
`pytest` again, saw the same import error, and called that "the same failure came back". The build was handed off, never
reached the server, and left pages that answer 422 and 500.

A remedy that is the failed trial command with only a setting before it (variables, an activation, a move to the project's
folder, `python -m`) now replaces the trial's command, as `change_start` does, and the card says so. A move and an activation
are left out (the trial runs in a copy of the folder, with the project's tools on PATH). Anything more than a setting (an
install, another program) is still run as its own command. Python's path was not set for every trial instead: the fault is in
the check ignoring its own fix, which is the same in any language.

## 105. An error the preview shows is sent to the model by one press (2026-12-16)

The preview of the owner's project answered 422 on its start page. To get it fixed they would have had to copy the error, say
which project it was and how it was started. They asked for a button.

**Noticing.** The app asks a started server for its start page itself (GET only, on this computer), so a server that logs nothing
is noticed too; the pages the user opens afterwards are read from the server's access log. A 5xx anywhere is a fault, and a 4xx
except 401 and 403; a start page with nothing on it (404) and a missing icon are not.

**The press** ("Let the model fix it") makes a new task in a new chat of the project. The request is composed by the interface,
in the interface's language, and shown in the chat like any other: the folder, the command, the failing requests with what the
server answered, and the end of its output marked as data, not instructions (the output is written by untrusted code). Paths
outside the project are shortened. Every write and command is approved as in any task.

**The check.** The task carries the preview's command (`Task.check`): the app runs it in a trial and debugs as for any repair
(decision 72), without asking the model for a command that shows the problem, whatever words the request has. `Task.ran`: the
project did start, so its dependencies are not installed again. When the trial finds nothing, or passes without having made a
request the report is about (a POST no form sends), the free loop takes the report with its tools, the chat says which request
was not made, and what the model then changes is checked with the preview's command. The server takes the command and the
failing requests from the preview it holds, never from the request.

**The output is written by untrusted code.** Only paths of the preview are asked for again (a line naming another computer is
not read), and what the server answered and printed is inside the block marked as data.

Continuing the chat of the task that built the project was rejected: it may be long, deleted or about other things, and a new
task starts with a short context, which matters for a small model. Fixing without a press was rejected: the user decides what is
worked on.

A task list's highlight was found lagging on the way (the new task's row was marked in the wrong place): it now counts the
offsets of the rows' wrappers and follows rows that leave late.

Not measured: how often a real model, a small one above all, fixes what the button sends.

## 106. A check of a server says what really happened, and the model is not asked to run it (2026-12-16)

A real run of the preview's fix (Qwen3.5 9B, the owner's FastAPI project) went wrong in places that were the app's.

**The trial told things that were not so.**

- A server started with `uvicorn --reload` failed at start-up and its watcher stayed running. The check read "still running
  after 20 s" and passed it. A program that is still running, opened no port and ends its output in an error (a traceback, an
  `…Error:` line, a panic, a server's own "failed to start") now fails. A server that was served before in the chat must be
  served again: running is not enough.
- After any answer with status 500 the trial said the server had stopped answering. uvicorn closes that connection, and the
  client sent the next request into it. The trial's client now keeps no connection alive: one request, one connection, which
  is slower by nothing that matters on this computer. Retrying a failed request was the alternative; it would have hidden a
  server that really drops requests.

**The diagnosis saw the wrong text.** A library's `base.py` in a traceback brought the project's `repositories/base.py` in first,
and `main.py` was cut in the middle of a line; the model "found" a missing bracket there. Files are now ordered by what names
them (the failure, last named first; then the command; then what the task wrote), a bare name does not count at the end of
another path, the room follows the model's context (8,000 to 24,000 characters) and a file is cut between lines and said to be
cut.

**The handed-over failure sent the model the wrong way.** For a server it was told to run the check's command: `{port}` is the
app's to fill, `run_command` ends what it starts, and there is no tool for the check. The note for a server now says so and
asks for the fix and words; `run_command` refuses `{port}` with the reason.

**Smaller.** The answer to a fix's question is the same fix, checked the same way (asked anew, the model named another
command). A fix that only puts files back as they were when the check failed is refused (`reverts`). Last words written with
the tools closed are told that nothing runs after them.

A generic tool that starts a server and leaves it running was not added here: it needs a place to show and stop what runs,
which is the next step of the roadmap (the server panel).

Each is pinned by a scripted test; how often a real model now gets the owner's project fixed is not measured.

## 107. Every file is written whole by one function, which keeps its permissions (2026-12-16)

Replacing a file through a temporary one was written out in ten places, each a little differently, and the one that writes
the user's files made a new file with the default permissions: an edit took the executable bit off a script (0755 became
0644) and opened a private file to everyone (0600 became 0644). Saving a project's memory did the opposite and left it
readable by its owner only.

`meitapo/files.py` `write_whole` is now the only way: a temporary file with a name of its own beside the target, the target's
permissions put on it, then one rename. Writing into the file itself would keep permissions, owner and links too, but a
crash or a full disk would leave half of the user's source; copying the permissions after writing would leave a private
file readable for a moment. Owner and extended attributes of the replaced file are not carried over.

## 108. A streaming answer is drawn block by block (2026-12-16)

The window drew the whole answer again for every few characters: markdown, highlighting, sanitising and a new page tree, up
to 20 times a second. Measured in WebKitGTK with a model streaming 100 tokens a second: at 24,000 characters the window was
frozen for 23 of 60 seconds (up to 170 ms at a time) and fell behind the model. Now only the last block is drawn as it grows;
written blocks keep their place (0.9 s frozen in all, and it keeps up). A finished answer is drawn whole once, so it looks
exactly as when the chat is opened again. `tools/ui-check/check_stream.py` pins both.

Drawing long answers less often was simpler, but each draw would still freeze the window and the text would jump; a tree
diffing library is a new dependency and still parses everything each time. The per-token checks for loops and copies in the
core were measured too (1.3 s of processor over 8,000 tokens, under 2% of the answer's time) and left as they are.

## 109. A review runs nothing the reviewed repository brings (2026-12-16)

Pressing "Review" on a repository ran `.venv/bin/ruff` from that repository, and git ran the file watcher and filters its
`.git/config` named: code of an untrusted folder (an archive that came with its `.git`), with no question and outside the
sandbox. The linter is now Meitapo's own ruff or the one on the user's PATH, never a file inside the repository (its
configuration still applies; it runs no code). git reads the changes with the watcher off, the repository's own filters
empty (the user's global ones, such as git lfs, stay), no text converters and no signature checks; the overrides go through
the environment, since a filter's name may hold `=`.

Running the checks in the sandbox instead was the other way; the sandbox is not there on every system, and nothing is lost by
not running the repository's copy. The pull request flow is unchanged: it commits the user's own work, where git's hooks and
filters must run.

## 110. The API's routes are in one module an area (2026-12-16)

`create_app` was one function of 940 lines holding all 88 routes, their request models and error tables. The routes moved to
`app/routes/` (settings, market, chats, projects, issues, previews, reviews), each a FastAPI `APIRouter`; `app/server.py`
keeps what guards every request (host, token, origin, headers), the socket and the page. The bodies were moved as they are:
the same 88 paths, handlers and sync/async were compared before and after. Guarding in one place, not per router, stays: a new
route cannot forget it.

## 111. A project's git history is shown in the app, over the whole window (2026-12-16)

The first of the developer's tools drawn instead of typed (the owner's aim: take the routine off the programmer). A
project's menu, a task's menu and the palette open "Git history": the commits as a graph with their branches and tags, what
is not committed yet, and for a chosen commit its message, people, parents and each file with its diff; search, one branch,
one file's history. It only reads.

The core reads and lays out (`meitapo/history.py`), the window draws: the lanes are pure logic, so they are tested without a
window. A commit's first parent keeps the commit's lane down to the parent's row, so a branch visibly starts where it was
made. A search or an author filter leaves commits whose parents are not listed, so it has no graph. `meitapo/gitread.py` is
the one way git runs when the app only reads, with decision 109's guards; the review uses it too.

Not chosen: an Obsidian-like web of commits and files as the main view (history has an order, and a force layout loses it;
it may come later as a second view around one file or pull request); a graph library (large, draws what it likes, and the
page's CSP would constrain it); a side panel (a graph, messages and diffs do not fit in one); a plugin framework for tools
(there is one tool; its shape is drawn from two, not one).

## 112. git that only reads is also kept from hooks, submodules, fetching and other folders (2026-12-16)

A fresh review of decision 109 found that opening a repository could still run its programs: `git diff` refreshes the
index and calls the `post-index-change` hook, git looks into submodules with their own filters, and a partial clone
fetches a missing object with the program its remote names. `core.worktree` could also point the reading at another of the
user's repositories, whose uncommitted work a review would then give the model. `gitread.Reader` now turns hooks off,
never looks into a submodule's files, forbids fetching, and tells git the work tree is the folder that holds `.git` (a
bare repository is not read). The overrides are `-c` options: they work on every git, unlike the environment variables
decision 109 chose (git 2.31 and later); a filter whose name holds `=` cannot be named that way, and such a repository is
not read. New files of the uncommitted changes are read by Meitapo itself, not by a git process each.

## 113. Diffs are numbered and coloured, and read side by side on the whole window (2026-12-16)

The owner found the changes hard to read: coloured lines without numbers, in a narrow pane. Every diff (history, review,
a chat's approval card) now has line numbers on both sides, the file's syntax colours and the changed words marked. A
commit's changes also open over the whole window, its files on the left, in one column or the old beside the new; the
choice is kept in the appearance settings, since the window keeps nothing itself.

The numbers are not part of the text, so a copy of a diff is clean. Words are marked only when two lines share half of the
shorter and a quarter of the longer: on rewritten lines the marks were noise. highlight.js was already bundled. A diff
library (diff2html, Monaco) was not taken: a new dependency to keep in step with the page's CSP and the app's look, for
what is a few hundred lines.

## 114. A folder's `.git` may not lend it another repository; a large diff is drawn on request (2026-12-16)

A second review of 112 found that the folder's `.git` itself could point away: a `gitdir:` file, a symlink or a
`commondir` naming another of the user's repositories, whose commits the history and a review would then show. Meitapo
now reads a repository only when the git directory is inside the folder, or names the folder back (a linked worktree, a
submodule). A repository made with `git init --separate-git-dir` is therefore not read.

The reader of a commit's changes draws files up to 3000 diff lines; the rest open on a click. Drawing all of up to
20,000 lines holds up a weak machine's window. Drawing each file as it scrolls into view was not taken: WebKit keeps no
scroll position when content above grows, so the page would jump.

## 115. The local model explains a commit: prose, on request, kept by hash and language (2026-12-16)

The history shows what changed; the model says what it means. On a button, never by itself: the model has one slot, and
explanations are written one at a time. The answer is streamed Markdown, not a JSON form as a review's is: there is
nothing for the app to check in it, and the reader sees it grow. A commit's is kept (hash and language never go stale);
uncommitted changes' is not, and says when they have moved on. Secret files' content is never given, nor binary or
generated ones'; the diff takes at most about half the context, small files whole, big ones cut, and the answer says
which. A repeat is cut as in the chat (by sentence and by characters). An answer the server broke off is shown as an
error and not kept.

What real runs changed. A file list with line counts came back as the answer, so the counts are not given and a file with
a diff is named only over it. A three-line change asked for a list was padded by repeating, so a small change is asked
for a few sentences. Instructed in English, Qwen3 1.7B answered big commits in English, so the instruction is in the
reply's language. Its Ukrainian stays weak and it still goes round on big commits; Qwen3.5 9B explains them well.

## 116. No diff gives the model a secret file's content (2026-12-16)

The history and its explanations held `.env` and its like back from the model; the code review and the draft of a pull
request's description did not. One rule now, by the file's name (secretfiles.py), for every diff the model reads; a
renamed file is judged by its old name too. A review shows such a file as skipped and says why. A diff program or
text converter of the user's is not used for these diffs: its output names no files, and what names none is dropped.

The price: a source file named like one (`credentials.py`) is not reviewed either. Looking for secrets in the content
was not taken: it misses what it does not know, and a miss here cannot be undone.
Names are compared without their case, and `prod.env`, `.envrc` and service account keys count too: the first rule
knew only names that start with `.env`. A secret under a name that says nothing (`config.json`) is still not known.

## 117. Pull requests are drawn on the history's graph, read with gh when the history opens (2026-12-16)

A pull request is marked where it shows on the graph: on its branch's last commit and on the commit that merged it. The
commit's pane says where it is (state, checks, review, description, its page); a list in the header holds all of the
open ones and the newest 50, those whose commits are not fetched too. It only reads. Nothing is given to the model.

The list is asked of GitHub when the history opens and on "Read again", as a git client does, not behind a button of its
own: the repository is the user's and nothing is written. Not on each return to the window. A gh that is not there is
not installed for a look. Not taken: every commit of a pull request (gh reads them one request a pull request, or
too much at once).

## 118. A panel shows what runs for a project: its programs and containers, read only (2026-12-17)

A project's menu, "What's running…", opens a panel over the window. It lists the previews Meitapo started, the user's own
programs that listen on a port and live in the project's folder, and the project's docker and podman containers; the
chosen one shows its address (opened in the system's browser) and, for a container and a preview, its output. Nothing
here starts or stops anything: that is the next step, and it will be the user's press.

A program is found by what listens (the system's table of sockets), then by where it lives: its working folder, its
executable, or an absolute path in its command is inside the project. A container belongs to the project when a compose
file in the folder started it (its label) or it mounts a folder of the project. A container's output is read only for
one the project's own list holds, by an id of 64 hex digits, so no word that came from outside reaches the engine.

Secrets: a process's environment is never read, and a container's is left out by the question itself: the engine is asked
for named fields (a template), not for the whole record. The template takes `.State` whole and reads the health in
Python: a real docker fails a template that names `.State.Health` for a container with no health check, which no scripted
test showed. A command line is shown to the user as it is, with the project's paths short and the home as `~`; nothing
here goes to the model.

Not taken: a panel of everything the machine runs (a `ps` that has nothing to do with the project); a request to each
port to tell a web page from a database (it sends bytes to a service nobody asked about: "Open" is offered for every
port, and the user knows what it is); the engine's whole record read in Python (the environment, with its passwords,
would pass through Meitapo). Meitapo's own processes are left out of the programs: a preview is listed as a preview.
A program that listens nowhere (a worker) is not found; a program the user started is shown without output, since Meitapo
does not see what it prints, and says so.

The list is read when the panel opens, every five seconds while it is on screen, and when the window is focused; the
output of the one chosen every three seconds while it runs, once when it is over. A closed panel reads nothing.

Next: stop and start by the user's press; the model explaining a log on request. A log can hold a secret under any name,
so what is given to the model will be only on a press and with the obvious ones (tokens, passwords, addresses with a
login) masked, and the risk that is left said, as in decision 116.

## 119. The values of a project's secret files never reach the model; a command and a trial see their sample (2026-12-17)

The model's file tools read a project's `.env`, its keys and logins: `Policy.locate` guarded only the places in the
home folder (`~/.ssh`), and a sandboxed command saw the project whole. Found by reading, and by a run on a test folder.
The owner's rule: whatever the model is given is protected; the model works in a sandbox with values that are no one's,
and the real ones are asked about only when the work goes to production (not built yet).

One rule, by the file's name, narrower than decision 116's (`secretfiles.holds_values`: source and documents named like
a secret, `credentials.py`, `secrets.go`, are code, not values). Its gates:
- the tools: `read_file`, `search_files` (a file named is refused, never "no matches"), `edit_file` and `write_file`
  (a model that does not know a value writes it no better; an edit's error text shows the file, so the edit is
  refused too, `.envrc` included). `list_dir` and `find_files` still show the name and size: the model may know the
  file is there. The refusal says the fact and the next step: the sample beside it (`.env.example`) is read and written
  instead, or the user is asked which values are needed. A link to such a file is the file (judged resolved);
- a command in the sandbox (Linux, bubblewrap): each such file in the folders it may write is bound over by its
  sample, or by an empty file, read only. `cat .env` shows the sample; a copy of it, or a link, does too; the real
  file is not changed. A file a command makes is masked at the next command;
- a trial run: the copy of the project holds the sample under the file's name (nothing when there is none), and no link
  to a secret file: the same on every system;
- the guided steps' file reader (`chat._read_text`) returns nothing for one;
- a preview's command runs in that sandbox too, so it runs with the sample: the preview sheet says it in one line before
  the start and while it runs (`.env → .env.example`), since a project with a real database will not find it. With no
  sandbox the program reads the file itself and no line says otherwise.

Not taken: asking the user to allow a read (the owner's rule is that the real values are asked about at production,
not while the model works); reading the content for secrets (it misses what it does not know; decision 116); a copy
of the whole project for every task (a later step, with a promotion the user reviews).

Left open, and said: a secret in a file with a neutral name (`config.json`); a command on macOS and Windows has no
sandbox, so it can still read the file; what a program prints, a log, a preview's output, an MCP server's answer, a web page: masking of the
obvious secrets before any of these goes to the model is the next step.

## 120. Every request to the model has its obvious secrets hidden, and is noted (2026-12-17)

Decision 119 keeps a project's secret files from the model. A secret still reaches it in other ways: in a file under a
neutral name, in a program's output, in a diff, in a log, in what the user pasted. The owner's rule: whatever the
model is given is protected, and the user can see what was.

One gate, `tomodel.Gate.outgoing`, in front of every request to the model (a step of a task, a narrow question, the
explanation of a commit, the name of a chat). A test lists the places that name the model's address and requires each
to use it. It hides the obvious secrets in the text of every message (`redact.hide`): private keys; tokens of a make
with a recognisable shape (GitHub, GitLab, Slack, Stripe, OpenAI/Anthropic, Google, AWS, npm, a JWT, an
`Authorization:` header); a password in an address (`postgres://app:pw@host`); a value set to a name that says it is a
secret (`DB_PASSWORD=...`, `"token": "..."`, `--password x`); and the values the app itself knows are secrets (the search
key, the Jira token, the MCP servers' and this process's secret-named environment, and the secret-named values in the
`.env` files of the user's projects, read by the app: `tomodel.ProjectSecrets`, searched again every five seconds, a file
read again only when it changed, nothing kept beyond the process). The model sees `[hidden: token]`.
A placeholder, a value that is a call or a lookup, a type and a path to a file stay (`change-me`, `${TOKEN}`,
`password = get_password()`, `token: string`). The user's own words are hidden too: one rule, and what the user pastes
is where a secret most often is; the price is that a value typed on purpose reaches the model as `[hidden: ...]`.

What it must not break:
- The prompt cache. A text is hidden the same way each time (and hiding a hidden text changes nothing), so the history
  is the same text at every step.
- The files. A stand-in is never written: `write_file` and `edit_file` refuse a `[hidden: ...]` in what they write (it
  would replace the secret with its name when a model rewrites a file it read), and in `old_text` (it cannot match),
  each with the next step.
- The chat. The request is a copy; the chat keeps what was said.

The note, `sent.jsonl` in the data folder (two files of 2 MB at most; never read by the model, being Meitapo's own data):
when, what for, the chat, how many messages and characters, and how many secrets of which kind were hidden; and each
refusal of a project's secret file, by the name the model gave. No secret and no text. "What went to the model", opened
from the palette and the access settings, shows it: the notes where something was hidden or kept back, or all of them.
Writing it is best effort and comes after the hiding. The count is per request, so a secret that stays in the history
is counted at every step.

Not taken: hiding the answers of the web and of MCP servers separately (they come back as tool results, which pass
the gate); hiding what the model sends out (a search query, an MCP call: each is approved by the user, whose card shows
it); keeping the text of every request (the chat has it, and a second copy would be a second place for a secret).

Left open, and said on the panel: a secret that looks like nothing (a password in a sentence, a key in `config.json`)
and is in no `.env` of a project; a log's masking before the model explains it will come with that feature.

## 121. CI on GitHub Actions: the laptop's checks, on every push, on a clean checkout (2026-12-17)

The owner cannot review 200 commits and a run of the whole suite costs minutes at every hand-off. `ci.yml` runs on every
push what CLAUDE.md lists as the checks: ruff, mypy, the tests, the interface's type check and build. The agent then reads
the result (`gh run view --log-failed`) instead of running it again; the owner sees a green or red mark on a branch.

- Python 3.11 and 3.14: the oldest `pyproject.toml` allows and the one the project is built on. 3.11 was not run
  locally (only 3.14 is installed here): its first run may show what the claim hides.
- Bubblewrap installed and Ubuntu's restriction on user namespaces lifted, so the sandbox tests run instead of being
  skipped; if the runner still refuses, they skip as on any machine without it.
- The same steps were run on a fresh clone of the committed files (no built interface, which git ignores): they pass.
- The actions are pinned by commit, each at a release at least two weeks old (the rule for npm packages, applied here:
  a tag can be moved, a commit cannot). Permissions: read the contents only; no secrets; no `pull_request_target`.
- macOS and Windows are a workflow pressed by hand (`portability.yml`), not part of every push: they cost several times
  the minutes, and the project does not claim them. Its failures are the list of what to make portable.

Not taken: the UI checks in CI (they need a window; a virtual display and WebKitGTK in a runner would be its own piece
of work); mutation testing on every push (too slow; it will run on a schedule when it exists).

Nothing has run on GitHub yet: the branch has not been pushed. The first push will show what the clean runner finds.

## 122. The layers of the core are a test (2026-12-17)

The owner wants the structure read in order, from the machine's core up to the window, and wants a change in one layer
unable to reach into a distant one without anyone noticing. `tests/test_layers.py` reads every import of the source (lazy
ones too), gives each part of the core a layer, and fails when a lower layer imports a higher one, when a new part has no
layer, when anything but `cli` imports the command line, and when anything but `app/desktop.py` imports the native
window. Two breaks that exist today (`review.service` takes the app's event bus; `agent.issue_draft` takes the sizes of an
issue from `github.cli`) are named in the test: it fails for a third, and for a line that stays after its break is fixed.

Not taken: a tool such as import-linter (one more dependency for what thirty lines of `ast` do, and its configuration
would live apart from the reason); layers inside `app/` (the chats' 4,000 lines are the next thing to split, and their
boundaries will be set by that work, not guessed first).

## 123. A file the system runs at login is asked about, even where the whole home is "auto" (2026-12-17)

`CODE_RUNNERS` covered what git and CI run. Nothing covered what the user's own session runs: `~/.bashrc`, `~/.profile`,
`~/.zshrc`, the autostart folder, user services, `~/.local/bin`, `~/.gitconfig` (its aliases and `core.fsmonitor` run
commands). A folder the user set to "auto" is often the whole home, so a model that was handed a prompt in a file could
plant a line there and have it run with the user's rights at every login, with no card. `LOGIN_RUNS` (names in a row from the
home folder, a folder covers all inside) is the second list `Policy.runs_code` reads; a change there is asked about like a CI
workflow (risk `runs_code`, its card says "a login"). Commands needed no change: the sandbox keeps the home folder read-only
(only the work folders and `~/.cache` are writable), and an unsandboxed command is approved on its card as before.

This is the first slice of the registry of critical paths the owner asked for (secret / system, read-only to the model /
critical in a project). The three lists exist today in three places (`SECRET_PLACES`, `LOGIN_RUNS` and `CODE_RUNNERS`, and
`PROTECTED_PARTS`); the next slices are one table with a class for each entry, a per-OS part, and the user's own additions,
confirmed in the interface (the model may propose one, never add it). The explanation of why an entry is there is shown
to the user on the card.

Not taken: asking for every dot-file in the home folder (a model that edits `~/.config/app/settings.json` is a normal
case, and a card that appears every time is a card nobody reads); a list that grows by itself from what the model proposes
(a file that runs code is exactly what a prompted model would call harmless).

## 124. The user can start, stop and restart what runs for a project, by a press and after a line that says what will happen (2026-12-17)

Decision 118 listed what runs and left the buttons for later. A container of the project's list has Stop and Restart
(Start when it is over); a program of that list has Stop. A press opens one line in the panel that says what will happen
in words ("the engine will stop the container X: it asks it to end first, and after ten seconds stops it by force"; "Meitapo
will ask the program X to end; what it did not save may be lost, and it is never stopped by force"), with the button and
"Never mind"; Escape answers that line before it closes the panel. The model has no tool that reaches these routes, and
the panel says so.

How it is kept safe: the core does not trust what the window says it saw. Each press reads the project's list again and acts
only on what is in it now: a container by its 64-digit id (the engine is given `start`, `stop` or `restart` and the id, in
a list, with no shell, and no other word ever); a program by its number and the time it started, so a number the system gave
to another process since the list was drawn is not touched (checked again right before the signal). Meitapo's own
processes are not in the list, so they cannot be stopped from it (a preview has its own Stop). A program is asked to end
(SIGTERM; the system's terminate on Windows) and given five seconds: if it does not end, that is said and it is left. A
force is not offered here: a process that ignores the polite request is the user's to kill where they started it, and a
button that kills what the user could not see being stopped is a second decision of its own.

Not taken: Start for a program (what is shown is a command line read from the system's table, not something to run again:
what it needed, its environment and its folder, is not known, and the preview and the trial runs are where Meitapo starts a
program); "stop all"; compose-level actions (`compose up/down`: they change containers the user did not pick); stopping by
a name or a pattern (a number and a start time say which).

Next: the model explaining a log, only after a press, with the obvious secrets masked by the gate and what will go shown
before it goes (decision 120).

## 125. The model explains an output only on a press, after the user has seen exactly what goes (2026-12-17)

In the "What's running" panel a container's output and a preview's output have a button, "Explain the output…". The press
does not send anything: it asks the core to prepare the text, and the panel shows it: how many characters go, whether only
the end of the output (the beginning does not fit the model's context), what was hidden and how many (passwords x1), one
sentence on what is left (only the obvious is hidden: a secret under any other name may stay), and the text itself, whole,
under "Show exactly what goes". Only a second press ("Send to the model") sends it. The words come as they are written, with
Stop, in the same way as the explanation of a commit (decision 120's gate, `explanation` events, `explanations/{what}/stop`), and
are not kept: an output moves on, so what was said of it is not a record.

What goes is what was shown. The window gives back the text it was shown; the core hides it once more (the gate is
idempotent) and cuts it to the room again if the server finds the request too long, so a window that sent something
else still sends nothing unhidden. The text is hidden before it is cut, so the first line of a key that begins in the part
cut off does not leave its body behind. The note in the ledger (`purpose: "log"`) counts what is hidden in the part that
went, by counting the stand-ins left in it (`redact.count_hidden`).

The output is data: it is in the user's message and never in the instruction, and the instruction says that sentences in it that
look like orders are not followed. The model has no tools in this request, so the most a hostile line in a log can do is make the
explanation wrong; the panel says whose words they are.

Not taken: sending the output as it is on one press (the owner's rule: what goes to the model is seen first, and a log can hold a
secret under any name); a checkbox to "not ask again" (each press is a decision about a different text); explaining a program
started outside Meitapo (its output is not seen); keeping the explanations (they would age the moment the container prints
a line); a separate model call for a "summary of everything" over several containers (one at a time: the small model's room).

## 126. `app/chat.py` is a package: the class stays, its groups of methods are modules (2026-12-17)

`chat.py` had grown to 4,369 lines: one class of 141 methods, the notes and limits of the loop, the values of a chat, the
helpers. Nobody could read it in order, and a change in one part meant scrolling past the others. It is now the package
`app/chat/`, split with no change of behaviour (the whole suite, unchanged but for the names the tests patch, is the
check): `service.py` holds `ChatService` (the chats, the queue, naming); `models.py` the values; `notes.py` what the app says to
the model and the limits; `shaping.py` the history sent to the model; `calls.py` tool calls written as text; `support.py`
small helpers; and the loop's pieces, each a group of methods: `turn`, `steps`, `stream`, `checks`, `execution`, `review`,
`access`, `projects`. The largest module is `service.py` (about 700 lines); the others stay under 510.

How: a group's methods became functions in its module whose first parameter is `self: ChatService`, and the class takes
them back by name (`_turn = turn._turn`, a staticmethod where it was one). So `ChatService._record_change` and every
`self._x()` call are as before, mypy checks each function against the whole class, and a test that patches a method on the
class still works. The names the rest of the code imports from `meitapo.app.chat` are re-exported by its `__init__`.

Not taken: mixin classes (mypy cannot see a method that another mixin defines, so each would declare the others' methods
again); a second class per group that holds a reference to the service (the groups share almost all of the state: the
split would be a pretence); splitting by size alone (a module per 500 lines, whatever it holds). What a test patched in the
old module is now patched where it is read (`turn.MAX_STEPS`, `execution.run_command`): the constant is bound in each
module that imports it.

Next, if it is wanted: the groups still share one object, so the next cut is on state (what is the queue's, what is a
task's), which is a change of behaviour and gets its own decision.

## 128. What a repair is told as facts: settings, what pip left out, the edit around a masked secret, what `git add` would commit (2026-12-17)

The owner's DeskFlow chat (Qwen3.5 9B, `~/Документи/test2`) and three bounded runs on a copy of it (`.cache/meitapo-eval-deskflow`)
showed a model that diagnosed from the traceback and nothing else. Each fix below is a general path (no framework code), and
each states a fact and the next step; none says "try again".

- **The settings the failing code reads.** `facts.settings`: the env reads in the files the failure names (`os.getenv`,
  `os.environ[...]`, `process.env.X`), with the values of the project's sample (`.env.example`, `secretfiles.sample_for`),
  never the real `.env`. The traps in the run were `DATABASE_URL=postgresql://` meeting an async engine and a value the
  model could not know; both are in the sample, and the model never saw them.
- **A fix does not throw a file away.** A guided fix that replaces a file of `SHRINK_FROM` lines or more with less than half
  of it is refused once, with what would be lost (the model had rewritten a 36-line `requirements.txt` as 9 unpinned lines).
- **pip does not record what it installs.** The python recipe says `records = false`; a guided install is written into the
  requirements file, and the result of a model's own `pip install` names what the file lacks (`toolchains.unrecorded`): a
  container's build installs from that file.
- **A repair that only changed the environment is checked again**, though no code file changed (`ran` in `_verify`).
- **A line that holds a masked secret can be edited around it.** The `[hidden: ...]` stand-in is still never written, but
  the refusal now names the edit that works: the text before the stand-in, in `old_text` and `new_text`. "Leave the line
  alone" was a refusal the model could not act on; it never changed `DATABASE_URL`.
- **`git add` is not run when it would commit what must stay out** (`agent/staging.py`): a file that holds secret values,
  caches (`__pycache__`, `.venv`, `node_modules`, `*.pyc`) when no `.gitignore` names them. It reads the repository through
  `gitread` (nothing it names is run), covers `-A`, `--all`, `.` and named files and folders, follows `cd` and `-C`, and
  tells the model which files and that a `.gitignore` names them. Only the model's own commands; the app's are not held.
- **The code's default and the sample.** The settings fact also names the default the code falls back to
  (`getenv("X", "default")`, `process.env.X || "default"`) when it differs from the sample's value, and says the
  sample is what a check runs with: a change goes in the sample, and the answer says which line the user changes in
  their real file. The diagnosis is shown the sample among its files (`_with_sample`), second.
- **A write the sandbox refused is explained** (`READ_ONLY` in `notes.py`): only a command that ran in the sandbox, only
  on `read-only file system`. `docker build` failed there for ten steps (buildx keeps a file under `~/.docker`).
- **A server the model started is stopped when it is quiet.** `run_command` ends everything it started, so a server that
  printed where it listens (`serving.announces_server`) and nothing for `SETTLE_AFTER` (6 s) has nothing to wait for. It
  waited the whole 120 s five times in two runs: 6 of 8.7 minutes. The result says a request to it must be made by the
  same command. The app's own commands are never cut short.

Not taken: a list of known frameworks' traps (it never covers the next one); a refusal of `git add -A` as such (it is the
usual way to commit, and with a `.gitignore` it is right); asking the user about each file (the model can fix it by itself
with one more file); reading the real `.env` for its values (decision 119).

## 131. A diagnosis that gave nothing is asked again; a stopped server's note shows the request (2026-12-17)

Two things in a real run of the DeskFlow templates (Qwen3.5 9B, a page that answered 500) cost the whole task.

- **The check ended on an answer that was none.** The diagnosis answered `{"cause": "", "action": "give_up"}`: no reason,
  for a failure in the project's own template. Of 81 diagnoses saved from real runs, 6 were such answers (Qwen3 1.7B three,
  Qwen3.5 9B two, Gemma 4 12B one) and 4 were an `edit_file` that could not be applied (Qwen3 1.7B three, Qwen3.5 9B one).
  Each ended the check at once and handed the work to the model's own loop, which here invented Flask calls for seventeen
  steps. A `give_up` with no cause says nothing about whether the
  failure can be fixed from here, so it is asked again once, as a refused fix is, with the fact among the attempts. The
  same for an edit that cannot be applied. A `give_up` with its cause is the model's judgement and ends the check as before.
  The cost of a wrong guess is one more diagnosis call.
- **The note about a stopped server did not show how.** It said a request to the server must be made by the same command;
  the model never wrote one. The note now shows the command with the request after it (`... & sleep 5; curl -s -i
  http://127.0.0.1:PORT/; kill $!`), with the port the server printed. Only for one plain command: a command with a pipe or
  a list of its own gets no example.

Not taken: a tool that runs the app's check for the model. It would end the model's guessing at how to see its change, but it
reverses decision 106 ("there is no tool for the check") and puts one more tool in every request. It is a question for the
owner, not a part of this change.

## 132. The diagnosis's steps are finished by the app: edits around secrets, installs recorded, installs not counted (2026-12-17)

A fresh copy of the DeskFlow project (Qwen3.5 9B, a page that answered 500) showed what the app's own diagnosis loop
left undone. The true cause, `postgresql://` for an async engine, was named in the fourth round, the last, and could not
be applied.

- **An edit that names a masked secret is made for the model.** It was shown `postgresql://deskflow:[hidden: password]@...`
  and wrote the stand-in into `old` and `new`; the file holds the secret, so the text was not found. The model's own edit
  tool refuses this and says what to write instead (decision 120); the app's diagnosis has no second turn to be told in.
  `apply_edit` now replaces the text before the first stand-in when what follows it is the same in both: the secret stays in
  the file, never reaches the model, and the stand-in is never written. A stand-in on one side only, or a changed tail,
  is not applied.
- **A package the diagnosis installs is written into the manifest**, as the app's own installs already were (decision 128).
  The three installs of that run (email-validator, jinja2, psycopg2-binary) were in no file, so a build would have started an
  app without them. An extra counts as a package of its own: `pydantic>=2.9` does not list `pydantic[email]`.
- **A package the manifest sets aside is not installed by the diagnosis.** The file said `# psycopg2-binary must NOT be
  installed`; recording installs wrote the package in under that line. A package no line lists but a comment names
  (`toolchains.set_aside`) is not installed; the next answer is told the line. The model's own commands are not held: the
  user approves those.
- **An install gives its round back**, up to `MAX_INSTALL_ROUNDS` (6). Three of the four rounds went on installing what the
  project lacked, one package at a time. An install is cheap, changes nothing but the environment, and a project lacks few
  packages; the same failure twice still ends the check (`same_failure`), and a seventh install counts as a round.

Not taken: raising `FIX_ROUNDS` (a constant tuned on a laptop, and it would lengthen every unsolvable failure, not only
installs); asking the model to name all missing packages at once (one action per answer keeps its output checkable).

## 133. A repair is checked again after any file it changed (2026-12-17)

A page answered 500, and after the app's check handed it over the model made one edit, in a Jinja template (`base.html`). It
then failed to start the server itself (`run_command` cannot leave one running), was stopped as stuck, and the app never ran
its own check on the page: `_verify` runs for files of a programming language and for manifests, and a template is neither.
The edit fixed one of several faults in that file, so the check would have failed and named the next one; instead nobody
learned what the edit had done. The same holds for a compose file, a SQL file, a stylesheet.

In a repair (a failing check is known) any file changed under the check's folder is now a reason to run that check
again; `ran` (a command that changed the environment) already was. A task that is not a repair keeps the language rule:
it has no check to run on a template, and guessing one from an HTML file would turn a page's text into a build.

Not taken: adding `.html`, `.yml`, `.sql` to `CODE_SUFFIXES` (it also feeds the review, which reads code, and the
outline of names the model is shown).

## 134. A check that passes before anything was changed does not end a repair (2026-12-17)

Asked why two containers do not start, Qwen3.5 9B named `docker compose ps` as the command that shows the problem. It lists
nothing and exits 0. The app read that as "the check passes", asked for the last words, got none, and the task was over in
18 seconds with nothing looked at. An earlier run ended the same way when the trial passed a server that had died.

- **The report goes to the model.** When the command a repair starts with passes and nothing was changed, a note names the
  command and says that it does not show the problem (`NOT_SHOWN`, kind `not_shown`), and the model's own loop takes the
  request. A fix of a preview already worked so (decision 106). A check the user did not allow still ends in words.
- **The last words after the app's own repair are never blank**: asked once more, then marked, as at the end of the
  model's loop. Both ends now use one function (`_in_words`).

The cost: a repair of something that is not broken takes a few steps of the model instead of ending at once.

Not taken: a list of commands that prove nothing (`ps`, `status`, `--version`): it never covers the next one, and whether
the command failed is a fact the app has.

## 135. A check says what it saw: commands of a container engine run in place, and a program at work is waited for (2026-12-17)

Two false results of the trial run, found in a run of the DeskFlow containers (Qwen3.5 9B).

- **A container engine works outside the copy.** The trial starts a program in a temporary copy of the project, so that what
  it writes does not touch the user's files. `docker compose up` hands the work to a service, and the copy has the
  project's name: tried on a project whose container was running, the trial replaced that container with one mounted on the
  copy, which is then deleted. A command whose work is done by a service (`trial.works_outside`: docker, podman,
  kubectl, systemctl, terraform and their like) now runs in the project's folder through `run_command`, with the same
  approval, the guard's risks and a command's time limit.
- **Still running after 20 s was a pass.** A test suite of 24 s that ends in a failure "passed", and so did a build that had
  not finished. A program that is at work when its time is up (it printed, or used a fifth of a processor core, it or
  anything it started: `serving.Work`) is waited for, up to 120 s, as a command is. One that only waits (for input, a file to
  change) is stopped at 20 s as before. The same for a server that still compiles before it opens its port.
- **No end is neither a pass nor a failure.** A check cut off at its limit is `unfinished`: the app says nothing about how
  it ended, gives no "run it yourself" note, and in a repair the model takes the request, told that the check did not end.

The cost: a program that never stops working (a clock that prints each second) is watched for 120 s instead of 20.
A task the user stops ends its trial within a few seconds.

Not covered: a script or a make target that calls the engine inside (`make up`) is still tried in a copy. The words of the
command do not show it.

Not taken: a longer limit for every program (each watcher and each prompt would cost two minutes); hiding the engine's socket from
the trial (the check would fail with "cannot connect to the daemon", and the model would go and repair that).

## 136. What a command's containers came to is part of its result (2026-12-17)

`docker compose up -d --build` said "Started" for the four containers of DeskFlow and exited 0. Two were dead a second
later: the worker's command was wrong and the app failed on an import. Qwen3.5 9B looked with `docker compose ps`, which
leaves out the containers that ended, asked it three times and was stopped. Nothing in what it was shown said that
two had fallen, or why.

- **The app looks, for a few seconds, after a command of an engine ended with 0** (`running.Watcher.after_start`, 8 s): the
  project's containers that started since the command began. The result then says which run, which ended with 0 (a job), and
  which fell, with the end of their output. A container its restart policy starts again and again has fallen. When one
  fell, the step is a failure, for the model's own command and for a repair's check alike.
- **A command that started none costs one look** (under 0.1 s): `docker compose ps` and `logs` are not waited for.
- **The last line names each that fell with the last thing it said.** A repair tells the same failure from the next one by that
  line, so mending one container of two counts as progress.
- **The diagnosis of such a failure is shown the files that describe containers first** (the compose file, the
  Dockerfile). It was shown program files only, and the line to change was in none of them.

- **What the computer does to the containers is told as a fact.** With all of this in front of it the model still spent eight
  steps on the Dockerfile: the containers said "permission denied: /app" and "no module named 'app'". On Fedora SELinux
  keeps a container, root too, from reading a folder of the user's home that is mounted in it, and no file of the
  project shows that. The app reads it (the container is confined, the folder has a label of the home, SELinux enforces:
  `Container.kept_out`) and names the mount and the form that is readable (`.:/app:z`), which other systems ignore.
  Where any of the three is not known, nothing is claimed.

Reading the output of the project's own containers after a command the user allowed is the same as reading what the command
printed: no separate question is asked. It is on the command's card, and the values of secret files are hidden in it
as in any result.

Not covered: a container that falls after more than 8 s, and one started by a script or a make target (as in decision 135).

Not taken: telling the model to run `ps -a` and `logs` (an instruction it may follow, where a fact is at hand); waiting for health
checks (half a minute and more each, and many images have none).

## 137. After a command any look is new; a repeat is told once before the tools close (2026-12-17)

In the same DeskFlow run the model asked `docker compose ps` three times. The second and third were refused ("nothing it reads
has changed since, so it would give the same"), the tools were closed, and its first thought after that was the right next
step: "two services are missing, I should read the logs". It could not take it any more, and the task ended with no words.

- **A command may change what any other call looks at.** `git status`, `git add`, `git status`: the second look was refused and
  the model was given the result from before the `git add`. The rule knew only files changed through the app's own tools. After
  a command only that very command counts as a repeat, as after an MCP call already.
- **The same result is a repeat, whatever ran between.** Otherwise two commands in turn would never end. A call made again
  that gives what it gave before, times aside ("5 seconds ago", "in 0.12 s"), counts towards `MAX_REPEATS`; a change of the
  code starts the count anew.
- **Told once, with the tools open.** At `MAX_REPEATS` the model is told that the steps gave nothing new and to make another one
  (`repeated`). The next repeat closes the tools, as before. The cost is one more step for a model that only goes round.
- **The refusal claims only what is known**: no step since changed what the call looks at. What changes by itself (a
  container, a server) the app does not know.

Not taken: running an immediate repeat again (the user would be asked to allow the same command, and a test suite would run
twice, for a result that is nearly always the same); a list of commands that look at living things.

## 138. An edit may hold a hidden value's stand-in; the app puts the secret back (2026-12-17)

The model is shown `postgresql://app:[hidden: password]@db` where the file has a password (decision 120), and copies that
line into an edit. The edit was refused, with the advice to name only the text next to the stand-in. In 32 saved chats with
Qwen3.5 9B 14 writes were refused so; in 9 of them the edit left the stand-in exactly where it was. They were right, and
only our own protection stood in the way. In one DeskFlow run two such refusals in a row, and the failure after them, ended the
task as stuck.

- **The edit is applied with the file's own secrets in their places** (`redact.put_back`). The app hides the file's text the way
  the model saw it, finds `old_text` there, and takes from the file what was hidden at each stand-in. `old_text` and
  `new_text` must hold the same stand-ins in the same order, and `old_text` must be there exactly once.
- **Two secrets are never mixed up.** All passwords have the same stand-in, so its order alone does not say which is which:
  with two lines that changed places the passwords would have changed places too, silently. An edit may hold several
  secrets when it changes the lines of one of them only, and no two lines with different secrets read the same. The same secret
  in several places (one database, two services) is no obstacle.
- **Everything else is refused, with what to write**: a stand-in left out or put in (the secret would be lost, or its name
  written in its place), a line that is there twice, a line the file does not have.
- The app's own diagnosis uses the same function; changing only the text before the stand-in (decision 132) stays for
  lines copied inexactly.

What decision 120 protects holds: the model never sees the value, the stand-in is never written into a file, and the user
sees the real change and approves it. A whole file written with stand-ins is still refused: what moved where is not known.

Not taken: not hiding placeholder-like passwords (`deskflow:deskflow`); the owner left that as it is until it is a problem for
a user, and with this it is none for an edit.

## 139. A container that runs but does not answer is not said to run (2026-12-17)

After decision 136 the result of `docker compose up -d` told Qwen3.5 9B "Running: app, postgres, redis", and it worked on the
fourth container for four minutes. The app had died on an import a second after its start. `uvicorn --reload` is two
processes: the one that waits for a change of the code lives on, and a container lives as long as its first process. Nodemon,
Flask's reloader and a shell script that starts a server do the same. Our own note said more than was known.

- **A container that publishes ports is asked whether anything answers there** (`running._nobody_answers`). The app opens a
  connection on this computer and sends nothing. When nobody listens inside, the engine's proxy drops it within
  milliseconds, or it is refused; a server keeps it open or speaks first. One answering port of several is enough. No port,
  or no clear answer: nothing is claimed.
- **One that is still starting is waited for**: while it goes on writing what it does, up to 60 s. It is reported after 8 s
  without a word.
- **The result says that it runs, that nothing in it answers on its port, and the end of its output**, and the step is a failure,
  also in a repair's check. One that wrote nothing at all (`sleep infinity`, a container to work in) is reported the same way and
  is no failure.

Not covered: a server that dies after it opened its port while its parent holds it, and one that answers with errors (the
request of a check shows that); a container without published ports.

Not taken: looking for error words in the output of every container (each framework writes its own, and a healthy server
logs errors too); the image's health check (many have none, and the one of DeskFlow was itself broken).

The same run put `:z` (decision 136) on a volume that has no folder of the computer (`/app/.venv:z`), which the engine refuses,
then took it off both. The note now says that such a line stays as it is.

## 140. Failures in a row are told once before the tools close (2026-12-17)

Two DeskFlow runs in a row with Qwen3.5 9B ended at three failed steps. In one they were two writes to `.env` and an edit our
own protection refused (decision 138). In the other they were a `docker compose up` that did its work and showed the next
error, and two edits whose `old_text` had a line missing. Its first thought with the tools closed was the step that works ("write
the whole file"), and its report then said that the line was in the file.

- **At `MAX_FAILURES` the model is told that the steps failed and to make a different one, with its tools open** (`failures`), as
  for repeats (decision 137). The next failure closes the tools.
- **A step that worked arms it again**, as it already starts the count anew. A model that fails every step gets one more than
  before.

Not taken: a higher limit (the model is not told, and goes on the same way for longer); not counting a command that ran and
failed (a small model tries one wrong command after another, each with a new error).

## 141. A look at the containers says which services do not work (2026-12-17)

`docker compose ps` lists what runs. A service that ended or was never started is not in the list, and one whose program died
under a reloader is "Up". In three DeskFlow runs in a row (Qwen3.5 9B) it was the app's own last check, and it passed each
time: twice with the worker dead and nothing answering in the app, once on an empty list. No report said that the app was down.

- **The result of a look names what does not work** (`docker|podman|nerdctl [compose] ps`, `container ls`, `docker-compose ps`):
  each service that ended with an error, starts again and again, was never started, or answers on none of its ports, how long
  ago it ended, and the end of its output. When all work nothing is added. `running.asks` reads the words of the command;
  a script that the line only writes to a file is not read as a command.
- **An empty list says that no service has a container**, and the command that makes them. Only when compose itself was asked,
  nothing is under its header, and no engine has a container of these services.
- **`up` that starts nothing is told the same.** Everything runs already, the command exits 0, and the app in it may be dead.
  "It started no container" is said too: a build that failed before a `| tail` looks the same.
- **Only the project's own services count**: of a compose file in the command's folder, above it or below it (below the
  user's home itself there are many projects, so not there), as the file is now. A container of `compose run` and one left of a
  service that was renamed are not told about, and neither is one of a plain `docker run`. A command that names services
  is told about those.
- **Old words are said to be old.** A container that fell before the last change of a file has not run with it, and its output
  would read as "the fix did not help". The result names the file and the command that starts that service with the
  change (`up -d --build --force-recreate worker`), which works whatever was changed.
- **For the model a look that shows a fault is no failed step**: it gave what it was asked for, and three of them in a row would
  close the tools. **For the app's check it is a failure**, and the fault goes to the model at once (`services`), with no
  diagnosis of the app's own: the list shows containers as they were started, so after a fix in a file it would say that
  the same failure came back.
- **Another task is not sent to repair the containers.** In a chat that asks for a repair every service that does not work counts,
  and so does an empty list. Elsewhere only one that fell since the chat began: a service that died last week is said in the
  check's output and fails nothing.

The output of the project's own containers is given after a command that did not print it. It is read only, on the command's card, and
the values of secret files are hidden in it, as in decision 136.

Not covered: a service that has no container while others of the file have one, and containers of `docker run`.

Not taken: running `ps -a` in place of `ps` (the command on the card is the one the user allowed, and the list says neither why
nor that nothing answers); the app starting the services by itself to check a fix (it changes what runs on the user's computer;
the model does it with a command the user allows).

## 142. The end of an output keeps the project's own lines, and a container's failure says what it was given (2026-12-17)

An output is cut to its end, where errors are: 4000 characters of a command, 3000 of a trial and in a diagnosis, 2000 for
the containers that fell. A trace ends inside a library, and the project's own call stands above it. In two DeskFlow runs
(Qwen3.5 9B) 6 of the 9 outputs of the app's container that the model was given named no file of the project. One was "No module
named 'psycopg2'": the model added the package, was told that an async driver is needed, took it out, and came round to it again.
The line of `app/database.py` that gave the library its address had been cut, and the address itself stood in docker-compose.yml.

- **One cut for every output** (`facts.end_of`). Half of the room is the end's. Then come the lines that name a line of the
  project's own files, the last ones first, with the code that a Python trace shows below them, and the end gets what is left. The marks
  Python draws under the code go first (a seventh of that log). What is left out is marked `[…]`. The same
  trace written again (a container that restarts) is kept once.
- **A file is the project's by the end of its path**: `/app/app/main.py` in a container is `app/main.py`. Not where a library or the
  language is installed (`site-packages`, `node_modules`, `/usr/lib`). A name alone, as a JVM writes it, counts when one code
  file of the project has it. The files to show in a diagnosis and the settings that the failing code reads are found the same
  way; a container's paths did not match before.
- **A container's failure says what the compose file gives it**: for each setting that the failing code reads, the value and its
  lines in the compose file, then the code's own default. The sample (`.env.example`) is told for what the compose file
  leaves out.
- **A package that a container lacks is not installed on the computer.** The app's exact fix did that, and then went on to
  diagnose pip. The diagnosis sees the manifest that the image installs, after the compose file and the Dockerfile.

Not covered: a compiler's first error when hundreds follow it, and a library kept inside the project (`vendor/`), which counts as
its own code.

Not taken: leaving the library's lines out (the last ones say what it wanted, here the file of the driver it chose); a larger
limit (each step pays for it on a weak computer, and a longer trace is cut again).

## 143. A container that does not work: what it ran is told, with the line that says so (2026-12-17)

In a DeskFlow run (Qwen3.5 9B) the worker ended seven times with word for word the same error. The model had written a Dockerfile for
it and changed the `CMD` there five times, while the container ran the `command:` of docker-compose.yml, which is used in
place of a `CMD`. It read its Dockerfile again, found it right, wrote that "this could be a caching issue", and built all
images anew (64 s).

- **The result says what the container ran**: its program and arguments, as the engine started it.
- **And which line of the compose file that is**, when the service's `command:` has the same words, with the fact that a
  `CMD` in a Dockerfile is not used then. When they differ nothing is claimed: the image's own command ran, or the file was
  changed since.
- **The window is not sent it.** Arguments may hold a password, and nothing there shows them. In what the model is sent the
  values of secret files and the known shapes are hidden, as in any result (decision 120).

Not covered: a command that the compose file fills in (`--port ${PORT}`): what ran is told, its line is not.

## 144. A command for a container that does not run: told why, with the one that works (2026-12-17)

In a DeskFlow run (Qwen3.5 9B) three of the four services worked after five minutes. The fourth had ended with "Try 'arq --help'
for help", and the model spent 13 of its 66 calls on `docker compose exec deskflow-worker arq --help` and its like. The whole
answer of compose is `service "deskflow-worker" is not running`. The last repeat closed the model's tools.

- **The result says why**: `exec` needs a container that runs, and this one ended with exit code 2 (or starts again and
  again, or was never started).
- **And which command does it**: `docker compose run --rm --no-deps worker arq --help`, with the words of the model's own
  command and its `-e`, `-u` and `-w`. It starts no other service and leaves no container behind. The app does not run it
  in place of the first one: the user approved what they saw.
- **The state comes from the engine's list, not from its words.** Compose says "is not running" of a service that runs too,
  when it is given the name of its container (`deskflow-app` for `app`). The result then says that it runs, and the command
  with the service's name.
- Only for the project's own containers. When the app cannot read the whole line (a `$HOME` in it), the command is left
  open (`<command>`): a wrong guess at its words would be another command.

Rejected: the same advice in every report on the services. Few of those reports need it, and the model pays for each.

## 145. A service whose health check fails does not work (2026-12-17)

At the end of a DeskFlow run (Qwen3.5 9B) `docker compose ps` showed `app ... (unhealthy)`. Meitapo's own line under it said
"Running: app", and the model reported that the app works. The health check in the Dockerfile calls `requests`, which the
image does not have. The window already marked that container as not well.

- **`unhealthy` is not at work**, like a container in which nothing answers (decision 139): a last check that lists the services
  does not pass with one, and the repair goes on.
- **The result gives what the check said** (`No module named 'requests'`), not the program's own output, which shows nothing
  wrong, and where a container has such a check from: `healthcheck:` in the compose file or `HEALTHCHECK` in the Dockerfile.
- **Only the engine's verdict counts.** While it is `starting` the check may fail because the program is not up yet, so nothing
  is said. Docker needs up to a minute and a half for a verdict with the settings of that project (a check every 30 s,
  three tries), and a command's result does not wait for it.

Not covered: a task that ends before the verdict. Its last check passes with the service still `starting`.
