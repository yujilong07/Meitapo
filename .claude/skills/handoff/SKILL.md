---
name: handoff
description: How to hand a finished change in Meitapo to the owner for review (in Ukrainian), and when to offer a fresh reviewer. Use at the end of every change, before or right after committing.
---

# Handing a change to the owner

The owner reviews every change and does not write code. The hand-off is what makes
the review fast: they should understand what changed and why without reading the
whole diff first.

## Before the hand-off

1. The change is small and coherent: one problem, its cause, its fix, its tests.
2. Python compiles (the pre-commit hook checks staged files). If the frontend changed:
   `npm --prefix frontend run check` (in the Flatpak sandbox: `flatpak-spawn --host`).
3. Verify it yourself, and hand off only when it works:
   - the tests that cover the change, then the whole suite (`.venv/bin/pytest`; in the
     Flatpak sandbox through `flatpak-spawn --host`);
   - the feature itself through its real code path: the CLI command, the API, a real
     request (a search, a page), the built interface; for model behaviour, a short
     bounded run (`meitapo eval --only ID --minutes N`) when a model is installed;
   - a failure means: fix, run again. Never hand off a change you saw fail.
4. A new way the model misbehaved → an entry in `tests/test_misbehaviour.py` (test and
   a line in the table). A new design choice → an entry in `docs/decisions.md`.
5. Docs that describe what changed are updated (`CLAUDE.md`, `docs/`, README roadmap).
6. Commit on the branch (message in English, ends with the attribution line); never
   push or merge.

## The hand-off message (Ukrainian)

- **Problem**: what the owner saw (or what was planned), in one or two sentences.
- **Cause**: why it happened, with evidence (a transcript line, an output).
- **Fix**: what changed and why this way; the alternative that was rejected and why.
  Name files as links: `[turn.py:160](src/meitapo/app/chat/turn.py#L160)`.
- **Checked**: what was run and what it showed (tests passed: N; the real request
  returned ...), and what could not be checked, and why.
- **Not done / needs a decision**: anything left, and questions with a recommendation.

- **Ideas and questions**: one to three thoughts on what could make the app better, seen while
  working (with why), and the questions where a choice is the owner's, each with a recommendation. Before
  changing something, think whether there is a simpler or cheaper way, and say so. Ask rather than guess.

Short sentences, no recap of the whole session.

## A fresh reviewer

Offer one (do not start it unasked) when the change touches a security boundary
(`app/server.py`, `agent/workspace.py`, `agent/web.py`, approvals in `app/chat/`,
`agent/tools.py`), or is large (roughly 300+ changed lines). When the owner agrees,
run `/code-review medium` (another level only if the owner names it) on the branch: a reviewer with no
memory of how the code was written. Without a level it may run at the session's, which costs many times more.
At most two review passes per change; fix what they confirm, then hand off again.
