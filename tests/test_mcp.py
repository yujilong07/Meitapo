"""MCP servers the user adds (agent/mcp.py): a real server process over stdio
(tests/fake_mcp_server.py), the hub that runs them, and their tools in a task."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from meitapo.app.chat import _not_allowed
from meitapo.agent.mcp import (
    INFORMATION,
    MAX_TOOLS,
    Connection,
    McpError,
    McpHub,
    McpServer,
    McpTool,
    simple_schema,
    split_command,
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
    assert [t.name for t in connected.tools] == ["echo", "fail", "slow", "crash", "env", "child", "shaped.tool"]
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
    other = McpTool(server="s", name="n" * 99 + "m", description="", schema={})
    assert len(other.function) == 64 and other.function != long.function  # cut, still two


def test_a_command_line_is_split_as_its_system_reads_it():
    assert split_command("npx -y '@a/b c'", windows=False) == ["npx", "-y", "@a/b c"]
    typed = '"C:\\Program Files\\nodejs\\npx.cmd" -y srv --root "C:\\My Docs"'
    assert split_command(typed, windows=True) == ["C:\\Program Files\\nodejs\\npx.cmd", "-y", "srv", "--root", "C:\\My Docs"]
    with pytest.raises(ValueError):
        split_command("'open", windows=False)


def test_a_server_whose_output_ended_is_not_waited_for(tmp_path: Path):
    """It closed stdout while still running: the request fails at once, with its words."""
    connection = Connection(server("fake", "--mute"), tmp_path / "m.log")
    began = time.monotonic()
    with pytest.raises(McpError) as caught:
        connection.start(30)
    connection.close()
    assert time.monotonic() - began < 5 and caught.value.code == "mcp.error.ended"
    assert "fake server starting" in caught.value.detail


def test_a_call_on_a_server_being_closed_is_an_error_not_a_crash(connected: Connection):
    assert connected._process is not None and connected._process.stdin is not None
    connected._process.stdin.close()  # as `close()` does from another thread
    result = connected.call("echo", {"text": "x"})
    assert result.failed and "not running" in result.text


def _gone(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return True
    return state == "Z"  # ended, waiting for init to collect it


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_closing_a_server_ends_what_it_started(tmp_path: Path):
    """A launcher (npx, uvx, a shell) runs the real server as its child: it ends too."""
    connection = Connection(server("fake", "--stubborn"), tmp_path / "s.log")
    connection.start(10)
    pid = int(connection.call("child", {}).text)
    assert pid and not _gone(pid)
    connection.close()
    deadline = time.monotonic() + 5
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _gone(pid) and not connection.alive


def test_an_older_refresh_does_not_undo_a_newer_one(tmp_path: Path):
    """Refreshes run from several threads (a task start, the API, startup): the settings one
    read are acted on before another reads them."""
    old, new = McpServer(name="a", command=("old",), enabled=False), McpServer(name="a", command=("new",), enabled=False)
    first_read, release = threading.Event(), threading.Event()
    reads = iter([[old], [new]])

    def servers():
        found = next(reads)
        if found == [old]:
            first_read.set()
            release.wait(5)  # read, then slow: a newer change comes meanwhile
        return found

    hub = McpHub(servers, tmp_path / "logs")
    slow = threading.Thread(target=hub.refresh)
    slow.start()
    first_read.wait(5)
    fast = threading.Thread(target=hub.refresh)
    fast.start()
    time.sleep(0.2)
    release.set()
    slow.join(5)
    fast.join(5)
    assert hub._entries["a"].server.command == ("new",)


def test_tools_that_get_the_same_name_are_offered_once_and_counted_so(tmp_path: Path):
    hub = _hub(tmp_path, [server("a")])
    try:
        hub.tools(wait=10)
        connection = hub._entries["a"].connection
        assert connection is not None
        connection.tools = connection.tools + [McpTool(server="a", name="shaped/tool", description="", schema={})]
        names = [t.function for t in hub.tools(wait=10)]
        assert len(names) == len(set(names)) and hub.status()[0]["offered"] == len(names)
    finally:
        hub.close()


def _hub(tmp_path: Path, servers: list[McpServer], **kwargs) -> McpHub:
    return McpHub(lambda: servers, tmp_path / "logs", **kwargs)


def test_the_hub_runs_what_the_settings_name(tmp_path: Path):
    servers = [server("a"), server("b", enabled=False), McpServer(name="c", command=("no-such-program-here",))]
    changes: list[int] = []
    hub = _hub(tmp_path, servers, on_change=lambda: changes.append(1))
    try:
        tools = hub.tools(wait=10)
        assert {t.server for t in tools} == {"a"}
        states = {s["name"]: (s["state"], s["error_code"], s["error"]) for s in hub.status()}
        assert states["a"] == ("ready", "", "") and states["b"][0] == "off"
        assert states["c"][:2] == ("error", "mcp.error.spawn") and states["c"][2]  # the OS's words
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
        assert hub.status()[0]["offered"] == MAX_TOOLS and len(hub.status()[0]["tools"]) == 57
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
    assert made.status == "rejected" and made.output == _not_allowed("this call")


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


def test_the_same_mcp_call_after_another_is_made_again(home: Path, tmp_path: Path):
    """An MCP tool acts outside the files (a page, an issue): after another call the same
    one may give something new. Right after itself it is a repeat."""
    hub = _hub(tmp_path, [server("fake")])
    try:
        look, act = call("mcp__fake__echo", {"text": "page"}), call("mcp__fake__env", {"name": "X"})
        steps = [sse(look), sse(act), sse(look), sse(look), words("Готово.")]
        chat, _ = run_task(home, tmp_path, "Подивись, натисни, подивись.", steps, guided=[DONE], mcp_hub=hub)
    finally:
        hub.close()
    made = _mcp_calls(chat)
    assert [c.status for c in made] == ["done", "done", "done", "error"]
    assert made[3].output.startswith("Not run again")


def test_a_repair_done_through_an_mcp_tool_counts_as_work(home: Path, tmp_path: Path):
    """The fix was made outside the files (an issue, a database): its words are not pushed
    back with "not done"."""
    hub = _hub(tmp_path, [server("fake")])
    try:
        fix = call("mcp__fake__echo", {"text": "fixed"})
        steps = [sse(fix), words("Виправлено через сервер."), words("Так, виправлено.")]
        chat, _ = run_task(home, tmp_path, "Виправ помилку в записі через сервер.", steps, guided=[DONE, DONE], mcp_hub=hub)
    finally:
        hub.close()
    assert _mcp_calls(chat)[0].status == "done"
    assert [m.detail.get("reason") for m in chat.messages if m.kind == "push"] == []


class _Starting(McpHub):
    """A hub whose servers take long to start."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(lambda: [], tmp_path / "logs")

    def tools(self, wait: float = 10) -> list[McpTool]:
        time.sleep(2)  # still starting when the user stops
        return []


