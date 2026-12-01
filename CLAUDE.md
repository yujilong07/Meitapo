# Meitapo — notes for agents

Read README.md first (goal, layout, roadmap).

## Working agreement
- Claude writes the code; the project owner reviews every change. Keep each
  change small and coherent, with tests, and explain design decisions in the
  hand-off so the review is easy.
- Talk to the owner in Ukrainian. Code, comments, docs and commit messages are in English.
- Never commit or push unless asked.

## Conventions
- Python ≥ 3.11, src layout, pydantic v2 models (`frozen=True, extra="forbid"`) for data.
- Logic is pure and I/O lives at the edges: probes split into a runner (touches
  the OS) and a parser (text → data); the planner takes a profile and returns a plan.
- Probes never raise. A failed probe means "unknown" plus a `Note`.
- User-facing explanations are `Note(code, message)`. `code` is stable (the GUI
  will translate by it); `message` is the English fallback.
- Must run on everything from a weak CPU-only laptop to multi-GPU boxes and Apple
  Silicon. Never hardcode for one machine; add a fixture profile under
  `tests/fixtures/profiles/` when adding hardware-dependent behaviour.
- The GUI must work fully offline: bundle every asset (no CDNs).
- Model data lives in `src/meitapo/catalog/models.toml`, not in code. Model
  architecture is read from GGUF headers (`models/derive.py`), never guessed.
- Speeds shown to the user are estimates unless `meitapo bench` measured the
  machine; say which. On CPUs, generation slows sharply as context grows and
  prompt processing is the bottleneck (a 2017 laptop reads ~15 tok/s with a
  4B model), so agent designs must reuse the prompt cache.
- Network code takes an `httpx.Client` so tests use `httpx.MockTransport`;
  tests never touch the network or need a real model (see
  `tests/fake_llama_server.py`).

## Commands
```bash
.venv/bin/pytest                          # tests
.venv/bin/meitapo hw                      # detect this machine
.venv/bin/meitapo plan [--profile F.json] [--speed fast|balanced|quality]
.venv/bin/meitapo models list|show|pull|import|rm
.venv/bin/meitapo engine install|status
.venv/bin/meitapo serve [--model ID] | bench [--model ID]
```
