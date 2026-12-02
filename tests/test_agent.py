from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeError, ChangeLog
from meitapo.agent.tools import Toolbox, system_prompt
from meitapo.agent.workspace import PathError, Workspace, display, names, resolve
from meitapo.app.chat import Chat, ChatService, history
from meitapo.app.events import EventBus


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def hello():\n    return 'hi'\n")
    (root / "notes.txt").write_text("buy milk\ncall mom\n")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]\n")
    (tmp_path / "secret.txt").write_text("password")
    return root


def ws(path: Path, access: str = "write") -> tuple[Workspace, ...]:
    return (Workspace(path=str(path), access=access),)


# --- paths --------------------------------------------------------------------------------


def test_paths_resolve_inside_the_shared_folder(project: Path):
    shared = ws(project)
    assert resolve(shared, "project/notes.txt")[1] == project / "notes.txt"
    assert resolve(shared, "src/app.py")[1] == project / "src" / "app.py"  # one folder: prefix optional
    assert resolve(shared, str(project / "notes.txt"))[1] == project / "notes.txt"
    assert display(shared, project / "src" / "app.py") == "project/src/app.py"


@pytest.mark.parametrize("path", ["../secret.txt", "project/../secret.txt", "/etc/passwd", "~/.bashrc"])
def test_paths_cannot_leave_the_shared_folder(project: Path, path: str):
    with pytest.raises(PathError):
        resolve(ws(project), path)


def test_symlinks_cannot_leave_the_shared_folder(project: Path):
    (project / "escape").symlink_to(project.parent / "secret.txt")
    with pytest.raises(PathError):
        resolve(ws(project), "escape")


def test_writing_needs_write_access_and_never_touches_git(project: Path):
    with pytest.raises(PathError, match="read-only"):
        resolve(ws(project, "read"), "notes.txt", write=True)
    with pytest.raises(PathError, match="version-control"):
        resolve(ws(project), ".git/config", write=True)
    assert resolve(ws(project, "read"), ".git/config")[1].name == "config"  # reading is fine


def test_several_folders_need_the_folder_name(tmp_path: Path):
    a, b = tmp_path / "x" / "docs", tmp_path / "y" / "docs"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    shared = (Workspace(path=str(a)), Workspace(path=str(b)))
    assert list(names(shared)) == ["docs", "docs-2"]
    assert resolve(shared, "docs-2/f.txt")[1] == b / "f.txt"
    with pytest.raises(PathError, match="folder name"):
        resolve(shared, "f.txt")


# --- tools --------------------------------------------------------------------------------


def toolbox(project: Path, tmp_path: Path, access: str = "write") -> Toolbox:
    return Toolbox(ws(project, access), ChangeLog(tmp_path / "changes"), "chat1")


def test_reading_tools(project: Path, tmp_path: Path):
    box = toolbox(project, tmp_path)
    listing = box.run("list_dir", '{"path": "project"}').output
    assert listing.splitlines()[1:4] == [".git/", "src/", "notes.txt  (18 B)"]
    read = box.run("read_file", '{"path": "project/src/app.py"}').output
    assert read.startswith("project/src/app.py — lines 1-2 of 2") and "return 'hi'" in read
    assert box.run("search_files", '{"text": "MILK", "path": "project"}').output == "project/notes.txt:1: buy milk"


def test_reading_long_files_in_pages(project: Path, tmp_path: Path):
    (project / "long.txt").write_text("".join(f"line {i}\n" for i in range(1, 701)))
    box = toolbox(project, tmp_path)
    first = box.run("read_file", '{"path": "long.txt"}').output
    assert "lines 1-300 of 700" in first and first.endswith("[more: read_file with start_line=301]")
    assert "line 301" in box.run("read_file", '{"path": "long.txt", "start_line": 301}').output


