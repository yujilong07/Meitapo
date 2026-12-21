# How a task runs

The models Meitapo runs range from 1.7B on a laptop CPU to large models on big GPUs.
Small ones, left to decide everything in a free tool loop, announce work and stop,
repeat themselves, ask the user what they could look up, or declare success without
trying. So the app leads builds and repairs, and checks what the model does; plain
questions are answered in words, as the model would answer them on its own.

## The loop (`app/chat/turn.py` `_turn`)

- **A step is a tool call or words** (`tool_choice: auto`, decision 18). Words are the
  answer, in one request. The control actions are `ask_user` and `build_project`
  (`agent/tools.py` `CONTROL_TOOLS`); a call to `answer` (no longer offered, still made
  by models) ends the task, its text being the answer.
- **A tool call written as text** (Hermes `<tool_call>`, Gemma 4 `<|tool_call>call:…`,
  bare JSON with a Meitapo tool's name, an HTML-like tag named after a Meitapo tool such
  as `<List_dir>` outside code, alone on its line unless closed; `_written_calls`) is made when it is the whole
  step; in words it is cut, keeping the text an answer or question carried, and so is a
  tool result the model imagines after it.
- **A call the user did not allow** returns `NOT_ALLOWED`: the fact, that asking again
  (nor getting the same another way) will not change it, and the next step (do what
  does not need it, then answer from what is known and say what could not be done). Without the next step a small model rambled instead of answering.
- **No progress is detected by the app**: a repeated call (it only counts while no file
  changed and no other command ran), a call that gives what it gave before, or `MAX_FAILURES` failures in a row.
  Each is told once with the tools open (`repeated`, `failures`; decisions 137, 140; of failures again after a step
  that worked). The next one ends the attempts: then the model may only answer or ask (`STUCK`, `STUCK_REASONS`). The note repeats the last failure, so
  the model reports what happened instead of inventing a result.
- **A repeated call is not run again**: the model gets the earlier result back
  (`REPEATED`), never a bare "already done". The first repeat lets the task go on (a
  model often looks at results again to pick another one); `MAX_REPEATS` ends it.
- **Last words that are empty** get one more chance in words (`words_only`), instead of
  a blank. Tools are closed by then, but models still try to call one: Qwen writes the
  call as text (cut by `_clean`), gpt-oss calls `answer` again in its own format and the
  server drops it, leaving only reasoning. The check is on the empty words, not on any
  one model's markup. The note says what the reply lacked, never that the tools are
  closed: Qwen3 1.7B told the user so, and again at the next message.
- **A step with no words and no call** (a call the server could not read is lost) is not
  the end of the work: it gets one `empty_step` push, with the tools open, and again
  after each step that did something. Only what comes empty after the work is over
  falls to `words_only`.
- **Last words that copy an earlier answer** (a sentence window of `COPIED_SENTENCE`
  characters, word for word) are cut and asked once more in the model's own words
  (`copied`); a small model with nothing new to say repeats an old answer's ending.
- **Words that loop** (the newest sentences already said in the same answer) are cut at
  the first repeat and marked `cut`; the last words are capped at `WORDS_MAX_TOKENS`,
  marked `cut` too. Never an answer that runs until the context ends.
- **Pushes** (`PUSHES`, `PUSH_LIMITS`): the model is sent back to work, a bounded
  number of times, when it asks before looking at what the request names, asks right
  after a failed step, calls a repair done without changing or running anything, or
  builds a project nobody described.
- **A task never stops silently.** It ends in a result, an honest report, or one
  precise question. Empty last words are marked `no_answer` so the UI never shows a blank.
