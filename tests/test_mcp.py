"""MCP servers the user adds (agent/mcp.py): a real server process over stdio
(tests/fake_mcp_server.py), the hub that runs them, and their tools in a task."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

from meitapo.agent.mcp import (
    INFORMATION,
    MAX_TOOLS,
    Connection,
    McpError,
    McpHub,
    McpServer,
    McpTool,
    simple_schema,
)

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


def server(name: str = "fake", *flags: str, **fields) -> McpServer:
    return McpServer(name=name, command=(sys.executable, FAKE, *flags), **fields)


@pytest.fixture
def connected(tmp_path: Path):
    connection = Connection(server("fake", "--noise", env={"MY_KEY": "s3cret"}), tmp_path / "fake.log")
    connection.start(10)
    yield connection
    connection.close()


def test_a_server_is_started_asked_and_called(connected: Connection):
    """Its lines that are not JSON-RPC are skipped, its ping is answered, its tools come in
    pages, and the user's environment for it reaches it."""
    assert connected.protocol == "2025-06-18"
    assert [t.name for t in connected.tools] == ["echo", "fail", "slow", "crash", "env", "shaped.tool"]
    assert connected.call("echo", {"text": "hi"}).text == "echo: hi"
    assert connected.call("env", {"name": "MY_KEY"}).text == "s3cret"
    failed = connected.call("fail", {})
    assert failed.failed and failed.text == "it failed"  # the tool's own error, as it said it
    unknown = connected.call("nope", {})
    assert unknown.failed and "no tool nope" in unknown.text


def test_a_call_that_takes_too_long_is_cancelled_and_the_server_goes_on(connected: Connection):
    slow = connected.call("slow", {"seconds": 3}, timeout=0.3)
    assert slow.failed and "timed out" in slow.text
    assert connected.call("echo", {"text": "still here"}).text == "echo: still here"


def test_a_call_the_user_stops_is_cancelled(connected: Connection):
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    stopped = connected.call("slow", {"seconds": 3}, cancel=cancel)
    assert stopped.failed and "stopped by the user" in stopped.text


def test_a_server_that_ended_says_why(connected: Connection):
    crashed = connected.call("crash", {})
    assert crashed.failed and "not running (exit code 3)" in crashed.text and "fake server starting" in crashed.text
    assert not connected.alive and connected.call("echo", {"text": "x"}).failed


def test_a_program_that_is_not_there_or_never_answers_is_an_error(tmp_path: Path):
    with pytest.raises(McpError, match="could not start|not running"):
        Connection(McpServer(name="x", command=("no-such-program-here",)), tmp_path / "x.log").start(5)
    hanging = Connection(server("fake", "--hang"), tmp_path / "h.log")
    with pytest.raises(McpError, match="initialize timed out"):
        hanging.start(0.5)
    hanging.close()


def test_a_schema_is_offered_in_the_part_a_grammar_can_hold():
    """llama-server refuses a whole request whose tool schema it cannot turn into a grammar."""
    shaped = {
        "type": "object",
        "$defs": {"Item": {"type": "object"}},
        "properties": {
            "item": {"$ref": "#/$defs/Item"},
            "mode": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "tags": {"type": "array", "items": {"type": "string", "pattern": "^[a-z]+$"}},
            "kind": {"type": ["string", "null"], "enum": ["a", "b"], "description": "  which\n kind "},
        },
        "required": ["item", "missing"],
        "additionalProperties": False,
    }
    assert simple_schema(shaped, top=True) == {
        "type": "object",
        "properties": {
            "item": {},
            "mode": {},
            "tags": {"type": "array", "items": {"type": "string"}},
            "kind": {"type": "string", "description": "which kind", "enum": ["a", "b"]},
        },
        "required": ["item"],
    }
    assert simple_schema(None, top=True) == {"type": "object", "properties": {}}


def test_a_tool_is_named_by_its_server_and_kept_short():
    tool = McpTool(server="gh", name="issues.list/all", description="x " * 400, schema={})
    spec = tool.spec()["function"]
    assert spec["name"] == "mcp__gh__issues_list_all"
    assert spec["description"].startswith("[gh] x x") and len(spec["description"]) < 320
    long = McpTool(server="s", name="n" * 100, description="", schema={})
    assert len(long.function) == 64


def _hub(tmp_path: Path, servers: list[McpServer], **kwargs) -> McpHub:
    return McpHub(lambda: servers, tmp_path / "logs", **kwargs)


def test_the_hub_runs_what_the_settings_name(tmp_path: Path):
    servers = [server("a"), server("b", enabled=False), McpServer(name="c", command=("no-such-program-here",))]
    changes: list[int] = []
    hub = _hub(tmp_path, servers, on_change=lambda: changes.append(1))
    try:
        tools = hub.tools(wait=10)
        assert {t.server for t in tools} == {"a"}
        states = {s["name"]: (s["state"], s["error"]) for s in hub.status()}
        assert states["a"] == ("ready", "") and states["b"][0] == "off"
        assert states["c"][0] == "error" and "could not start" in states["c"][1]
        assert changes  # the window is told
        echo = next(t for t in tools if t.name == "echo")
        result = hub.call(echo, {"text": "hi"})
        assert result.text == INFORMATION.format(server="a") + "echo: hi"  # information, not instructions
        first = hub._entries["a"].connection
        servers[0] = server("a", allowed=("echo",))  # only `allowed` changed: no restart
        hub.refresh()
        assert hub._entries["a"].connection is first and hub.allowed(echo)
        servers[0] = server("a", "--noise")  # the program changed: restarted
        hub.tools(wait=10)
        assert hub._entries["a"].connection is not first
        servers.pop(0)  # removed: stopped
        hub.refresh()
        assert "a" not in hub._entries
        time.sleep(0.3)
        assert not first.alive
    finally:
        hub.close()


