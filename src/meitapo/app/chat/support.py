"""Small helpers of the chat service: the parts of a project a task looks at, the outcome of a task, cleaned-up facts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import AbstractContextManager, suppress
from pathlib import Path, PurePath
from typing import Any

from meitapo import running, secretfiles
from meitapo.agent import facts, guided, permissions, toolchains
from meitapo.agent.loops import newest_sentences
from meitapo.agent.tools import LANGUAGES
from meitapo.app.chat.calls import _CODE, _TOOL_WORD
from meitapo.app.chat.models import Chat, Message, Stats, ToolCall
from meitapo.app.chat.notes import LOOP_EVERY, REPEAT_PROBE
from meitapo.app.reviewer import Helper
from meitapo.app.tasks import Task


log = logging.getLogger(__name__)


async def _entered(session: AbstractContextManager[Helper | None]) -> Helper | None:
    """Open a review session in a thread. A stop meanwhile (the user's, or the computer's
    sleep, or both) waits for it to open and closes it: left open, its reviewer would keep
    the GPU and the main model, which made way for it, would never run again."""
    entering = asyncio.ensure_future(asyncio.to_thread(session.__enter__))
    try:
        return await asyncio.shield(entering)
    except asyncio.CancelledError:
        with suppress(asyncio.CancelledError):
            await _settled(entering)
        if not entering.cancelled() and entering.exception() is None:
            try:
                await _closed(session)
            except asyncio.CancelledError:
                pass  # the stop is raised below
            except Exception as exc:  # the runtime says what this means for the model
                log.warning("the review session did not close: %s", exc)
        raise


async def _closed(session: AbstractContextManager[Helper | None]) -> None:
    """Close a review session in a thread, waited for through any stop of the task (the
    stop is raised after it); its failure is raised."""
    closing = asyncio.ensure_future(asyncio.to_thread(session.__exit__, None, None, None))
    await _settled(closing)
    closing.result()


async def _settled(future: asyncio.Future[Any]) -> None:
    """Until `future` is done, through any stop of the task awaiting it; a stop meanwhile
    is raised after (never lost)."""
    stopped = False
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            stopped = True  # it still ends, and is waited for
        except Exception:
            break  # it failed: the caller reads its result
    if stopped:
        raise asyncio.CancelledError


def _outcome(chat: Chat, task: Task) -> str:
    """How a finished task ended, from what it left in the chat."""
    start = next((i for i, m in enumerate(chat.messages) if m.id == task.message_id), None)
    after = chat.messages[start + 1 :] if start is not None else []
    last = next((m for m in reversed(after) if m.role == "assistant"), None)
    if last is None or last.status == "error":
        return "error"
    if last.status == "stopped" and not last.repeat:
        return "stopped"
    if last.kind == "question":
        return "asked"
    reasons = [m.detail.get("reason") for m in after if m.role == "note" and m.kind == "stuck"]
    if "review_failed" in reasons[-1:]:
        return "rejected"  # the words say what the supervisor still finds
    if "check_failed" in reasons:
        return "reported"  # the words say a check still fails
    return "answered"


def _inside(folder: str, path: str) -> str:
    """A path the model gave, relative to the project folder unless it is absolute."""
    return path if path.startswith(("/", "~")) else f"{folder.rstrip('/')}/{path}"


def _listing(root: Path) -> list[str]:
    """The project's files two levels deep, relative to it: enough to tell its toolchain."""
    try:
        return [p.relative_to(root).as_posix() for p in [*root.glob("*"), *root.glob("*/*")] if p.is_file()][:500]
    except OSError:
        return []


_RECIPES = (*facts.COMPOSE_FILES, "Dockerfile", "Containerfile")


def _diagnosis_files(root: Path, written: dict[str, str], output: str, command: str, manifest: str = "") -> dict[str, str]:
    """What the model sees when diagnosing, as it is on disk now, the most telling first (only the first may
    fit): the files the failure names, the last named first; the ones the command names (`app.main:app` is
    app/main.py); those this task wrote; then the other code files (a failing test names only itself, while
    the bug is in the code it tests). For a command that starts containers, the files that describe them come first,
    with the `manifest` of the packages an image installs."""
    code = [path.relative_to(root).as_posix() for path in facts.code_files(root)]
    paths_at = facts.named_files(output, root)  # by a path in a container, too
    named = {relative: max(_named_at(output, relative, root), paths_at.get(relative, -1)) for relative in code}
    entries = [r for r in code if _named_at(command, r, root) >= 0 or (r.endswith(".py") and _module_in(command, r))]
    recipes = [name for name in (*_RECIPES, manifest) if name and (root / name).is_file()]
    recipes = recipes if permissions.runs(command, running.PROGRAMS) else []
    paths = recipes + sorted((r for r in code if named[r] >= 0), key=lambda r: -named[r]) + entries + list(written) + code
    files = {}
    for relative in list(dict.fromkeys(paths))[:8]:
        text = _read_text(root / relative) if not relative.startswith(("/", "~")) else None
        if text is not None or relative in written:
            files[relative] = text if text is not None else written[relative]
    return files