- **A question in words is a question.** Final words with a question mark, and any
  final words in a chat that works on files (a project's, or one where tools ran), get
  one short structured request (`guided.read_reply`): if they wait for something only
  the user can give, they become the question (`kind: question`, with options), as an
  `ask_user` call would. A closing offer ("want me to show more?") stays an answer.
- **Announced work is not work.** Words that say the model goes on ("I am writing the
  services now. Continuing.") with no tool called have stopped the task: the model is
  sent back to make the step (`goes_on`), again after each step that did something,
  never twice in a row for nothing.
- **Told calls are not calls.** Words that name one tool again and again with no call
  made (`_narrating`) tell of calls and results that never happened: cut there, and the
  model is told so (`narrated`, once more after each piece of work).
- **A change of comments only is no work** (`codecheck.same_code`): its result says the
  code runs as before, and the same failing check is not run again as if it had changed.
- **Relative paths in a project's chat** are taken in the project's folder (`Policy.base`),
  not the home folder; in other chats, in the folder the task's request names
  (`Policy.start`, as a shell's current folder), without making it a project.
- **The task plan** (`agent/plan.py`, `update_plan`): for work with several parts the
  model keeps a checklist (pending / in_progress / done, one in progress), the whole list
  each time, as Claude Code's TodoWrite. The app reads it leniently (synonyms, a list sent
  as a string) and keeps it strictly; the plan is always the last update that went
  through, read from the chat itself, so it needs no state of its own. It survives:
  where the task is shortened the plan is said whole ("Your plan as it stood"), and a new
  request in a chat whose plan has open steps starts with it (`PLAN_CARRIED`, a note of
  kind `plan`), so "continue" goes on from the first open step. Words with steps open are
  a report on the way, not the end: the task goes on to them (`plan_open`, again after
  each piece of work since the last, no total limit; decision 53); a model that only re-plans gets its third update in a row refused with
  the plan's next step. The supervisor sees the plan: each step marked done is a claim.
- **Task-specific guidance** (`agent/workflows.py`): each request gets one compact note
  for direct answers, analysis, code changes, debugging or review. It is derived
  deterministically from the request and added to that user entry, so the system prompt
  and tool list stay stable for prompt-cache reuse. The routing is heuristic and needs
  eval coverage across model sizes before it can be treated as measured improvement.

## Who leads

- **New project** (decided by the words *and* the disk: a named folder of code means
  existing work, `_wants_build`): the guided build (`agent/guided.py`) plans the files,
  writes them one at a time, then checks the result (below). A file longer than one
  answer goes on where it was cut (`structured.ask_json(go_on=True)`): the model's
  context is the limit, or a loop (`agent/loops.py`).
- **Named folders and files** are opened by the app before the model's first step
  (`_look`, `MAX_LOOKS`). A project's own folder is shown as its map (`project_outline`:
  the code files and what each defines), not as its top level.
- **A file that exists is written whole only once read** (`UNREAD`, as Claude Code
  requires): read in this task or written by it, unchanged since; a checkpoint and a new
  task forget what was read. The refusal names the file's lines and definitions. A
  project's instructions shown whole in the prompt count as read.
- **A repair in a named folder** is app-led like a build (`_repair`): the model names
  the command that shows the problem (`guided.repro_command`), the app runs it and
  debugs it (`_guided_check`); the free loop only takes over what that cannot fix.
- **A fix asked from the preview** (decision 105) is such a repair with the command already
  known (`Task.check`): no question, whatever the request's words; setup is skipped when the
  project did start (`Task.ran`). A check that finds nothing, or passes without making a
  reported request (`Task.faults` against `TrialResult.requests`, the `unreached` note), leaves
  the report to the free loop; what that changes is checked with the same command. The answer to
  a question such a task asked is the same fix, with the same command (decision 106).
- **The app's own work ends as the model's does** (decision 72): a build or a repair
  that passes its check goes through the user's end hooks and the supervisor; what they
  find goes to the model's loop as a note.
- **Code changed inside a project** is checked before the final words (`_verify`). In a repair, whose failing check is
  known, a change to any file of the project (a template, a compose file) is checked too: only the first check of a new
  change needs the file to be a language's (decision 133).
- **A check the app cannot fix** (same failure again, a second refused fix, out of
  rounds) is handed back to the model's tool loop with the failure (`HANDOFF`,
  `MAX_HANDOFFS`). A server's failure comes without a command to run (`HANDOFF_SERVER`):
  `run_command` cannot leave a server running and refuses the `{port}` placeholder, so the
  model changes the code and answers, and the app starts it again (decision 106).
