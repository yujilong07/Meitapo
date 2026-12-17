"""A commit explained by the model: what it is given (the message and as much of the diff as there is room
for, never a secret file's content) and the question asked. Pure: app/explainer.py asks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from meitapo.history import Detail, FileChange
from meitapo.review.diff import is_generated

LEAST = 200  # characters: less of a file's diff than this shows nothing
MOST_NAMED = 200  # files listed by name
MESSAGE_LENGTH = 2000  # characters of the commit's message
MESSAGE_SHARE = 8  # ... and at most this part of the room
NAMES_SHARE = 4  # the files' names take at most this part of it: the rest of many files are only counted
NAME_EXTRA = 10  # characters around a name: a dash, a header's marks
SMALL = 30  # changed lines: one file changed by no more than this is explained in a few sentences
# Why the model gets nothing of a file's diff, as it is told.
WHY = {
    "secret": "it may hold secrets",
    "binary": "binary",
    "generated": "generated, not written by hand",
    "big": "too big",
    "no_text": "no text changed",
    "room": "no room for it",
}


@dataclass(frozen=True)
class Asked:
    """What the model is asked, in one language."""

    about: str
    short: str  # the shape of the answer to a small change
    long: str  # ... and to any other
    rules: str
    last: str  # said after the diff: small models follow the last instruction best


# Asked in the reply's own language: instructed in English, Qwen3 1.7B answered a big English diff in
# English, whatever the instruction said.
ASKED = {
    "en": Asked(
        about=(
            "You explain one change of a git repository to its programmer, who already sees the files and the "
            "diff. Use only what the commit message and the diff show: do not guess a reason or an effect they "
            "do not show, and say so when the reason is not shown."
        ),
        short=(
            "Answer in one short paragraph of two or three sentences, without a list: what is different now, "
            "and why if it is shown."
        ),
        long=(
            "Answer in Markdown:\n"
            "- first, two to four sentences: what the change does as a whole, and why if it is shown;\n"
            "- then at most six short bullet points, one for each thing that now behaves differently (not one "
            "for each file: the programmer sees the files);\n"
            "- last, only if the diff shows one: what to check (a behaviour removed, a risk, something unfinished)."
        ),
        rules=(
            "Say each thing once. Do not copy the diff. In it, lines that start with - were removed and lines "
            "that start with + were added. Write in English."
        ),
        last="Write in English.",
    ),
    "uk": Asked(
        about=(
            "Ти пояснюєш одну зміну в git-репозиторії програмістові, який і сам бачить файли та diff. Спирайся "
            "лише на те, що видно з повідомлення коміту й diff: не вигадуй причин і наслідків, а якщо причину "
            "не видно, так і скажи."
        ),
        short=(
            "Відповідай одним коротким абзацом із двох-трьох речень, без списку: що тепер інакше і навіщо, "
            "якщо це видно."
        ),
        long=(
            "Відповідай у Markdown:\n"
            "- спершу два-чотири речення: що робить зміна в цілому і навіщо, якщо це видно;\n"
            "- потім щонайбільше шість коротких пунктів, по одному на кожну річ, що тепер поводиться інакше "
            "(не по пункту на файл: файли програміст бачить);\n"
            "- наприкінці, лише якщо це видно з diff: що перевірити (прибрану поведінку, ризик, щось незакінчене)."
        ),
        rules=(
            "Кажи кожну річ один раз. Не копіюй diff. У ньому рядки з «-» прибрано, рядки з «+» додано. "
            "Пиши українською мовою."
        ),
        last="Відповідай тільки українською мовою, хоча коміт і diff написані англійською.",
    ),
}


@dataclass(frozen=True)
class Given:
    file: FileChange
    patch: str = ""  # what the model gets of its diff
    why: str = ""  # why none of it: a key of WHY
    cut: bool = False  # only its beginning
    named: bool = True  # False: there was no room even for its name


def _kept_back(file: FileChange) -> str:
    """Why nothing of this file's diff is given, whatever the room."""
    if file.secret:
        return "secret"
    if file.binary:
        return "binary"
    if is_generated(file.path):
        return "generated"
    if file.omitted:
        return "big"
    return "" if file.patch else "no_text"


def fit(files: Sequence[FileChange], room: int) -> tuple[Given, ...]:
    """What the model gets of each file, `room` characters in all, the files' names included: the small diffs
    whole, and what they leave is shared by the bigger ones, each cut at a line's end."""
    given: dict[int, Given] = {}
    names = room // NAMES_SHARE
    for i, file in enumerate(files):
        cost = len(_named(file)) + NAME_EXTRA
        named = i < MOST_NAMED and cost <= names
        if named:
            names -= cost
            room -= cost
        why = _kept_back(file)
        if why or not named:
            given[i] = Given(file, why=why or "room", named=named)
    waiting = sorted((i for i in range(len(files)) if i not in given), key=lambda i: len(files[i].patch))
    for n, i in enumerate(waiting):
        file = files[i]
        share = room // (len(waiting) - n)
        patch = file.patch
        if len(patch) > share:
            patch = patch[: patch.rfind("\n", 0, share + 1)] if share >= LEAST and "\n" in patch[:share] else ""
        if not patch:
            given[i] = Given(file, why="room")
            continue
        room -= len(patch)
        given[i] = Given(file, patch, cut=file.truncated or len(patch) < len(file.patch))
    return tuple(given[i] for i in range(len(files)))


def request(detail: Detail, language: str, room: int) -> tuple[list[dict], tuple[Given, ...]]:
    """The messages, with `room` characters for the commit's message, the files' names and their diffs; and
    what they hold of each file."""
    detail = detail.model_copy(update={"message": detail.message[: min(MESSAGE_LENGTH, room // MESSAGE_SHARE)]})
    given = fit(detail.files, room - len(detail.message))
    return messages(detail, given, language), given


def messages(detail: Detail, given: Sequence[Given], language: str) -> list[dict]:
    """The request: what is asked (system), and the change (user)."""
    asked = ASKED[language]
    shape = asked.short if _small(detail) else asked.long
    system = "\n".join((asked.about, shape, asked.rules))
    if detail.hash:
        parts = [f"Commit message:\n{detail.message[:MESSAGE_LENGTH]}"]
    else:
        parts = ["These are changes not committed yet: there is no commit message."]
    # A file whose diff is given is named over it, once: from a list of files a small model copies its answer.
    listed = [f"- {_named(g.file)}: {WHY[g.why]}" for g in given if g.named and not g.patch]
    if more := sum(not g.named for g in given) + detail.more_files:
        listed.append(f"- and {more} more files")
    for g in given:
        if g.patch:
            parts.append(f"--- {_named(g.file)}{', only its beginning' if g.cut else ''}\n{g.patch}")
    if listed:
        parts.append("Also changed, their diff not shown:\n" + "\n".join(listed))
    parts.append(asked.last)
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(parts)}]


def _small(detail: Detail) -> bool:
    """Whether there is nothing to list: asked for a list anyway, a small model repeats itself."""
    if len(detail.files) != 1 or detail.more_files:
        return False
    return detail.files[0].additions + detail.files[0].deletions <= SMALL


def _named(file: FileChange) -> str:
    renamed = f", was {file.old_path}" if file.old_path else ""
    return f"{file.path} ({file.status}{renamed})"  # no line counts: the model copied them out as its answer
