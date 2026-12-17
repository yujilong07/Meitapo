"""Tool calls the model wrote as text, in the formats models use, and the words cleaned of the markup they leak."""

from __future__ import annotations

import json
import re
from pathlib import Path

from meitapo.agent import facts, mcp, plan as taskplan, structured
from meitapo.agent.tools import CONTROL_TOOLS, LANGUAGE_REMINDERS, STEP_SPECS, TOOL_SPECS


_KNOWN_TOOLS = {spec["function"]["name"] for spec in TOOL_SPECS} | CONTROL_TOOLS | {taskplan.TOOL}


_RUNS = ("run_command:", "trial_run:")  # repeat keys of calls that run the code


_TOOL_WORD = re.compile(r"(?<![\w-])(" + "|".join(sorted(n for n in _KNOWN_TOOLS if "_" in n)) + r")(?![\w-])")


def _known_tool(name: str) -> bool:
    """One of Meitapo's tools, or an MCP server's (whether the task has it is said when run)."""
    return name in _KNOWN_TOOLS or name.startswith(mcp.PREFIX)


# A tool call written as text, in the formats models use. Hermes/Qwen: <tool_call>{json}
# </tool_call>; Gemma 4: <|tool_call>call:NAME{key:<|"|>text<|"|>}<tool_call|>; and bare
# JSON {"name": ..., "arguments": ...} (Qwen3 1.7B, when the server did not take it as a call).
_TOOL_TEXT = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.DOTALL)


_GEMMA_CALL = re.compile(r"<\|tool_call>\s*call:([\w-]+)\s*(.*?)\s*(?:<tool_call\|>|\Z)", re.DOTALL)


_GEMMA_STRING = re.compile(r'<\|"\|>(.*?)<\|"\|>', re.DOTALL)


_JSON_CALL_START = re.compile(r'\{\s*"name"\s*:')


# A tag named after a tool, in any case, `-` or `_`: <list_dir>~/x</list_dir>, <List_dir>
# /home/u </List_dir> or <List_dir> alone (Qwen3 1.7B, as its whole answer), <read_file
# path="a.py"/>. Unclosed, it is a call only alone on its line, or as the step's only line
# (cut before its closing tag); in prose it names a tool. `answer` is left to _ANSWER_TAG.
_TAG_OPEN = re.compile(r"<([A-Za-z][\w-]*)((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>")


