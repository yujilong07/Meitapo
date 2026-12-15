# UI checks in WebKitGTK

Developer tools: they open the built interface in the same engine the desktop app uses
(WebKitGTK), offscreen and in private mode, click through it, and check what the page shows
and does. The core runs in the same process, on 127.0.0.1, with a home folder of its own; no
model is needed and nothing reaches the network.

They are not part of the test suite. pytest does not run them: they need a display, GTK 3
and WebKit2 4.1. Run them when a change touches the interface, after the checks in CLAUDE.md.

## Requirements

- Linux with GTK 3 and WebKit2 4.1. On Fedora: `sudo dnf install webkit2gtk4.1 gtk3 python3-gobject`.
- The project's virtualenv must see PyGObject. It is made with `--system-site-packages`, as
  `.venv` is, so `.venv/bin/python -c "import gi"` works.
- The interface built: `npm --prefix frontend run build`.

## Run

From the repository root, one command per line:

```bash
npm --prefix frontend run build
```

```bash
.venv/bin/python tools/ui-check/check_panes.py
```

```bash
.venv/bin/python tools/ui-check/check_projects.py
```

```bash
.venv/bin/python tools/ui-check/check_issue.py
```

```bash
.venv/bin/python tools/ui-check/check_sandbox.py
```

```bash
.venv/bin/python tools/ui-check/check_jira.py
```

```bash
.venv/bin/python tools/ui-check/check_pull.py
```

```bash
.venv/bin/python tools/ui-check/check_merge.py
```

Each script prints one line per check (PASS or FAIL), the count at the end, and the folder with
its screenshots. Without an argument the folder is a new temporary one; pass a folder to keep
the files: `.venv/bin/python tools/ui-check/check_panes.py /path/to/folder`. The exit code is 0
when every check passes.

## What they check

- `check_panes.py`: the work pane keeps 360 px at four window sizes (1180, 860 with the default
  and with the largest saved widths, 600 px), the sidebar and the list give way in that order,
  dragging the sidebar edge widens it, and the page reports no content-policy or script errors.
  It fails on the layout from before decision 88.
- `check_projects.py`: the task menu (what it offers and what it no longer repeats), new task with
  the chat's earlier request, run next from the menu and from a queued card (the core's queue
  order is read after each click), open folder (the core's opener gets the project's folder), and
  the project memory sheet (read, save by button and Ctrl+Enter, discard, skills listed).
- `check_jira.py`: a Jira issue from a feature, through the settings form: the token is saved and never shown
  back, the sheet takes the project key from the settings, nothing is sent before create, the address of the
  issue is shown, and Jira (a mock transport, nothing reaches Atlassian) got the approved title and body.
- `check_sandbox.py`: the cards of a chat: a command run in a sandbox, one without it (bubblewrap
  missing; the reason comes from its code), commands the guard found risks in (asked each time), a trial run in
  a sandbox, and a write to a CI workflow (asked even in an "auto" folder). The window has no script errors.
- `check_pull.py`: a pull request from a feature's work: a real git repository (its remote reads as a
  github.com address, pushes go to a bare repository), the model's draft, the branch and base, the files
  (the work's ticked, the user's own not, a secret disabled), the one line that says what will happen, nothing changed
  before create, a push that cannot go (the reason is shown, the work stays on its branch), the same sheet pressed again
  carrying on, and what gh and the remote got (a fake gh; nothing reaches GitHub).
- `check_merge.py`: the opt-in merge of a pull request: the tick in the sheet (off at first, then the
  method), the created sheet saying it is watched, the settings listing it and what it waits for, a green one
  merged with the approved commit and the chosen method and a popup saying so, a failed check (a popup that says
  why, nothing merged), no checks (not merged by itself; the user's "merge now" asks a second time), and a stop
  that is silent (a fake gh answers `pr view` and `pr merge`; the watcher is the real one, looked at by hand).
- `check_issue.py`: a GitHub issue from a feature: the menu item, the draft the model wrote from the
  feature's title and description, and one review finding (a seeded review; a stub model server answers over HTTP), the repository and gh's line in the sheet, nothing created before create,
  an empty title keeps create disabled, the body reaches gh on stdin (a fake gh; nothing reaches GitHub),
  and the address of the issue is shown.

## What they do not check

- The desktop window itself (pywebview's window and its minimum size): they use an offscreen
  WebKit window of the given size.
- A real file manager: the opener is a recorder.
- A real model: the runtime is marked ready and the tasks are added to the store directly.
- Looks beyond what the scripts measure: read the screenshots for that.

## Files

- `webkit_driver.py`: starts the core, opens the window, and has the helpers the scripts share
  (evaluate, wait, click, type, snapshot, the report of checks).
- `check_panes.py`, `check_projects.py`: the scenarios.
