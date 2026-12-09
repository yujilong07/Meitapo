"""The task's contract: what must be true when a request is done, written down from the
request before the work, so the work and its review are judged against the same list.

Without one, the reviewer read the requirements from the request after the work, next to
the model's last words, and a small model took them from the words: Qwen3.5 2B, asked what
`greet("Оля")` returns, removed the "!" from the file; its review then required what the
words claimed, and the model broke the code to match. A contract is read from the request
alone: what it asks for, and whether it asks for any change at all.

It is made when the work starts (the first write of a task, or before its review when the
app made the changes), not for every request: a plain answer costs nothing extra, which
matters on a CPU where one more request takes seconds.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from meitapo.agent import structured

TOOL = "task_contract"  # how the contract shows in the task: a step the app made
MAX_ITEMS = 6
ITEM_CHARS = 300  # one condition, as the user may write it
ANSWER_TOKENS = 400
REQUEST_CHARS = 3000  # of the request, from its end (the newest words)

SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {"type": "boolean"},
        "done_when": {"type": "array", "minItems": 1, "maxItems": MAX_ITEMS, "items": {"type": "string"}},
    },
    "required": ["changes", "done_when"],
}

SYSTEM = (
    "You read a user's request to an assistant that can read and change files and run commands. "
    "changes: true when the request asks to create, change, fix, delete or run something; false when it "
    "only asks a question about something (what code does or returns, an explanation, an opinion). "
    "done_when: one to six short statements that are each true when the request is done, taken only "
    "from the request: what must exist, what must run, what output or behaviour it asks for, what must "
    "stay unchanged if it says so. Nothing the request does not ask. For a question, what the answer must "
    "say. Write them in the request's language."
)


@dataclass(frozen=True)
class Contract:
    changes: bool  # the request asks for a change (False: a question)
    done_when: tuple[str, ...]

    def text(self) -> str:
        """As the model and the user see it."""
        lines = ["The task's contract, read from the request before the work. It is done when:"]
        lines += [f"{n}. {item}" for n, item in enumerate(self.done_when, 1)]
        lines.append(
            "Changes to files: asked." if self.changes
            else "Changes to files: none asked (the request asks a question; answer it in words)."
        )  # fmt: skip
        return "\n".join(lines)

    def detail(self) -> dict[str, str]:
        return {"changes": "yes" if self.changes else "no", "done_when": json.dumps(list(self.done_when), ensure_ascii=False)}

    @classmethod
    def from_detail(cls, detail: dict[str, str]) -> Contract | None:
        try:
            items = json.loads(detail.get("done_when", ""))
        except ValueError:
            return None
        if not isinstance(items, list) or "changes" not in detail:
            return None
        return cls(changes=detail["changes"] == "yes", done_when=tuple(str(i) for i in items))


def edited(changes: bool, items: list[str]) -> Contract | None:
    """A contract as the user wrote it: blank and repeated items dropped; None when no
    item is left or there are too many or too long."""
    kept = list(dict.fromkeys(" ".join(str(i).split()) for i in items))
    kept = [i for i in kept if i]
    if not kept or len(kept) > MAX_ITEMS or any(len(i) > ITEM_CHARS for i in kept):
        return None
    return Contract(changes=changes, done_when=tuple(kept))


def parse(text: str) -> Contract:
    """The model's form as a contract. Raises structured.StructuredError when it is none."""
    try:
        data = json.loads(text)
    except ValueError:
        raise structured.StructuredError("the contract was not valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("changes"), bool):
        raise structured.StructuredError("the contract was not a form")
    raw = data.get("done_when")
    items = [" ".join(str(i).split()) for i in raw] if isinstance(raw, list) else []
    items = list(dict.fromkeys(i for i in items if i))[:MAX_ITEMS]
    if not items:
        raise structured.StructuredError("the contract named nothing to be done")
    return Contract(changes=data["changes"], done_when=tuple(items))


async def derive(client: httpx.AsyncClient, base_url: str, request: str) -> Contract:
    """One short request to the model. Raises structured.StructuredError when no usable form came back."""
    text = await structured.ask_json(
        client, base_url,
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": f"Request:\n{request[-REQUEST_CHARS:]}"}],
        ANSWER_TOKENS, SCHEMA, temperature=0.1,
    )  # fmt: skip
    return parse(text)
