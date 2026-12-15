"""Instructions the user gives the model: their own, written in the settings, and a
project's, kept in its folder (AGENTS.md, the file several coding agents read, or
CLAUDE.md). They say what the model cannot find out: how the project is built and
tested, its style, what never to touch.

They go into the system prompt, so they hold for the whole chat. The app reads them when
a task starts, not at every step: a model that edits AGENTS.md mid-task would otherwise
change the prompt's prefix and the cache would start over (minutes on a CPU). Their
share of the context comes from the model's context size, never a fixed length: a long
file is cut at a line, and the model is told where the rest is, to read it when needed.

A project file is read only from the project's own folder and never through a link to
a place the model may not use (secrets, Meitapo's data): it is shown to the model.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from meitapo.agent.workspace import PathError, Policy

FILES = ("AGENTS.md", "CLAUDE.md")  # the first that exists is the project's
USER_LENGTH = 4000  # characters of the user's own instructions (the settings field)
SHARE = 8  # instructions take at most 1/SHARE of the context
CHARS_PER_TOKEN = 3  # English text; other languages take more tokens per character
SMALLEST_CONTEXT = 8192  # when the context is unknown: the smallest a plan gives


@dataclass(frozen=True)
class ProjectFile:
    path: Path
    shown: str  # the path as the model writes it
    text: str  # what fits, cut at a line
    lines: int  # lines in the whole file
    kept: int  # lines in `text`


def budget(context: int) -> int:
    """Characters the instructions may take, from the model's context size (tokens)."""
    return max(context, SMALLEST_CONTEXT) // SHARE * CHARS_PER_TOKEN


def find(folder: Path, policy: Policy, names: tuple[str, ...] = FILES) -> Path | None:
    """The project's instruction file, if it has one the model may read."""
    try:
        root = policy.locate(str(folder))
    except PathError:
        return None
    for name in names:
        try:
            real = policy.locate(str(root / name))
        except PathError:
            continue  # a link to secrets or to Meitapo's data
        if real.is_file() and real.is_relative_to(root):
            return real
    return None


def read(folder: Path, policy: Policy, limit: int, names: tuple[str, ...] = FILES) -> ProjectFile | None:
    path = find(folder, policy, names)
    if path is None:
        return None
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > limit:
            break
        kept.append(line)
        size += len(line) + 1
    return ProjectFile(path, policy.show(path), "\n".join(kept).strip(), len(lines), len(kept))


MEMORY = (".meitapo/memory.md",)  # what earlier tasks learned about the project: the model adds, the user approves


def memory(folder: Path, policy: Policy, limit: int) -> str:
    """The project's memory as the model is told it, read when a task starts: what earlier
    tasks found out, or, when there is none yet, when and where to save what this one learns."""
    found = read(folder, policy, limit, MEMORY)
    if found is None:
        return (
            "This project has no memory yet. When this task learns a fact a later task in the project will need "
            f"(how it runs or is tested, where a thing lives), save it in {MEMORY[0]} with write_file; "
            "the user approves the change."
        )
    if not found.text:
        return f"The project's memory is in {found.shown}: read it with read_file before you start."
    text = (
        f"The project's memory, from {found.shown}: what earlier tasks found out about this project. Keep it short. "
        "Add a fact a later task will need with an edit (the user approves it); remove what turns out wrong.\n"
        f"{found.text}"
    )
    if found.kept < found.lines:
        text += (
            f"\n({found.path.name} goes on for {found.lines - found.kept} more lines, from line {found.kept + 1}: "
            "read them with read_file when the task needs them.)"
        )
    return text


def section(user: str, project: ProjectFile | None) -> str:
    """The part of the system prompt with the instructions (empty when there are none)."""
    parts = []
    if user.strip():
        parts.append(f"The user's instructions, follow them:\n{user.strip()}")
    if project is not None and not project.text and project.lines > project.kept:
        parts.append(f"The project's instructions are in {project.shown}: read them with read_file before you start.")
    elif project is not None and project.text:
        text = f"The project's instructions, from {project.shown}, follow them:\n{project.text}"
        if project.kept < project.lines:
            text += (
                f"\n({project.path.name} goes on for {project.lines - project.kept} more lines, from line "
                f"{project.kept + 1}: read them with read_file when the task needs them.)"
            )
        parts.append(text)
    return "\n\n".join(parts)
