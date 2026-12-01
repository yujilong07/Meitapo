# Meitapo

A local-first agent harness for local LLMs. The goal: get as close as possible
to cloud assistants using only models that run on your own machine — with
tools, web access, a second model that reviews the agent's actions, and an
offline desktop GUI that shows every step.

Meitapo adapts to the hardware it runs on, from a 2017 laptop with no usable
GPU to multi-GPU workstations and Apple Silicon.

> Status: early. Module 1 (hardware detection + model planning) works;
> everything else is on the roadmap below.

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/meitapo hw            # what this machine has
.venv/bin/meitapo plan          # which models to run here, and why
.venv/bin/meitapo plan --profile tests/fixtures/profiles/workstation_rtx4090_64gb.json
.venv/bin/pytest
```

`plan --speed fast|balanced|quality` trades model strength for speed.

## How planning works

1. **Detect** CPU (cores, AVX2/NEON…), RAM, GPUs (vendor, VRAM, driver, usable
   backends: CUDA, ROCm, Metal, Vulkan), unified memory, and free disk.
   Driver problems are reported (e.g. an NVIDIA GPU on `nouveau` has no CUDA).
2. **Budget** free RAM and VRAM, keeping a reserve for the OS and other apps.
3. **Fit** every catalog model × quantisation × context size × KV-cache type:
   fully on GPU, split by layers between GPU and CPU, or CPU only.
4. **Estimate speed** from memory bandwidth (generation streams the active
   weights once per token). Estimates for now; a benchmark comes next.
5. **Choose** the strongest main model that reaches the speed target, then a
   small *guard* model for checking risky actions, then a *reviewer* from a
   different model family — each only if memory and speed allow. Otherwise
   the guard falls back to the main model or to rules, and the reviewer to the
   main model with a fresh context.

The planner is a pure function, so it is tested against fixture profiles of
hardware we do not own (`tests/fixtures/profiles/`).

## Layout

```
src/meitapo/
  hardware/   detection: types.py (data), probes.py (parsers), detect.py
  catalog/    model specs, models.toml (seed data), memory estimates
  planner/    budget, fitting, speed estimates, role allocation
  cli.py      `meitapo hw`, `meitapo plan`
tests/        unit tests + fixture hardware profiles
```

## Roadmap

1. ✅ Hardware profile, model catalog, planner
2. Inference engines (llama.cpp first; Ollama, LM Studio, vLLM, MLX, cloud
   APIs via the OpenAI-compatible API), model download/import, real benchmark
3. Agent core: tool calls constrained by JSON schema, event log, offline GUI
4. Tools: web search and reading, files, sandboxed shell
5. Guard (before actions) and review loop (after tasks)
6. Context management, memory between sessions, document search
7. Coding-agent toolset on the same core
8. Evals to measure whether changes actually help
