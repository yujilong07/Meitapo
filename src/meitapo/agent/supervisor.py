"""The supervisor: a review of a task's work with a fresh context, after the work and its
check, before the result.

The model that did the work judges it poorly: it has its own plan and words in front of
it, and a small model calls a stub "implemented". Delegatus (which runs Claude Code and
Codex) gets its quality from a separate reviewer that sees only the request and the
change, and from a verifier of the builder's claims; a failed review goes back to the
builder, and a new reviewer looks again. Meitapo does the same with the one local model:
the review is a separate request, without the chat, so nothing of the work's reasoning
leaks into the judgement.

The reviewer is shown the user's requests, the project's instructions, the files the task
changed (whole when new, as a diff when they existed) with what `codecheck` finds in them,
the project's file list, and the model's last words. It answers in a fixed form: the
requirements the requests set and whether the files meet each; each claim of the last
words, confirmed or wrong; problems with file, line, severity and the fix. Requirements
come first so a small model goes through them one by one instead of skimming.

The verdict is the app's, from that form: a requirement not met, a wrong claim or a
problem of severity P0-P2 blocks; P3 and unconfirmed claims are notes.

A finding is a claim too. Gemma 4 12B, reviewing its own model's work, reported a P0
"syntax error" in a file that parsed, twice; the model chased it until the same step was
refused. The app states what it read (each Python file parses, or where it does not), and
a finding of kind "syntax" in a file the app parsed is dismissed: kept in the form, never
sent to the model.

With a task contract (agent/contract.py) the requirements are its items, written from the
request before the work: the reviewer gives each item's number and status and adds none.
An item the requests do not ask for ("the code is not changed" for a repair, from a small
model's contract) is marked not_asked and does not block.
Qwen3.5 2B, reviewing its own model's work, took a requirement from the model's words
("the function returns `;`") and the model broke the code to meet it.

So is a finding whose quoted line is not in the file. Qwen3 1.7B, reviewing a fix that
had passed its check, reported the old line `sum(numbers) / (len(numbers) - 1)` as still
there; the model "fixed" the working code after it and broke it. Each finding copies its
line (`code`), and the app looks for it in the file as it is now.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from meitapo.agent import codecheck, structured
from meitapo.agent.changes import unified_diff

SHARE = 0.6  # of the model's context the review's prompt may take
CHARS_PER_TOKEN = 3
SMALLEST_CONTEXT = 8192
ANSWER_TOKENS = 1600
BLOCKING = ("P0", "P1", "P2")
KINDS = ("syntax", "import", "stub", "logic", "safety", "rule", "other")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "requirements": {
            "type": "array",
            "maxItems": 24,
            "items": {
                "type": "object",
                "properties": {
                    "requirement": {"type": "string"},
                    "status": {"type": "string", "enum": ["done", "partial", "missing", "wrong"]},
                    "where": {"type": "string"},
                },
                "required": ["requirement", "status", "where"],
            },
        },
        "claims": {
            "type": "array",
            "maxItems": 10,
            "items": {
                "type": "object",
                "properties": {
                    "claim": {"type": "string"},
                    "label": {"type": "string", "enum": ["confirmed", "wrong", "unconfirmed"]},
                    "evidence": {"type": "string"},
                },
                "required": ["claim", "label", "evidence"],
            },
        },
        "findings": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["P0", "P1", "P2", "P3"]},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "code": {"type": "string"},
                    "problem": {"type": "string"},
                    "fix": {"type": "string"},
                },
                "required": ["severity", "kind", "file", "line", "code", "problem", "fix"],
            },
        },
    },
    "required": ["requirements", "claims", "findings"],
}

# With a contract: each requirement is one of its items, by number (the app keeps the text).
CONTRACT_SCHEMA = {
    **SCHEMA,
    "properties": {
        **SCHEMA["properties"],
        "requirements": {
            "type": "array",
            "maxItems": 24,
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "integer", "minimum": 1},
                    "status": {"type": "string", "enum": ["done", "partial", "missing", "wrong", "not_asked"]},
                    "where": {"type": "string"},
                },
                "required": ["item", "status", "where"],
            },
        },
    },
}
CONTRACT_RULE = (
    "\nThe task has a contract: numbered items, written from the request before the work. requirements: "
    "one entry per contract item, in order: item is its number; add no requirement of your own, and take "
    "none from the assistant's words. status not_asked: the item is not what the requests ask (the contract "
    "got it wrong); it is then not checked."
)

SYSTEM = (
    "You review another assistant's work on a software task. You see the user's requests, the project's "
    "instructions, the files the work changed, and the assistant's last words; nothing else. Judge only "
    "from these files.\n"
    "requirements: what the latest request asks for, read with the earlier requests (\"continue\" means the "
    "next part of the earlier work; \"all of it\" means all). One short line each, in the requests' order; "
    "status: done (the files do it), partial, missing, or wrong; where: file:line, or empty.\n"
    "claims: each thing the last words say was done; label: confirmed (the files show it), wrong (they "
    "show otherwise), unconfirmed (cannot be told from them); evidence: file:line or what is missing.\n"
    "findings: defects in the changed files: code that cannot run, imports of what does not exist, stubs "
    "or fixed values where logic is required, wrong logic, unsafe code, a rule of the instructions broken. "
    "severity: P0 breaks everything, P1 a requirement or a crash, P2 a real bug, P3 a minor note. kind: "
    "syntax (the file cannot be parsed), import, stub, logic, safety, rule, or other. file and line as "
    "shown; code: that line copied exactly from the file as shown; problem: what is wrong; fix: what to change. Lines marked \"read by the app\" are facts.\n"
    "Do not report style or wishes. An empty list is a fine answer when nothing is wrong."
)


@dataclass(frozen=True)
class Changed:
    path: Path
    shown: str  # as the model and the user see it
    before: str | None  # None: the task created it


@dataclass
class Review:
    requirements: list[dict] = field(default_factory=list)
    claims: list[dict] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    unseen: list[str] = field(default_factory=list)  # changed files that did not fit
    dismissed: list[dict] = field(default_factory=list)  # findings the app's own reading contradicts
    by: str = ""  # the stronger model that reviewed (app/reviewer.py); "": the main model

    @property
    def blocking(self) -> bool:
        return bool(self.unmet or self.wrong or self.problems)

    @property
    def unmet(self) -> list[dict]:
        return [r for r in self.requirements if r.get("status") in ("partial", "missing", "wrong")]

    @property
    def wrong(self) -> list[dict]:
        return [c for c in self.claims if c.get("label") == "wrong"]

    @property
    def problems(self) -> list[dict]:
        return [f for f in self.findings if f.get("severity") in BLOCKING]

    def view(self) -> dict:
        """For the interface: the whole form, and what blocks."""
        return {
            "requirements": self.requirements, "claims": self.claims, "findings": self.findings,
            "unseen": self.unseen, "blocking": self.blocking, "dismissed": self.dismissed, "by": self.by,
        }  # fmt: skip

    def note(self) -> str:
        """What the model is told when the review blocks: each item, and what to do."""
        lines = [
            "[Meitapo] Note from the app: a review of this task's work found what is not done yet. The reviewer "
            "was a separate check that saw only the requests, the project's instructions and the changed files."
        ]
        if self.unmet:
            lines.append("Requirements not met:")
            lines += [f"- {r['requirement']} ({r['status']}){_at(r.get('where'))}" for r in self.unmet]
        if self.problems:
            lines.append("Problems:")
            lines += [
                f"- [{f['severity']}] {f['file']}:{f['line']}: {f['problem']} Fix: {f['fix']}" for f in self.problems
            ]
        if self.wrong:
            lines.append("Claims in your reply that the files do not show:")
            lines += [f"- \"{c['claim']}\": {c['evidence']}" for c in self.wrong]
        lines.append(
            "Fix each one with the tools. If one is wrong, say why with evidence from the files. Then reply in "
            "words with what you changed."
        )
        return "\n".join(lines)

    def summary(self) -> str:
        """What is left after the last round, for the note that ends the attempts."""
        items = [f"{r['requirement']} ({r['status']})" for r in self.unmet]
        items += [f"{f['file']}:{f['line']}: {f['problem']}" for f in self.problems]
        items += [f"\"{c['claim']}\" is not what the files show" for c in self.wrong]
        return "; ".join(items)


def _at(where: str | None) -> str:
    return f" at {where}" if where else ""


def budget(context: int) -> int:
    """Characters the review's prompt may take, from the model's context size."""
    return int(max(context, SMALLEST_CONTEXT) * SHARE * CHARS_PER_TOKEN)


def prompt(
    requests: list[str], rules: str, changed: list[Changed], listing: list[str], words: str, top: Path, limit: int,
    plan: str = "", contract: tuple[str, ...] = (), repair: str = "",
) -> tuple[str, list[str]]:
    """The reviewer's user message, within `limit` characters, and the changed files that
    did not fit (named, never silently left out). `plan`: the assistant's checklist as it
    left it (agent/plan.py): each step it marked done is one more claim to check. `repair`:
    the command of the check that showed the problem, when the task is a repair: "fix
    check.py" asks for the code it runs to be fixed, which a reviewer read as a mistake
    (Gemma 4 12B on py-average)."""
    head = ["Requests, oldest first:"]
    head += [f"--- request {n}\n{text.strip()}" for n, text in enumerate(requests, 1)]
    if repair:
        head.append(
            f"This task is a repair. The check that showed the problem: `{repair}`. It is repaired by changing "
            "the code that check runs until it passes; the check's own assertions are the measure and stay as "
            "they were."
        )
    if contract:
        head.append("The task's contract (what must be true when it is done):\n" + "\n".join(
            f"{n}. {item}" for n, item in enumerate(contract, 1)
        ))  # fmt: skip
    if rules:
        head.append(f"Project instructions:\n{rules}")
    if listing:
        head.append("Files in the project:\n" + "\n".join(listing[:200]))
    tail = f"The assistant's last words:\n{words.strip() or '(none)'}"
    if plan:
        tail += f"\n\nThe assistant's plan as it left it ([x] it says done, [ ] not done):\n{plan}"
    text = "\n\n".join(head)
    room = limit - len(text) - len(tail) - 200
    parts, unseen = [], []
    for item in changed:
        body = _body(item, top)
        if len(body) > room:
            unseen.append(item.shown)
            continue
        parts.append(body)
        room -= len(body)
    files = "Files the work changed:\n\n" + "\n\n".join(parts) if parts else "Files the work changed: none shown."
    if unseen:
        files += "\nChanged but not shown (too long for this review): " + ", ".join(unseen)
    return f"{text}\n\n{files}\n\n{tail}", unseen


def _body(item: Changed, top: Path) -> str:
    try:
        now = item.path.read_text(errors="replace")
    except OSError:
        return f"=== {item.shown}: deleted"
    found = codecheck.problems(item.path, now, top)
    facts = "".join(f"\n(read by the app: {p})" for p in found)
    if parses(item.path):
        facts += "\n(read by the app: it parses, with no syntax error)"
    if item.before is None:
        numbered = "\n".join(f"{n:4} {line}" for n, line in enumerate(now.splitlines(), 1))
        return f"=== {item.shown} (new){facts}\n{numbered}"
    return f"=== {item.shown} (changed){facts}\n{unified_diff(item.shown, item.before, now)}"


def parses(path: Path) -> bool:
    """The file is Python and parses as it is now (other languages: not known)."""
    if path.suffix != ".py":
        return False
    try:
        compile(path.read_text(errors="replace"), str(path), "exec", dont_inherit=True, flags=0x400)  # PyCF_ONLY_AST
    except (OSError, SyntaxError, ValueError):
        return False
    return True


async def review(
    client: httpx.AsyncClient, base_url: str, message: str, unseen: list[str], language: str | None,
    parsed: frozenset[str] = frozenset(), texts: dict[str, str] | None = None, contract: tuple[str, ...] = (),
) -> Review:
    """One review. Raises structured.StructuredError when no usable form came back.
    `parsed`: changed files (as shown) the app parsed without a syntax error; `texts`:
    the changed files as they are now (as shown -> content), for the quoted lines;
    `contract`: the task's contract items, the only requirements there are."""
    system = SYSTEM + (CONTRACT_RULE if contract else "")
    system += f"\nWrite requirement, evidence, problem and fix in {language}." if language else ""
    text = await structured.ask_json(
        client, base_url, [{"role": "system", "content": system}, {"role": "user", "content": message}],
        ANSWER_TOKENS, CONTRACT_SCHEMA if contract else SCHEMA, temperature=0.1,
    )  # fmt: skip
    try:
        data = json.loads(text)
    except ValueError:
        raise structured.StructuredError("the review was not valid JSON") from None
    if not isinstance(data, dict):
        raise structured.StructuredError("the review was not a form")
    found = Review(
        requirements=(
            _contract_items(data.get("requirements"), contract) if contract
            else _items(data.get("requirements"), ("requirement", "status", "where"))
        ),
        claims=_items(data.get("claims"), ("claim", "label", "evidence")),
        findings=_items(data.get("findings"), ("severity", "file", "line", "problem", "fix", "kind", "code")),
        unseen=unseen,
    )
    found.dismissed = [
        f for f in found.findings
        if (f.get("kind") == "syntax" and _names(f.get("file"), parsed)) or _misquoted(f, texts or {})
    ]  # fmt: skip
    found.findings = [f for f in found.findings if f not in found.dismissed]
    return found


