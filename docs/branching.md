# Branches and pull requests

How work gets into `main`. Short, so it is followed.

## The rules

- `main` is always green (CI passes) and could be shown to a user. Nobody pushes to it directly.
- Every change is a short-lived branch from `main`, named for what it does: `feature/<topic>`, `fix/<topic>`,
  `docs/<topic>`, `chore/<topic>`. One topic per branch; delete it after the merge.
- A branch becomes a pull request (PR) when it is ready to be read, not before. A PR is **small**: aim for at most
  about 400 changed lines, one problem, its tests and the docs it touches. A bigger task is split into PRs that each
  leave `main` working (the interface for a feature may come after its core).
- CI (`.github/workflows/ci.yml`: ruff, mypy, pytest on Python 3.11 and 3.14, the interface check and build) must pass.
  What the PR needs besides CI is in the template: what was run, and what could not be.
- The project owner reviews and merges. Squash merge, so `main` has one commit per PR with the PR's title. A PR that
  fixes an issue says `Fixes #N` so the issue closes with it.
- Commit messages are English, one imperative line that says what is different now (`Hide secrets in every request to
  the model`), then why if it is not obvious. History is written in the present tense of the code, not of the work.

## For an agent (Claude, or a person using one)

- Push branches and open PRs. **Never push to `main`, never merge**, and never force-push a branch someone else has
  pulled. If a rule here blocks the work, say so in the PR; do not go around it.
- Start from an up-to-date `main`: `git switch main && git pull && git switch -c fix/<topic>`.
- Before opening the PR: the checks in `CLAUDE.md` ("Commands") pass locally, and a change to the interface was looked
  at in the real window (`tools/ui-check/`), not only type-checked.
- Do not put secrets, personal data or machine paths in a commit, an issue or a PR. A test uses a made-up value that
  looks like the thing, never a real one.

## Where we are

`main` was at the end of module 2 (the engines) while the desktop app grew on `module-3-desktop`. The first step is one
PR that brings `main` up to `module-3-desktop` (the history is a straight line: a fast-forward in content, merged with a
merge commit so the 250 commits stay readable). It is tagged `baseline-2026-12-17` first, so the state before the new
rules can always be found. From then on, every branch starts from `main`.

## Protecting `main` (the owner does this once, in the repository's settings)

Settings, Branches, a rule for `main`: require a pull request before merging; require the status checks `python 3.11`,
`python 3.14` and `interface` to pass; require the branch to be up to date; do not allow force pushes or deletion.