def test_a_stop_while_servers_start_ends_the_task_as_stopped(home: Path, tmp_path: Path):
    from scripted import Model
    from meitapo.app.chat import ChatService
    from meitapo.app.events import EventBus
    from meitapo.agent.changes import ChangeLog
    from meitapo.agent.workspace import Policy, Workspace
    import httpx

    model = Model([words("Так.")], [DONE])
    policy = Policy(home=home, trusted=(Workspace(path=str(home / "project"), access="auto"),), private=())
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
        policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
        mcp_hub=_Starting(tmp_path),
    )  # fmt: skip

    async def scenario():
        chat = service.create()
        service.send(chat.id, "Привіт.")
        await asyncio.sleep(0.3)
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 15)
        return chat

    chat = asyncio.run(scenario())
    assert chat.messages[-1].status == "stopped"
    assert (tmp_path / "chats" / f"{chat.id}.json").exists()  # saved


def test_a_tool_call_written_as_text_reaches_the_server(home: Path, tmp_path: Path):
    """Qwen writes calls as text: an MCP tool's name counts as a tool's."""
    hub = _hub(tmp_path, [server("fake")])
    try:
        text = '<tool_call>\n{"name": "mcp__fake__echo", "arguments": {"text": "t"}}\n</tool_call>'
        chat, _ = run_task(home, tmp_path, "Скажи.", [words(text), words("Так.")], guided=[DONE], mcp_hub=hub)
    finally:
        hub.close()
    assert _mcp_calls(chat)[0].output.endswith("echo: t")
