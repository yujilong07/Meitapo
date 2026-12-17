# Working on Meitapo

Start with [README.md](README.md) (the goal, the layout, the roadmap), then [docs/architecture.md](docs/architecture.md).
[CLAUDE.md](CLAUDE.md) holds the rules the project works by, written for agents but true for people: read its
"Conventions" and "Lessons that bit us" before the first change.

## Set up

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ".[dev]"
npm --prefix frontend ci
git config core.hooksPath .githooks
```

On Linux the window needs the system GTK and WebKit, so the virtual environment sees the system's packages. The
tests need neither a model nor the network.

## Before every PR

```bash
.venv/bin/pytest
.venv/bin/ruff check src tests tools
.venv/bin/mypy
npm --prefix frontend run check
npm --prefix frontend run build
```

A change to the interface is also looked at in the real window: `.venv/bin/python tools/ui-check/check_*.py OUT_DIR`
(see [tools/ui-check/README.md](tools/ui-check/README.md)), with a new, empty `OUT_DIR` each time; look at the screenshots.

## Rules that are not negotiable

- The local API is a security boundary; the model never reaches secrets, and its writes and commands are approved by the
  user ([docs/agent-loop.md](docs/agent-loop.md)). A change that touches this adds tests that fail without it.
- A test pins behaviour, not the wording of instructions to the model; a way a model misbehaves gets a scripted test in
  `tests/test_misbehaviour.py` ([docs/testing.md](docs/testing.md)).
- A design choice gets an entry in [docs/decisions.md](docs/decisions.md), then `.venv/bin/python tools/decisions_index.py`.
- UI text goes through `frontend/src/lib/i18n.ts` (Ukrainian and English). Everything is bundled: no CDNs.

## Branches and pull requests

See [docs/branching.md](docs/branching.md): small PRs from short-lived branches, CI green, the owner merges.
