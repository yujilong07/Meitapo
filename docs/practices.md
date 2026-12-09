# Working practices: what Meitapo gives its models

How a strong coding agent (Claude Code, Codex) works, and how Meitapo brings each habit
to local models that would not keep it on their own. A small model follows a habit only
when the app makes it the easy path or checks it, so most items are enforced by the app,
not asked for in the prompt. Read with [agent-loop.md](agent-loop.md); decisions are in
[decisions.md](decisions.md).

Status: **done** (in the app, with tests), **part** (some of it), **next** (agreed, not built).

## Understanding before acting

| Practice | How Meitapo does it | Status |
|---|---|---|
| Look before you ask or answer | The app opens what the request names before the model's first step (`_look`); asking before looking is sent back (`look_first`) | done |
| Start from what the project defines | A task in a project starts from its map: every code file and what it defines (`project_outline`, decision 34) | done |
| Follow the project's rules | AGENTS.md / CLAUDE.md and the user's own instructions go into the system prompt (`agent/instructions.py`) | done |
| Search the code before changing it | `find_files`, `search_files`, `read_file` with line ranges | done |
| Never guess a result | Notes and errors state facts (what failed, why, what to do next), never "already done" | done |

## Doing the work

| Practice | How Meitapo does it | Status |
|---|---|---|
| Plan work with several parts; one step in progress; mark each done at once | `update_plan` (agent/plan.py, decision 35); the board shows progress | done |
| The plan outlives the context | Said whole where the history is shortened; carried into the next request while steps are open | done |
| Read a file before changing it | A write over an existing file is refused unless it was read (or written) in the task and is unchanged (decision 34) | done |
| Small exact edits over whole rewrites | `edit_file` replaces one exact, unique piece; the refusal of a blind rewrite points to it | done |
| What the model meant, when the app can tell | Line breaks written as `\n` outside strings are read as breaks where the file then parses; the text in a file the model named wrongly goes to the one file that has it; each said in the result (decisions 42, 34) | done |
| Keep the names other files use | The refusal names what the file defines; a change that removes names others import names those files and lines; imports that do not resolve are named (`agent/codecheck.py`) | done (Python) |
| Fix the code, not the check | An edit that changes the failing check is refused (`CHECK_EDIT`) | done |
| Keep going until it is done | No step count (`MAX_STEPS` only ends a loop nobody noticed); announced work with no call is sent back (`goes_on`); ending with plan steps open is sent back (`plan_open`) | done |
| Ask only when blocked, with one precise question | `ask_user` with options; a question in words becomes the same question | done |
| Give the model the workflow the task needs | `agent/workflows.py` adds one short note for answers, analysis, changes, debugging or review; no large skill library is loaded | part: lexical routing needs eval across supported models |
| Independent calls in one step | Up to `MAX_STEP_CALLS` calls a step, run one after another | part: not in parallel |

## Checking the work

| Practice | How Meitapo does it | Status |
|---|---|---|
| Run it before saying it works | A project whose code changed is checked from the outside (dependencies, static check, trial run), the same way in every language; failures go back to the model | done |
| Code that cannot run is fixed while it is in front of the model | Each write's result names syntax errors (with the numbered lines around them), missing modules and names, `pass` bodies | done |
| A fresh pair of eyes | The supervisor reviews the result with a fresh context: requirements, claims (plan steps marked done among them), findings P0-P3; the app decides what blocks; 3 rounds | done |
| Say what is left, honestly | A task ends in a result, an honest report or one question; "not checked" and "not done" are said, never implied | done |

## Context and speed

| Practice | How Meitapo does it | Status |
|---|---|---|
| Reuse the prompt cache | History is append-only and a pure function of the chat; the system prompt never changes mid-chat | done |
| Compact what is old, keep what matters whole | Checkpoints: earlier tasks and old steps a line each; the request, the plan and the latest steps whole (decisions 31-33) | done |
| A context large enough for the work | Agent work gets 32K when it costs at most 15% speed (decision 33) | done |

## Safety and control

| Practice | How Meitapo does it | Status |
|---|---|---|
| Every write, command and web request approved | Diffs, commands and requests wait for the user (or a folder trusted "auto" for writes, or the user's rule for a command) | done |
| Secrets and the app's own data never reachable; no local addresses | `agent/workspace.py`, `agent/web.py` | done |
| Permission rules (allow / deny command patterns) | `agent/permissions.py`: the user's rules in the settings or from "always allow" on a command; a line runs without asking only when every part is allowed and nothing in it is unread or secret (decision 44) | done |
| Hooks (run a check after a write, before a commit) | `agent/hooks.py`: the user's commands in the settings, run without asking in their folder after a write (`{file}`), before a command (a pattern read as a deny rule reads it; a failure refuses it) or at the end of a task (a failure sends it back, 3 rounds); shown as the app's steps (decision 60) | done |
| MCP tools the user adds | `agent/mcp.py`: stdio servers from the settings, tools named `mcp__SERVER__TOOL`, every call approved or the tool allowed "always", results marked as information (decision 45) | done |
| Skills and commands | — | next |
| Project memory across chats | — | next |
| Split a big spec into features, each with a fresh context | the orchestrator | next |