- **A fix is refused** when it changes nothing, changes the check that failed, or puts the
  files back as they were when the check failed (`reverts`).
- **A check that passes before anything was changed** shows nothing about the report: the model is told which command
  passed (`not_shown`) and takes the request with its tools (decision 134).
- **An answer with nothing to apply** (a `give_up` with no cause, an `edit_file` whose `old` lines the file does not
  have) is asked again once, with that fact among what was tried (`_unusable`); the second ends the check. A `give_up`
  with its cause is the model's judgement and ends it at once (decision 131).
- **The diagnosis's own steps are finished by the app** (decision 132): an edit that names a masked secret is made with
  the secret in its place (`guided.apply_edit`, decision 138); a package its `run_command` installed is written
  into the manifest (`toolchains.unrecorded`, extras count); and an install gives its round back
  (`MAX_INSTALL_ROUNDS`), since it is no attempt at the fault.
- **The check that failed is never changed to pass.** The lines a failure points at
  that check a result (`assert…`, `expect(…)`; `guided.failed_checks`) are kept: a fix
  that changes one is refused, in the app's repair (the first refused or no-op fix gets
  one more round, told why) and in the model's own steps after a handoff (`CHECK_EDIT`).
- **A fix that is the same run in another setting** (`export PYTHONPATH=. && …`,
  `python -m …`) is how the check runs from then on (`guided.in_another_setting`, decision
  104): run once on its own it would change nothing for the next check.
- **A failure that changed is progress**, even when nothing says "Error" (a compiler in
  another language): the failure is compared by its error line, else its last line.

## Checking generated projects

The same way in every language, never per framework:

- **Every write is read at once** (`agent/codecheck.py`): the write's result names what
  the files show is wrong (a syntax error, an import of a project module or a name that
  does not exist, a function whose body is `pass`), so the model fixes it while the file
  is in front of it. Nothing is run; packages from outside the project are never judged.
  A change that removes names other files of the project import names those files and
  lines (`codecheck.importers`): keep the names, or change those files too.
- **The whole project is checked when the work ends**, not at every stop: words that
  announce more work are sent back first (`goes_on`). In a project's chat the project's
  folder is the project, with or without a manifest.
- Toolchain recipes are data (`catalog/toolchains.toml`): setup, static check,
  missing-dependency patterns, start command, and how to load a library.