def _contract_items(value: object, contract: tuple[str, ...]) -> list[dict]:
    """The reviewer's verdict on each contract item, with the item's own text. An item it
    gave no verdict on is not judged (not blocking); a number past the contract is dropped."""
    judged: dict[int, dict] = {}
    for entry in _items(value, ("item", "status", "where")):
        try:
            n = int(entry["item"])  # every entry has its keys (_items)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(contract) and n not in judged:
            judged[n] = {"requirement": contract[n - 1], "status": entry.get("status"), "where": entry.get("where", "")}
    return [judged[n] for n in sorted(judged)]


def _misquoted(finding: dict, texts: dict[str, str]) -> bool:
    """The finding quotes a line that is not in the file it names (as the file is now)."""
    quoted = " ".join(str(finding.get("code") or "").split())
    if not quoted:
        return False  # nothing to check against
    for shown, text in texts.items():
        if _names(finding.get("file"), frozenset((shown,))):
            return quoted not in " ".join(text.split())
    return False  # a file the app did not give: cannot tell


def _names(file: object, shown: frozenset[str]) -> bool:
    """`file`, as the reviewer wrote it (often relative), names one of `shown`."""
    name = str(file or "").strip().lstrip("./")
    return bool(name) and any(s == name or s.endswith("/" + name) for s in shown)


def _items(value: object, keys: tuple[str, ...]) -> list[dict]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if isinstance(item, dict) and all(k in item for k in keys[:2]):
            out.append({k: item.get(k, "" if k != "line" else 0) for k in keys})
    return out