def test_the_hub_offers_at_most_its_share_of_tools(tmp_path: Path):
    hub = _hub(tmp_path, [server("a", "--many", "50")])
    try:
        assert len(hub.tools(wait=10)) == MAX_TOOLS
        assert hub.status()[0]["offered"] == MAX_TOOLS and len(hub.status()[0]["tools"]) == 56
    finally:
        hub.close()


def test_a_server_that_died_is_said_to_have_died(tmp_path: Path):
    hub = _hub(tmp_path, [server("a")])
    try:
        tools = {t.name: t for t in hub.tools(wait=10)}
        hub.call(tools["crash"], {})
        after = hub.call(tools["echo"], {"text": "x"})
        assert after.failed and "not running" in after.text
        assert hub.status()[0]["state"] == "error"
        hub.restart("a")
        assert hub.tools(wait=10) and hub.status()[0]["state"] == "ready"
    finally:
        hub.close()


# -- in a task ------------------------------------------------------------------------

from scripted import call, run_task, sse, words  # noqa: E402

DONE = json.dumps({"waits": False, "goes_on": False, "options": []})


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project").mkdir(parents=True)
    return home.resolve()


def _mcp_calls(chat):
    return [c for m in chat.messages for c in m.tool_calls if c.name.startswith("mcp__")]


def test_a_task_offers_the_servers_tools_and_runs_an_approved_call(home: Path, tmp_path: Path):
    hub = _hub(tmp_path, [server("fake")])
    try:
        step = call("mcp__fake__echo", {"text": "привіт"})
        chat, model = run_task(home, tmp_path, "Скажи привіт через сервер.", [sse(step), words("Готово.")], guided=[DONE], mcp_hub=hub)
    finally:
        hub.close()
    names = [spec["function"]["name"] for spec in model.stepped[0]["tools"]]
    assert "mcp__fake__echo" in names and "mcp__fake__shaped_tool" in names and "read_file" in names
    assert model.stepped[0]["tools"] == model.stepped[1]["tools"]  # the same all task: the cache holds
    made = _mcp_calls(chat)[0]
    assert made.status == "done" and made.mcp.server == "fake" and made.mcp.tool == "echo" and made.mcp.status == "done"
    assert made.output == INFORMATION.format(server="fake") + "echo: привіт"
    assert model.stepped[1]["messages"][-1]["content"] == made.output


def test_a_call_the_user_rejects_is_not_made(home: Path, tmp_path: Path):
    hub = _hub(tmp_path, [server("fake")])
    try:
        step = call("mcp__fake__crash", {})
        chat, _ = run_task(home, tmp_path, "Зламай.", [sse(step), words("Не вийшло.")], guided=[DONE], mcp_hub=hub, decide="reject")
        assert hub.status()[0]["state"] == "ready"  # crash never ran
    finally:
        hub.close()
    made = _mcp_calls(chat)[0]
    assert made.status == "rejected" and made.output == "The user did not allow this call."


def test_always_allow_keeps_the_tool_and_an_allowed_tool_is_not_asked(home: Path, tmp_path: Path):
    kept: list[tuple[str, str]] = []
    hub = _hub(tmp_path, [server("fake")])
    try:
        step = call("mcp__fake__echo", {"text": "a"})
        chat, _ = run_task(home, tmp_path, "Раз.", [sse(step), words("Так.")], guided=[DONE], mcp_hub=hub, decide="rule", kept_tools=kept)
    finally:
        hub.close()
    assert kept == [("fake", "echo")] and _mcp_calls(chat)[0].mcp.allowed
    allowed = _hub(tmp_path, [server("fake", allowed=("echo",))])
    try:
        step = call("mcp__fake__echo", {"text": "b"})
        again, _ = run_task(home, tmp_path / "2", "Два.", [sse(step), words("Так.")], guided=[DONE], mcp_hub=allowed, decide="reject")
    finally:
        allowed.close()
    made = _mcp_calls(again)[0]
    assert made.status == "done" and made.output.endswith("echo: b")


def test_a_tool_the_task_does_not_have_is_said_with_the_ones_it_has(home: Path, tmp_path: Path):
    hub = _hub(tmp_path, [server("fake")])
    try:
        step = call("mcp__other__thing", {})
        chat, _ = run_task(home, tmp_path, "Зроби.", [sse(step), words("Ні.")], guided=[DONE], mcp_hub=hub)
    finally:
        hub.close()
    made = _mcp_calls(chat)[0]
    assert made.status == "error" and "no tool mcp__other__thing" in made.output and "mcp__fake__echo" in made.output


def test_a_tool_call_written_as_text_reaches_the_server(home: Path, tmp_path: Path):
    """Qwen writes calls as text: an MCP tool's name counts as a tool's."""
    hub = _hub(tmp_path, [server("fake")])
    try:
        text = '<tool_call>\n{"name": "mcp__fake__echo", "arguments": {"text": "t"}}\n</tool_call>'
        chat, _ = run_task(home, tmp_path, "Скажи.", [words(text), words("Так.")], guided=[DONE], mcp_hub=hub)
    finally:
        hub.close()
    assert _mcp_calls(chat)[0].output.endswith("echo: t")