- A library has no program to start: its own modules are loaded as its user would
  (Python: `import` them; not its tests). A program is never imported for this, since its
  top-level code could wait for input or start a server. Then it is used: the model
  writes a short script from the request and its contract (`guided.usage_script`, the
  toolchain's `usage`) that calls what the request asks for, written like any file, and
  the app runs it with its asserts off (`python -O`). It finds code that crashes, not
  wrong values (the model misreads the request the same way in a check), and it is the
  model's code, so a fix may change it.
- `agent/trial.py` starts the program as its user would, in a temporary copy, and uses
  it from the outside (pages, links, forms, OpenAPI), one connection a request. Running is
  not working: a program that opened no port and ends its output in an error has failed
  (a server's reloader outlives its server), and what was served before in the chat must
  be served again (decision 106). A program still at work when its time is up (a test suite, a build) is
  waited for, up to 120 s; cut off there, it neither passed nor failed (`unfinished`). A container engine's
  command runs in the project's folder, not in a copy (`works_outside`; decision 135). After a
  command that started containers its result says which run and which fell, with the end of their output
  (`running.Watcher.after_start`; decision 136); one that fell makes the step a failure, and so does one that runs while
  nothing in it answers on its ports (decision 139). A command that asks about the containers (`docker compose ps`,
  `docker ps`) gets the same facts on the services of the project's compose file, which its list leaves out; a check that
  only lists them does not pass when one does not work, and goes to the model at once (decision 141). A service that the engine
  calls `unhealthy` does not work, and the result gives what its health check said (decision 145). A command that was to
  run inside a container that does not run (`docker compose exec`) is told why, with the command that runs it in a new one
  (`running.Watcher.shut_out`; decision 144). If the project is too large to
  copy safely, the trial is skipped and reported as unverified; it is never run against
  the user's original files as a fallback.
- A plan of text documents has nothing to run: a start command that names a `.txt`, `.md`,
  `.rst`, `.csv` or `.log` file is no start (`guided.start_command`, decision 73).
- Exact fixes first (a missing package, a wrong import, relative ones too, written back
  relative; a name the project has as a module at any depth is a wrong import, never a
  package to download); then a diagnosis (`think_fix`)
  with exact facts from `agent/facts.py` and the list of what was already tried; then
  one action; then run again.
- An output that has to be cut keeps its end and the lines that name the project's own files (`facts.end_of`: a command's
  result, a trial's report, a diagnosis, a container that fell). `/app/app/main.py` in a container is the project's
  `app/main.py`; a path in `site-packages`, `node_modules` or `/usr/lib` is a library's (decision 142).
- What a repair is given as facts (found on the 9B model's DeskFlow runs, not framework code):
  the settings the failing code reads (`facts.settings`: env reads in the files the failure names, with the values of
  the project's sample `.env.example`, never the real `.env`, and with what the compose file gives the containers, which
  a container's own failure says first, with what it ran and the line of the compose file whose `command:` that is,
  decision 143); that pip does not record what it installs
  (`toolchains.unrecorded`: the result of a command says the requirements file lacks the package); and, for a
  line that holds a masked secret, the edit may hold its `[hidden: ...]` stand-in: the app puts the secret back (decision 138). A guided fix that
  would throw most of a file away (`SHRINK_FROM` lines or more, under half kept) is refused once. A repair whose
  commands only changed the environment is checked again, though no code file changed.
  `git add` that would commit a secret's file or caches no `.gitignore` names is not run (`agent/staging.py`); the model is told which.
  A command that failed on `read-only file system` in the sandbox is told where it may write. A command that printed where
  its server listens and went quiet is stopped at once (`run_command(settle=...)`), not after the 120 s timeout; its
  result shows the same command with a request to the server in it (`_REQUEST_EXAMPLE`).
- The diagnosis sees the files the failure names first (the last named leading), then the
  command's, then the task's; its room follows the model's context, and a file that does
  not fit is cut between lines and said to be cut.
- Framework-specific code is a last resort, only as an optional accelerator on top of
  the general path.

## The supervisor (`agent/supervisor.py`, `ChatService._supervise`)

After the work and its check, before the result, a task that changed code is reviewed
by a separate request with a fresh context: the user's requests (the chat's first and
the latest), the project's instructions, the changed files (whole when new, a diff when
they existed, with what `codecheck` finds), the project's file list and the model's last
words. Not the chat: nothing of the work's reasoning reaches the judgement.

- **The contract decides what is required** (`agent/contract.py`, decision 57): when the
  task's work starts (its first write; the app's build: before its first file) one short
  request reads from the request alone 1-6 conditions for done and whether any change is
  asked. It shows as a step of the app's (`task_contract`). The review judges its items by
  number and adds none; an item the requests do not ask is marked `not_asked` and does not
  block. A write when both the request's words and its contract say it is a question is
  refused with that fact (`NO_CHANGE_ASKED`). No usable contract: the review reads the
  requirements from the requests, as before.
  The user can edit it in its row while the task runs; the model gets one note with the
  new contract (`CONTRACT_EDITED`) before its next step, and the review judges the new
  items.
- **The form, not a verdict**: requirements (done, partial, missing, wrong), each claim
  of the last words (confirmed, wrong, unconfirmed) and findings P0-P3 with file, line
  and fix. The app decides: an unmet requirement, a wrong claim or a P0-P2 finding blocks.
- **What blocks goes back to the model** as a note (`kind: supervisor`) listing each item;
  the next time the model ends, a new review looks at the result. `MAX_REVIEWS` (3) rounds,
  then the task ends as `review_failed` (outcome `rejected`): the words say what is left.
- **A pass or a failed review is shown, not sent**: the note has no content for the
  model. A review that cannot be read is said ("not reviewed"), never a silent pass.