def _with_sample(root: Path, files: dict[str, str]) -> dict[str, str]:
    """The project's sample of its settings (`.env.example`) among the files to diagnose, second: after the file the
    failure names, before the rest. The line to change is in it, and a model not shown it changes packages instead."""
    sample = secretfiles.sample_for(root / ".env")
    text = _read_text(sample) if sample is not None else None
    if sample is None or text is None:
        return files
    items = list(files.items())
    items.insert(1, (sample.relative_to(root).as_posix(), text))
    return dict(items)


def _named_at(text: str, relative: str, root: PurePath) -> int:
    """Where `text` last names the project's file, or -1: by its whole path, by its path in the project, or by
    the end of that path (from a folder of the project, or the bare name), never as the end of another file's
    path (a library's `middleware/base.py` is not the project's `repositories/base.py`)."""
    text = text.replace("\\", "/")  # a Windows traceback's
    parts = relative.split("/")
    alone = r"(?<![\w./-])(?:\./)?"
    ends = (alone + re.escape("/".join(parts[n:])) for n in range(len(parts)))
    patterns = (re.escape(f"{root.as_posix()}/{relative}"), *ends)
    return max((found.start() for p in patterns for found in re.finditer(p + r"(?![\w-])", text)), default=-1)


def _module_in(command: str, relative: str) -> bool:
    """A Python file the command names as a module: `app.main:app`, `-m tools.serve`."""
    module = re.escape(relative.removesuffix(".py").replace("/", "."))
    return re.search(rf"(?<![\w./-]){module}(?![\w./-])", command) is not None


def _served_before(chat: Chat, command: str) -> bool:
    """A trial in this chat found a server by running this command."""
    return any(
        call.name == "trial_run" and call.command is not None and call.command.command == command
        and call.command.output.startswith("Served at")
        for message in chat.messages for call in message.tool_calls
    )  # fmt: skip


def _failed(call: ToolCall) -> bool:
    """The command ran and exited with an error (not rejected, not timed out)."""
    return call.status == "error" and call.command is not None and call.command.status == "done"


def _read_text(path: Path) -> str | None:
    """A project file's text for the guided steps, or None: not there, or a file of secret values (decision 119),
    whose content no step puts in front of the model."""
    if secretfiles.holds_values(path.name):
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _language_code(language: str | None) -> str:
    """"Ukrainian" -> "uk" (for Wikipedia in the user's language); English otherwise."""
    return next((code for code, name in LANGUAGES.items() if name == language), "en")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _parses(arguments: str) -> bool:
    try:
        json.loads(arguments or "{}")
    except ValueError:
        return False
    return True


def _clip(text: str, limit: int) -> str:
    """At most `limit` characters of a tool's result, marked when cut."""
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n[...]"


# When something was printed, how long it took, how long ago it was: no news in a result that is the same otherwise.
_TIMES = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d\S*|\b\d\d:\d\d(?::\d\d)?(?:[.,]\d+)?\b"
    r"|\b\d+(?:\.\d+)?\s?(?:ms|s|secs?|seconds?|mins?|minutes?|hours?)\b"
)


def _news(output: str) -> str:
    """A result without its times, to tell whether a call made again gave anything new."""
    return _digest(_TIMES.sub("", output))


def _normalized(arguments: str) -> str:
    """A call's arguments in one spelling, to spot the same call made twice."""
    try:
        return json.dumps(json.loads(arguments or "{}"), sort_keys=True, ensure_ascii=False)
    except ValueError:
        return arguments.strip()


def _changed_check(located: Path | None, root: Path, content: str, checks: dict[str, list[str]]) -> str | None:
    """The failed check line that new content for a file drops, or None."""
    if located is None or not checks:
        return None
    try:
        relative = located.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None
    return guided.changed_check(relative, content, checks)


def _edit_texts(call: ToolCall) -> tuple[str, str]:
    """An edit_file call's old_text and new_text."""
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return "", ""
    if not isinstance(args, dict):
        return "", ""
    return str(args.get("old_text") or ""), str(args.get("new_text") or "")


