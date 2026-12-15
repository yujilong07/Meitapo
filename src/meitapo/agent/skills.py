"""Skills: a project's short guides for one kind of work (a release, a migration, a checklist
for reviews), kept as files in .meitapo/skills/ in the project's folder.

Only a list reaches the system prompt: each skill's name and its one-line description, so
the prompt stays short and cached (decision 48). When a task is that kind of work, the
model reads the skill's file with read_file, the way it reads any project file. A skill is
the user's file: the model never writes one here unless the user approves the change.

A file is a skill when it is a .md file directly in the folder, inside the project, and not
a link to secrets or to Meitapo's data. Its description is its first non-empty line, without
the leading "#".
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from meitapo.agent.workspace import PathError, Policy

FOLDER = ".meitapo/skills"
SUFFIX = ".md"
MAX_SKILLS = 20  # listed in the prompt; more are said to be there, not listed
DESCRIPTION_LENGTH = 120  # characters of a skill's first line


@dataclass(frozen=True)
class Skill:
    name: str  # the file's name without its suffix
    shown: str  # the file's path as the model writes it
    description: str


def describe(text: str) -> str:
    """The first non-empty line of a skill, without markup, cut to DESCRIPTION_LENGTH."""
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line if len(line) <= DESCRIPTION_LENGTH else line[: DESCRIPTION_LENGTH - 1].rstrip() + "…"
    return ""


def find(folder: Path, policy: Policy) -> list[Skill]:
    """The project's skills, by name. Nothing when the project has no skill folder."""
    try:
        root = policy.locate(str(folder))
        skills_dir = policy.locate(str(root / FOLDER))
    except PathError:
        return []
    if not skills_dir.is_dir() or not skills_dir.is_relative_to(root):
        return []
    skills: list[Skill] = []
    for path in sorted(skills_dir.glob(f"*{SUFFIX}")):
        try:
            real = policy.locate(str(path))
        except PathError:
            continue  # a link to secrets or to Meitapo's data
        if not (real.is_file() and real.is_relative_to(root)):
            continue
        try:
            text = real.read_text(errors="replace")
        except OSError:
            continue
        skills.append(Skill(path.name[: -len(SUFFIX)], policy.show(real), describe(text)))
    return skills


def section(folder: Path, policy: Policy, limit: int) -> str:
    """The part of the system prompt that lists the skills, within `limit` characters ("" when
    there are none). What does not fit is said to be in the folder, not silently left out."""
    skills = find(folder, policy)
    if not skills:
        return ""
    header = (
        "Skills in this project: guides for one kind of work. "
        "When a task is that kind of work, read the skill with read_file first."
    )
    lines = [header]
    used = len(header)
    listed = 0
    for skill in skills[:MAX_SKILLS]:
        line = f"- {skill.name}: {skill.description} ({skill.shown})"
        if used + len(line) + 1 > limit:
            break
        lines.append(line)
        used += len(line) + 1
        listed += 1
    rest = len(skills) - listed
    if rest:
        folder_shown = Path(skills[0].shown).parent.as_posix()
        lines.append(f"({rest} more skills are in {folder_shown}; list them with list_dir when a task needs one.)")
    return "\n".join(lines)
