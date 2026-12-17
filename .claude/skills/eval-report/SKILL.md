---
name: eval-report
description: Read a `meitapo eval` round (or a chat the owner pasted from the app), find the classes of failure, and fix them in the app with catalogue tests. Use when the owner says "глянь звіт", pastes eval output, or pastes a run where the model misbehaved.
---

# Reading an eval round

Goal: fix whole classes of failure in the app, never one scenario or one transcript.

## 1. Find the data (read only; never start a run unasked)

- Report: `.venv/bin/meitapo eval --report` (prints the current round), or the output
  the owner pasted.
- Results: `~/.local/share/meitapo/eval/<model>-<quant>/<round>/results.jsonl`, one
  JSON line per scenario: `passed`, `verdict`, `signals` (steps, failed calls,
  pushes, stuck, handoffs, refused, errors), `chat` (the transcript file).
- A chat from the app: `~/.local/share/meitapo/chats/<id>.json` (newest: `ls -t`).
- Print a transcript compactly:
  `python3 .claude/skills/eval-report/transcript.py <chat.json>`

## 2. Read each failure

For every ✗, read its transcript and write down, in one line each:
- the first step where it went wrong (not the last symptom);
- what the model was shown at that moment (a tool result, a note) and what it did;
- whether the app could have known better (a fact it had, a misleading message).

## 3. Group into classes

Typical classes (extend the list in `tests/test_misbehaviour.py`'s table):

| Class | Look for | Usually fixed in |
|---|---|---|
| never looked / never ran the failing command | asks or answers before any read or run | pushes, `_look`, `_repair` |
| repeats itself | same call twice, `stuck:repeat` | the result it was given (misleading?) |
| wrong target | edits a file the text is not in, wrong path | tool error help (`_edit_help`, `_missing`) |
| no-op or fake fix | edit that changes nothing, edits the test | guided check, `think_fix` prompt |
| invents a result | final words claim what no tool showed | notes and errors must state facts |
| leaked markup | `<think>`, `<tool_call>` in the words | `_clean` |
| environment | model server errors, timeouts, refusals (`refused×`) | runner, confined decider, docs |
| scenario bug | the reference fails the check, ambiguous request | the scenario itself |

## 4. Fix

- One fix per class, in the general path (no per-framework code).
- A scripted test per class in `tests/test_misbehaviour.py` that reproduces the model's
  exact behaviour with `tests/scripted.py`, plus its line in the table.
- If no scenario covers the class yet, add one under `src/meitapo/eval/scenarios/`.

## 5. Report to the owner (Ukrainian)

A table: scenario, ✓/✗, class, one line why. Then per class: cause, fix, tests to run.
Then the command to re-run only what failed, e.g.
`.venv/bin/meitapo eval --only c-wordfreq,js-export --minutes 30` (one command per block).