def test_bad_calls_come_back_as_errors_for_the_model(project: Path, tmp_path: Path):
    (project / "image.png").write_bytes(b"\x89PNG\0\0\0")
    box = toolbox(project, tmp_path)
    for name, args in [
        ("read_file", '{"path": "image.png"}'),
        ("read_file", '{"path": "missing.txt"}'),
        ("read_file", "not json"),
        ("delete_everything", "{}"),
        ("read_file", '{"path": "../secret.txt"}'),
        ("edit_file", '{"path": "notes.txt", "old_text": "nope", "new_text": "x"}'),
    ]:
        result = box.run(name, args)
        assert result.failed and result.output.startswith("Error:"), (name, result.output)


def test_writes_are_only_proposed(project: Path, tmp_path: Path):
    box = toolbox(project, tmp_path)
    edit = box.run("edit_file", '{"path": "notes.txt", "old_text": "buy milk", "new_text": "buy bread"}')
    assert edit.change is not None and edit.change.status == "pending"
    assert (project / "notes.txt").read_text() == "buy milk\ncall mom\n"  # untouched until approved
    assert "-buy milk" in edit.change.diff and "+buy bread" in edit.change.diff
    new = box.run("write_file", '{"path": "todo.md", "content": "# Todo\\n"}')
    assert new.change.before is None and new.change.summary() == {"added": 1, "removed": 0, "new_file": True}
    same = box.run("write_file", '{"path": "notes.txt", "content": "buy milk\\ncall mom\\n"}')
    assert same.change is None and same.output.startswith("No change")
    assert box.run("edit_file", '{"path": "notes.txt", "old_text": "\\n", "new_text": ""}').failed  # ambiguous


def test_read_only_folders_refuse_writes(project: Path, tmp_path: Path):
    result = toolbox(project, tmp_path, "read").run("write_file", '{"path": "x.txt", "content": "y"}')
    assert result.failed and "read-only" in result.output


# --- changes ------------------------------------------------------------------------------


def test_apply_and_undo(project: Path, tmp_path: Path):
    log = ChangeLog(tmp_path / "changes")
    target = project / "notes.txt"
    change = log.propose("c", target, "project/notes.txt", "new text\n")
    log.apply(change.id)
    assert target.read_text() == "new text\n"
    log.undo(change.id)
    assert target.read_text() == "buy milk\ncall mom\n"
    with pytest.raises(ChangeError):
        log.undo(change.id)


def test_undo_of_a_new_file_deletes_it(project: Path, tmp_path: Path):
    log = ChangeLog(tmp_path / "changes")
    target = project / "new" / "file.txt"
    change = log.apply(log.propose("c", target, "project/new/file.txt", "hello").id)
    assert target.read_text() == "hello"
    log.undo(change.id)
    assert not target.exists()


def test_nothing_overwrites_someone_elses_edit(project: Path, tmp_path: Path):
    log = ChangeLog(tmp_path / "changes")
    target = project / "notes.txt"
    stale = log.propose("c", target, "project/notes.txt", "mine")
    target.write_text("edited meanwhile")
    with pytest.raises(ChangeError, match="changed after"):
        log.apply(stale.id)
    assert target.read_text() == "edited meanwhile" and log.get(stale.id).status == "rejected"

    applied = log.apply(log.propose("c", target, "project/notes.txt", "mine").id)
    target.write_text("edited after us")
    with pytest.raises(ChangeError, match="edited after"):
        log.undo(applied.id)
    assert target.read_text() == "edited after us"


# --- the agent loop -----------------------------------------------------------------------------


def sse(*deltas: dict) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def edit_call(arguments: dict) -> dict:
    return {"tool_calls": [{"index": 0, "id": "call1", "function": {"name": "edit_file", "arguments": json.dumps(arguments)}}]}


class Scripted:
    """A model server that answers each request with the next scripted reply."""

    def __init__(self, *replies: bytes) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, content=self.replies.pop(0))