# A tag shown as code is no call (unless it is the whole step): fences, inline code of any
# number of backticks, an indented block after a blank line.
_CODE = re.compile(
    r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|(`+)[^\n]*?(?<!`)\1(?!`)|(?:\A|\n[ \t]*\n)(?:(?: {4}|\t)[^\n]*(?:\n|\Z))+",
    re.DOTALL,
)


_TAG_ATTRIBUTE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


_PARAMETERS = {spec["function"]["name"]: spec["function"]["parameters"] for spec in STEP_SPECS}


# Keys whose text is what a call written as text meant to say to the user.
_SPOKEN_KEYS = ("text", "answer", "message", "content", "_content", "question")


# The app's turn, written by the model as if it were the app (a tool result it imagines):
# everything from there on is invented.
_INVENTED_TURN = re.compile(r"<tool_response>|<\|im_start\|>|<\|start_header_id\|>|<start_of_turn>", re.DOTALL)


_ANSWER_TAG = re.compile(r"<answer>\s*(.*?)\s*(?:</answer>|\Z)", re.DOTALL)


# A control tool's name alone on a line: the call it meant, written as text (Qwen3 1.7B
# began its words with "answer" when only words were allowed).
_TOOL_NAME_LINE = re.compile(r"^[ \t]*(?:" + "|".join(sorted(CONTROL_TOOLS)) + r")[ \t]*$\n?", re.MULTILINE)


# The app's own reminder at the end of each user message, said back as if it were the
# answer ("Відповідай українською. Я швидко відповідаю...").
_REMINDER_ECHO = re.compile(
    r"^[ \t]*\(?(?:" + "|".join(re.escape(r.strip("()")) for r in LANGUAGE_REMINDERS.values())
    + r"|Reply in [A-Z][a-z]+\.)\)?[ \t]*",
    re.MULTILINE,
)


def _clean(text: str) -> str:
    """Words without the markup models leak into them: <think> tags (even with thinking
    off); a tool call written as text (`_written_calls`): when it is all there is, what it
    meant to say is kept (an answer's text, a question), otherwise it is dropped; an
    <answer> tag's text, which is the answer; a tool result the model imagines (from the
    app's turn marker on); a control tool's name alone on a line; the app's language
    reminder, said back."""
    text = structured.without_thoughts(text)
    invented = _INVENTED_TURN.search(text)
    if invented:
        text = text[: invented.start()]
    calls = _written_calls(text)
    # What is around the calls (a full stop right after one went with it).
    ends = [b + (text[b : b + 1] in (".", ",")) for _, b, _, _ in calls]
    outside = "".join(text[a:b] for a, b in zip([0, *ends], [*(c[0] for c in calls), len(text)], strict=True))
    if calls:
        if outside.strip():
            text = outside
        else:
            text = "\n\n".join(_spoken(args) for _, _, name, args in calls if _spoken(args))
    tagged = _ANSWER_TAG.search(text)
    if tagged and tagged.group(1).strip():
        text = tagged.group(1)
    return _REMINDER_ECHO.sub("", _TOOL_NAME_LINE.sub("", text)).strip()


def _written_calls(text: str) -> list[tuple[int, int, str, dict]]:
    """Tool calls written as text: (start, end, name, arguments), in order. Bare JSON
    counts only with the name of one of Meitapo's tools (a user may ask for JSON)."""
    found: list[tuple[int, int, str, dict]] = []
    for match in _TOOL_TEXT.finditer(text):
        call = _json_call(match.group(1))
        found.append((match.start(), match.end(), *(call or ("", {}))))
    for match in _GEMMA_CALL.finditer(text):
        found.append((match.start(), match.end(), match.group(1), _gemma_arguments(match.group(2))))
    taken = [(a, b) for a, b, _, _ in found]
    for start, end, name, arguments in _tag_calls(text):
        if not any(a < end and start < b for a, b in taken):
            found.append((start, end, name, arguments))
            taken.append((start, end))
    decoder = json.JSONDecoder()
    for match in _JSON_CALL_START.finditer(text):
        if any(a <= match.start() < b for a, b in taken):
            continue
        try:
            value, end = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        call = _json_call(value)
        if call is not None and _known_tool(call[0]) and not any(a < end and match.start() < b for a, b in taken):
            found.append((match.start(), end, *call))
            taken.append((match.start(), end))
    return sorted(found)


def _tag_calls(text: str) -> list[tuple[int, int, str, dict]]:
    """Tool calls written as tags named after a tool (_TAG_OPEN): (start, end, name,
    arguments). The arguments: the tag's attributes, then what is inside it: a JSON
    object, or the one required argument still missing. A tag whose inside fits no
    argument is left as text (making the call would drop what it says)."""
    found: list[tuple[int, int, str, dict]] = []
    code = [m.span() for m in _CODE.finditer(text)]
    position = 0
    while (opening := _TAG_OPEN.search(text, position)) is not None:
        start, position = opening.start(), opening.end()
        name = str(opening.group(1)).lower().replace("-", "_")
        if name == "answer" or name not in _KNOWN_TOOLS:
            continue
        arguments: dict = {m.group(1): m.group(2) if m.group(2) is not None else m.group(3) for m in _TAG_ATTRIBUTE.finditer(opening.group(2))}
        end, body = opening.end(), ""
        if not opening.group(3):  # not <name/>: what is inside, up to </name> before the next <name>
            spelled = "".join("[-_]" if c in "-_" else re.escape(c) for c in name)
            following = re.compile(rf"<{spelled}[\s/>]", re.IGNORECASE).search(text, opening.end())
            limit = following.start() if following else len(text)
            closing = re.compile(rf"</{spelled}\s*>", re.IGNORECASE).search(text, opening.end(), limit)
            if closing is not None:
                body, end = text[opening.end() : closing.start()].strip(), closing.end()
            else:  # unclosed: alone on its line, or the step's only line (its argument after it)
                line_start = text.rfind("\n", 0, start) + 1
                line_end = len(text) if (n := text.find("\n", end)) < 0 else n
                if text[line_start:start].strip():
                    continue  # in prose: it names a tool
                if text[end:line_end].strip():
                    if text[:line_start].strip() or text[line_end:].strip():
                        continue
                    body, end = text[end:line_end].strip(), line_end
        whole = not text[:start].strip() and not text[end:].strip()
        if any(a <= start < b for a, b in code) and not whole:
            continue
        if body:
            fitted = _tag_arguments(name, arguments, body)
            if fitted is None:
                position = end  # left as text, with what is inside it
                continue
            arguments = fitted
        found.append((start, end, name, arguments))
        position = end
    return found


def _tag_arguments(name: str, arguments: dict, body: str) -> dict | None:
    """A tag's arguments with what is inside it: a JSON object's, or the first required
    argument still missing (every one given: the inside is extra). None when it fits no
    argument."""
    try:
        value = json.loads(body)
    except ValueError:
        value = body
    if isinstance(value, dict):
        return arguments | (value["arguments"] if isinstance(value.get("arguments"), dict) else value)
    parameters = _PARAMETERS.get(name, {})
    missing = [key for key in parameters.get("required", []) if key not in arguments]
    if not missing:
        return arguments
    kind = parameters["properties"][missing[0]].get("type")
    if kind == "string":
        return arguments | {missing[0]: value if isinstance(value, str) else body}
    if kind == "array" and isinstance(value, list):
        return arguments | {missing[0]: value}
    return None


def _known_facts(root: Path, output: str, contained: bool = False) -> str:
    """What the code defines that a failure's output names, and the settings the failing code reads, after the
    project's outline. `contained`: the failure is a container's."""
    return facts.outline(root) + facts.definitions(output, root) + facts.settings(output, root, contained)


def _json_call(value: str | object) -> tuple[str, dict] | None:
    if isinstance(value, str):
        try:
            value = json.JSONDecoder().raw_decode(value.strip())[0]
        except ValueError:
            return None
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        return None
    arguments = value.get("arguments", value.get("parameters", {}))
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            arguments = {}
    return value["name"], arguments if isinstance(arguments, dict) else {}


def _gemma_arguments(body: str) -> dict:
    """Gemma 4's arguments, `{key:<|"|>text<|"|>,n:3}`, as a dict ({} if unreadable)."""
    strings: list[str] = []

    def hold(match: re.Match[str]) -> str:
        strings.append(match.group(1))
        return json.dumps(f"\x00{len(strings) - 1}")

    shaped = re.sub(r"([{,]\s*)([A-Za-z_][\w-]*)\s*:", r'\1"\2":', _GEMMA_STRING.sub(hold, body.strip() or "{}"))
    try:
        value = json.loads(shaped)
    except ValueError:
        return {}

    def back(item: object) -> object:
        if isinstance(item, str) and item.startswith("\x00") and item[1:].isdigit():
            return strings[int(item[1:])]
        if isinstance(item, dict):
            return {k: back(v) for k, v in item.items()}
        if isinstance(item, list):
            return [back(v) for v in item]
        return item

    value = back(value)
    return value if isinstance(value, dict) else {}


def _spoken(arguments: dict) -> str:
    return next((arguments[k].strip() for k in _SPOKEN_KEYS if isinstance(arguments.get(k), str)), "")


def _leaked_call(text: str) -> tuple[str, dict] | None:
    """A step that is only a tool call written as text (the server did not parse it): the
    call it is, so it is made. Not `answer`: its text is the answer (`_clean`)."""
    text = structured.without_thoughts(text)
    calls = _written_calls(text)
    if len(calls) != 1:
        return None
    start, end, name, arguments = calls[0]
    if (text[:start] + text[end:]).strip() or name == "answer" or not _known_tool(name):
        return None
    return name, arguments


def _tail(text: str, lines: int) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])
