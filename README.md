# Meitapo

A local-first agent harness for local LLMs. The goal: get as close as possible
to cloud assistants using only models that run on your own machine — with
tools, web access, a second model that reviews the agent's actions, and an
offline desktop GUI that shows every step.

Meitapo adapts to the hardware it runs on, from a 2017 laptop with no usable
GPU to multi-GPU workstations and Apple Silicon.

> Status: early. Hardware detection, model planning, model downloads and
> running models with llama.cpp work. The agent itself is next (roadmap below).

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/meitapo hw                    # what this machine has
.venv/bin/meitapo plan                  # which models to run here, and why
.venv/bin/meitapo engine install        # llama.cpp build for this hardware
.venv/bin/meitapo models pull --plan    # download the planned models
.venv/bin/meitapo bench                 # measure real speed; plans use it from now on
.venv/bin/meitapo serve                 # chat in the browser + OpenAI-compatible API
.venv/bin/pytest
```

Other useful commands:

```bash
meitapo plan --speed fast|balanced|quality       # trade model strength for speed
meitapo plan --profile tests/fixtures/profiles/workstation_rtx4090_64gb.json
meitapo models show unsloth/Qwen3.6-35B-A3B-GGUF # quants in any GGUF repo
meitapo models show <repo> --quant Q4_K_M        # read the header remotely, print a catalog entry
meitapo models import ~/Downloads/some-model.gguf
meitapo serve --model qwen3-0.6b
```

Data lives in `~/.local/share/meitapo` (Linux; set `MEITAPO_HOME` to move it):
models, llama.cpp builds, logs and speed calibration.

## How planning works

1. **Detect** CPU (cores, AVX2/NEON…), RAM, GPUs (vendor, VRAM, driver, usable
   backends: CUDA, ROCm, Metal, Vulkan), unified memory, and free disk.
   Driver problems are reported (e.g. an NVIDIA GPU on `nouveau` has no CUDA).
2. **Know the models.** The catalog (`catalog/models.toml`) and installed
   models; architecture comes from GGUF headers, read even remotely, so
   hybrid models (attention + SSM layers) and MoE are costed correctly.
3. **Budget** free RAM and VRAM, keeping a reserve for the OS and other apps.
4. **Fit** every model × quantisation × context size × KV-cache type:
   fully on GPU, split by layers between GPU and CPU, or CPU only.
5. **Estimate speed** at 4K tokens of context in use (an agent mid-task):
   generation = weights read at weight bandwidth + KV cache read at
   attention bandwidth; prompt processing = compute rate / active params.
   `meitapo bench` measures all three on this machine.
6. **Choose** the strongest main model that reaches the speed target, then a
   small *guard* model for checking risky actions, then a *reviewer* from a
   different model family — each only if memory and speed allow. Otherwise
   the guard falls back to the main model or to rules, and the reviewer to the
   main model with a fresh context.

The planner is a pure function, so it is tested against fixture profiles of
hardware we do not own (`tests/fixtures/profiles/`).

## Layout

```
src/meitapo/
  hardware/     detection: types.py (data), probes.py (parsers), detect.py
  catalog/      model specs, models.toml (seed data), memory estimates
  models/       GGUF header reader, Hugging Face client, local model store
  engines/      llama.cpp install, llama-server process, benchmark
  planner/      budget, fitting, speed model, role allocation
  calibration.py  measured speeds per machine
  download.py   resumable, checksum-verified downloads
  cli/          command-line interface
tests/          unit tests, fixture hardware profiles, fake llama-server
```

## Roadmap

1. ✅ Hardware profile, model catalog, planner
2. ✅ Model downloads and import, llama.cpp install and serving, benchmark
3. Agent core: tool calls constrained by JSON schema, prompt-cache-friendly
   context, event log, offline GUI
4. Tools: web search and reading, files, sandboxed shell
5. Guard (before actions) and review loop (after tasks)
6. Context management, memory between sessions, document search
7. Coding-agent toolset on the same core
8. Evals to measure whether changes actually help; refresh the catalog with
   current models
