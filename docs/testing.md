# Testing and finding failures

## Tests (`.venv/bin/pytest`)

- Tests never touch the network or need a real model. Network code takes an
  `httpx.Client`, so tests use `httpx.MockTransport`; `tests/fake_llama_server.py`
  stands in for llama-server; `tests/scripted.py` is a model that replies with
  prepared steps.
- Hardware-dependent behaviour gets a fixture profile under `tests/fixtures/profiles/`.
- Commands run without a sandbox in the tests (`tests/conftest.py`), so the suite does not depend on the
  machine. `MEITAPO_TESTS_SANDBOXED=1 .venv/bin/pytest` runs every command in bubblewrap where it works
  (one test whose home folder sits under `/tmp` is skipped there). `tests/test_sandbox.py` checks the real one.
- **Tests pin behaviour, not wording.** Check what the app does (which tool ran, the
  note's `kind` and `reason`, the `tool_choice` of the next step, the facts that reach
  the model), not the phrasing of an instruction to the model. Wording changes as the
  models are tuned; behaviour must not. (Older tests still check a few phrases; change
  them to behaviour when you touch them.)
- Who runs them: the agent that made the change, before it stops: the covering tests,
  then the whole suite, then the feature itself through its real code path. A change
  is finished only when all of that passes.

## CI (`.github/workflows/`, decision 121)

`ci.yml` runs on every push: ruff, mypy and the tests on Python 3.11 (the oldest `pyproject.toml` claims) and 3.14, with
bubblewrap so the sandbox's own tests run, and the interface's `npm run check` and `build`. It is the same list as
"Commands" in CLAUDE.md, run on a clean checkout: what only works on one machine (an untracked file, the built
interface that git ignores) fails there first. It has no secrets and needs no model or network beyond installing packages.
`portability.yml` runs the tests on macOS and Windows when pressed by hand: its failures are a list of what to make portable.
The UI checks (`tools/ui-check/`) need a window and stay on the owner's machine for now.

After a push, read the result instead of running the suite again: `gh run list --branch <branch>`, then
`gh run view <id> --log-failed`. Pushing needs the owner's word (CLAUDE.md).

## Failures come in batches

Bugs are not chased one report at a time.

1. **The misbehaviour catalogue** (`tests/test_misbehaviour.py`): every way a model was
   seen to fail has a scripted test and a line in the table at the top of the file.
   A new failure class from a real run gets an entry before (or with) its fix.
2. **Scenarios** (`src/meitapo/eval/scenarios/<id>/`): `scenario.toml` (the request,
   what is expected, an outside check, files it must not touch), `project/` (the
   starting files), `fixed/` (a reference solution the check must accept).
   `py-orderdesk` is the long one: 1,600 lines (~20K tokens) where the failing report
   is two modules away from both causes, so the work outgrows a 16K context; compare
   context sizes with `meitapo eval --only py-orderdesk --context N`.
3. **`meitapo eval`** runs the scenarios with the real model, unattended, in bounded
   sittings (`--minutes`, lowest CPU priority). A round continues across sittings, so a
   laptop that is only on in the daytime can finish it. Results and transcripts go to
   `~/.local/share/meitapo/eval/<model>-<quant>/<round>/`.
4. **Reading a round**: see the `eval-report` skill (`.claude/skills/eval-report/`).
   Fix whole classes of failure in the app, never one scenario.

Real-model runs are started by the owner, or by an agent only after asking.