def agent(project: Path, tmp_path: Path, server: Scripted) -> ChatService:
    return ChatService(
        EventBus(),
        lambda: "http://model",
        root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        workspaces=lambda: ws(project),
        changes=ChangeLog(tmp_path / "changes"),
    )


async def wait_for_approval(service: ChatService, call_id: str = "call1") -> None:
    for _ in range(200):
        if call_id in service._approvals:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("no approval was requested")


def run_with_decision(project: Path, tmp_path: Path, approve: bool | None) -> tuple[Chat, Scripted]:
    server = Scripted(
        sse({"content": "I'll fix it."}, edit_call({"path": "notes.txt", "old_text": "buy milk", "new_text": "buy bread"})),
        sse({"content": "Done."}),
    )
    service = agent(project, tmp_path, server)

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "change milk to bread")
        await wait_for_approval(service)
        if approve is None:
            service.stop(chat.id)
        else:
            service.decide(chat.id, "call1", approve)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    return asyncio.run(scenario()), server


def test_an_approved_change_is_written_and_the_model_continues(project: Path, tmp_path: Path):
    chat, server = run_with_decision(project, tmp_path, approve=True)
    assert (project / "notes.txt").read_text() == "buy bread\ncall mom\n"
    first, second = server.requests
    assert first["tools"] and first["messages"][0]["role"] == "system"
    assert "project/ (read and write)" in first["messages"][0]["content"]
    # the second request repeats the first one exactly, then appends: the prompt cache stays valid
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][-1]["role"] == "tool" and "Applied to project/notes.txt" in second["messages"][-1]["content"]
    call = chat.messages[1].tool_calls[0]
    assert call.status == "done" and call.change.status == "applied"
    assert chat.messages[-1].content == "Done."


def test_a_rejected_change_is_not_written(project: Path, tmp_path: Path):
    chat, server = run_with_decision(project, tmp_path, approve=False)
    assert (project / "notes.txt").read_text() == "buy milk\ncall mom\n"
    assert server.requests[1]["messages"][-1]["content"] == "The user rejected this change."
    assert chat.messages[1].tool_calls[0].change.status == "rejected"


def test_stop_while_waiting_rejects_the_change(project: Path, tmp_path: Path):
    chat, server = run_with_decision(project, tmp_path, approve=None)
    assert (project / "notes.txt").read_text() == "buy milk\ncall mom\n"
    assert len(server.requests) == 1
    assert chat.messages[1].tool_calls[0].status == "rejected"


def test_undo_from_the_chat(project: Path, tmp_path: Path):
    chat, _ = run_with_decision(project, tmp_path, approve=True)
    service = ChatService(EventBus(), lambda: None, root=tmp_path / "chats", changes=ChangeLog(tmp_path / "changes"))
    change_id = chat.messages[1].tool_calls[0].change.id
    service.undo(chat.id, change_id)
    assert (project / "notes.txt").read_text() == "buy milk\ncall mom\n"
    assert service.get(chat.id).messages[1].tool_calls[0].change.status == "undone"


def test_no_shared_folders_means_no_tools(project: Path, tmp_path: Path):
    chat = Chat()
    assert history(chat, ()) == []
    assert "project/" in system_prompt(ws(project))


# --- the API ------------------------------------------------------------------------------------


def test_shared_folders_are_validated(tmp_path: Path, project: Path):
    from test_app import ORIGIN, _app

    from meitapo.app.server import TOKEN_HEADER

    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        put = lambda folders: client.put("/api/workspaces", headers=headers, json={"workspaces": folders})  # noqa: E731
        assert put([{"path": str(project), "access": "write"}]).json()["workspaces"][0]["access"] == "write"
        assert put([{"path": str(project / "nope"), "access": "read"}]).status_code == 400
        assert put([{"path": str(Path.home()), "access": "read"}]).status_code == 400
        assert put([{"path": "relative/path", "access": "read"}]).status_code == 400
        assert client.post("/api/chats/x/tools/y", headers=headers, json={"approve": True}).status_code == 409