- **Files that do not fit** the review's share of the context are named as not shown.
- **A finding is a claim too.** The app tells the reviewer what it read (each Python file
  parses, or where it does not); a finding of kind `syntax` in a file the app parsed is
  dismissed (kept in the form, never sent): Gemma 4 12B reported such a P0 twice, and the
  model chased it until the same step was refused.
- Plain answers and questions are not reviewed; a task that only read files is not either.
  The app's own build or repair is (`_review_round`): it changed code like any other work.
  A repair's review is told the check that showed the problem: the code it runs is where
  the fix belongs (a reviewer read "fix check.py" as the file to change).
- **Who reviews** (`app/reviewer.py`, decision 55): the strongest installed model at least
  1.5 times as strong as the main one that reviews at 3 tok/s or faster, started for the
  review and stopped after it; beside the main model when both fit, else in its place (the
  main model's prompt cache is saved to disk and restored). None installed: the main model
  with a fresh context. The note names who reviewed; a reviewer that does not start leaves
  the review to the main model, and says so.

## What the model is sent

- **System prompt**: short, action-oriented, names the reply language, and nothing that
  changes mid-chat (it would break the prompt cache). It says which model runs, where
  (GPU or CPU), how fast (measured or estimated) and, when the user's model does not fit,
  that this one runs instead (`runtime.describe_model`): users ask the model about
  itself, and only the app knows. It changes only with the model server, whose cache
  starts empty anyway.
- **A task has no step count.** It goes on while it makes progress, as Claude Code and
  Codex do; `MAX_STEPS` (200) only ends a loop nobody noticed.
- **The current task is append-only**: never rewritten, because llama-server's prompt
  cache keys on the prefix and on a CPU re-reading costs minutes. The one exception is a
  chat that fills `SHORTEN_AT` of the context: a checkpoint note goes in, and from then on
  everything before it is sent short: earlier tasks with their request and last words
  clipped (the chat's first request stays whole), the task's own steps before it one line
  each (`_shortened`: the request whole, every step, the files written, the model's latest
  words). A new checkpoint only once `SHORTEN_GAIN` of the context was added since the
  last one, so the cache is rebuilt now and then, not at every step.
- **A prompt the server refuses as too long** (a big write since the last step) gets a
  checkpoint and is sent again once; it never ends the task. Past `SHORTEN_ALWAYS` of the
  context a checkpoint goes in whatever was gained since the last one.
- **A call cut at the end of the context** (its arguments broken) is not run: its result
  says so, the chat is shortened, and the history sends its arguments as valid JSON (its
  path alone); llama-server answers a history with broken arguments with HTTP 500.
- **Finished tasks are compacted** deterministically (`_compact`): the request, one line
  of steps (every file written named when steps are left out), and the last words only.
  The words between steps are not sent back: without their calls they read as turns where
  saying the work was doing it. In a chat that works on files, a task that called nothing
  is said to have called nothing, last words that announced more work (`goes_on`) are
  replaced by the fact that the work was not done, and the other last words are a quote
  in the task's facts, never a turn of the model's (decision 38). In the current task,
  words that announced work and did none are left out; the push after them says so.
- **Notes from the app** state facts (what failed and why), never imply a result.

## Files, commands, internet

- **Files** follow Claude Code's model (`agent/workspace.py`): the model names any path;
  reads outside trusted folders ask (once/always); every write is a diff the user
  approves unless the folder is trusted "auto"; every command is approved; secrets and
  Meitapo's own data are never reachable.
- **Command rules** (`agent/permissions.py`, decision 44) are the user's approval given in
  advance: `pytest *` runs without asking, a deny rule is never run and the model is told
  which rule refused it (`RULE_DENIED`). A line runs without asking only when the app reads
  all of it and every part is allowed; variables, `$(...)`, file redirections, an
  assignment before the command, or a word naming a secret or Meitapo's data are always
  shown to the user. "Always allow" on a command card keeps the rules shown on the card,
  for the chat's project (else the folder it ran in). Only the user makes rules.
- **Guard** (`agent/guard.py`, decisions 94 and 96): the words of each command are read for risks (deletes or
  overwrites, sends, elevates, installs, stops, rewrites a tree's rights). A command with a risk is asked every
  time, whatever the rules say; no rule is offered for it. A write to a file that runs code by itself
  (`CODE_RUNNERS`: CI workflows, git hooks; `LOGIN_RUNS`: the shell's startup files, autostart, user services, `~/.local/bin`) is asked even in an "auto" folder, with the risk `runs_code` on its card.
- **Sandbox** (`agent/sandbox.py`, decisions 93 and 96): an approved command, a hook and a trial run run in
  bubblewrap where it works. The system is read-only; the command's folder, the project's and `~/.cache` are
  writable (a trial: its copy and `~/.cache` only); secrets and Meitapo's own data are hidden, and so are the values of the project's secret files (`.env`, keys: their sample shows instead; decision 119); `/tmp` is private;
  what runs code later (`.git/hooks`, `.git/config`, CI files) is read-only inside the writable folders; variables
  that look like secrets are not passed (decision 97). The network is shared: it is not a wall against hostile
  code. Where bubblewrap cannot run, they run as before and the card says why.
- **What the model is given is hidden and noted** (`tomodel.py`, `redact.py`, decision 120): every request to the model goes
  through `tomodel.current().outgoing`, which hides the obvious secrets in the messages (`[hidden: token]`) and notes the
  request. A new request to the model must use it (a test checks). `write_file` refuses a `[hidden: ...]`, and `edit_file` puts the
  file's own secret in its place (`redact.put_back`; decision 138), so a stand-in never replaces a secret in a file. What the model asks of a secret file is noted too (decision 119).
- **Hooks** (`agent/hooks.py`, decision 60) are the user's commands at points of the
  work, each for one folder: `after_write` (a file pattern; `{file}` is the file, quoted),
  `before_command` (a command pattern, matched as a deny rule matches; only the model's
  own commands) and `task_end` (when the model finishes a task that changed code files,
  before the supervisor, or when an app-led build passes its check). They run without asking (the user wrote them), in the
  command sandbox (decision 96), each as an app
  step named `hook` with its output live, and stop with the task. What they print goes
  to the model as facts: after a write in the hook's result (the file stays written);
  before a command as the refusal (`HOOK_REFUSED`); at the end as a `hook` note that
  sends the task back, at most `MAX_END_ROUNDS` times, then `stuck: hook_failed`. A
  `cd` in the line counts: `cd shop && git commit` sets off a hook for ~/shop.
- **What the window sees of a call** (decision 46): who allowed it (`ToolCall.approved`,
  or the rule in `CommandView.rules`), what a read or search found as numbers
  (`ToolResult.counts`), how long a command ran, and a running command's output as it
  comes (`run_command`'s `on_output`, at most every `LIVE_EVERY` seconds, not saved until
  it ends). A command ends when its output closes; a program it leaves running with the
  output open is stopped with its group at the timeout.
- **MCP servers** (`agent/mcp.py`, decision 45): programs the user adds in the settings
  (the model never can), started in the background over stdio. Their tools are offered as
  `mcp__SERVER__TOOL` with their schemas cut to what a grammar can hold, at most
  `MAX_TOOLS` in all; the set a task starts with stays until it ends (the prompt cache).
  Every call is approved like a command, or runs at once when the user allowed that tool
  "always"; its result reaches the model marked as information from a program, not
  instructions. A server's environment (tokens) never reaches the window.
- **Internet** (`agent/web.py`): search goes to the first source that answers: Brave
  Search (if the user saved a key), DuckDuckGo's HTML page, Wikipedia; the results say
  where they came from and which source refused. Pages are read as text. Each request
  is approved like a command. Addresses on this computer or the local network are never
  opened (checked at every redirect). Meitapo names itself in every request
  (`USER_AGENT`): sites ask programs to, and one that refuses programs is not fooled. Page text reaches the model marked as information,
  not instructions. Evaluation runs stay offline.
- **Child processes** start via `engines/server.py`'s spawner thread, so
  PR_SET_PDEATHSIG does not fire when a worker thread ends.