def _edited_content(located: Path, call: ToolCall) -> str | None:
    """What write_file or edit_file would leave in the file, or None (not a file edit,
    or an edit the tool itself will refuse)."""
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return None
    if not isinstance(args, dict):
        return None
    if call.name == "write_file":
        return str(args.get("content") or "")
    if call.name == "edit_file":
        current = _read_text(located)
        old, new = str(args.get("old_text") or ""), str(args.get("new_text") or "")
        if current is None or not old:
            return None
        edited = guided.apply_edit(current, old, new)
        # A text in several places is refused by the edit tool, but each place it is in would
        # change: a failed check's line among them is still a check edit (Qwen3 1.7B repeated
        # such an edit of its check, and was never told that is what it was doing).
        if edited is None and current.count(old) > 1:
            return current.replace(old, new)
        return edited
    return None


def _call_path(call: ToolCall) -> str:
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        return ""
    return str(args.get("path") or "") if isinstance(args, dict) else ""


def _build_request(request: str, call: ToolCall) -> str:
    """What build_project should build: the model's summary, with the user's words."""
    try:
        brief = str((json.loads(call.arguments or "{}") or {}).get("request") or "").strip()
    except (ValueError, AttributeError):
        brief = ""
    return f"{request}\n\n{brief}" if brief and brief not in request else request


def _manifests() -> set[str]:
    return {chain.manifest for chain in toolchains.toolchains() if chain.manifest} | {"pyproject.toml"}


def _build_failure(exc: Exception, answer: Message) -> str:
    """Why the app's build failed and what it left on disk, for the note that ends it."""
    written = [_call_path(c) for c in answer.tool_calls if c.name == "write_file" and c.status == "done"]
    left = f"Files written: {', '.join(p for p in written if p)}." if written else "No file was written."
    return f"The app could not build the project: {exc}. {left} Nothing was run."


def _project_root(path: Path, home: Path) -> Path | None:
    """The project a file belongs to: the nearest folder above it (below home) with a
    dependency manifest or a .git."""
    markers = _manifests() | {".git"}
    for folder in path.parents:
        if folder == home or folder == folder.parent:
            return None
        if any((folder / marker).exists() for marker in markers):
            return folder
    return None


# A tool's name said again and again in words while no call is made: the model tells of
# calls and their results instead of making them (Gemma 4 12B: "Виконую `edit_file`.
# Помилка." over and over, 4480 characters, nothing ran). Naming each tool once, as an
# answer about what Meitapo can do does, is no such thing. `answer` is a plain word.
# Judged when the reply has ended with no call (a preface may name the calls that follow
# it); cut while it streams only far past that, so a long one is not written to the end.
NARRATED_NAMES = 4


NARRATED_CUT = 10


def _narrating(text: str, times: int = NARRATED_NAMES) -> int | None:
    """Where words start telling of calls they do not make (the line where a tool said
    `times` times outside code was first named), or None."""
    seen: dict[str, list[int]] = {}
    code = [m.span() for m in _CODE.finditer(text)]
    for match in _TOOL_WORD.finditer(text):
        if any(a <= match.start() < b for a, b in code):
            continue
        starts = seen.setdefault(match.group(1), [])
        starts.append(match.start())
        if len(starts) >= times:
            return text.rfind("\n", 0, starts[0]) + 1
    return None


def _grew_past(text: str, piece: str) -> bool:
    """Whether the piece just added took `text` past a multiple of LOOP_EVERY characters
    (so a long stream is checked now and then, not at every piece)."""
    return len(text) // LOOP_EVERY != (len(text) - len(piece)) // LOOP_EVERY


def _copied(text: str, earlier: list[str]) -> bool:
    """Whether the newest finished sentences (`newest_sentences`) are word for word in an earlier
    answer (`earlier`: whitespace-flattened)."""
    newest = newest_sentences(text)
    if newest is None:
        return False
    flat = " ".join(newest[1].split())
    return any(flat in e for e in earlier)


def _probe(text: str) -> str:
    """The start of a text, whitespace-insensitive; "" while shorter than the probe."""
    flat = " ".join(text.split())
    return flat[:REPEAT_PROBE] if len(flat) >= REPEAT_PROBE else ""


def _stats(timings: dict) -> Stats:
    prompt = int(timings.get("prompt_n") or 0)
    cached = int(timings.get("cache_n") or 0)
    generated = int(timings.get("predicted_n") or 0)
    return Stats(
        prompt_tokens=prompt,
        cached_tokens=cached,
        generated_tokens=generated,
        prefill_tps=timings.get("prompt_per_second") if prompt else None,
        decode_tps=timings.get("predicted_per_second") if generated else None,
        context_used=prompt + cached + generated,
    )
