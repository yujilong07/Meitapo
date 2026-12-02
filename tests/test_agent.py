from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeError, ChangeLog
from meitapo.agent.tools import Command, Toolbox, run_command, system_prompt
from meitapo.agent.workspace import PathError, Policy, Workspace
from meitapo.app.chat import Chat, ChatService, Message, history
from meitapo.app.events import EventBus


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project" / "src").mkdir(parents=True)
    (home / "project" / "src" / "app.py").write_text("def hello():\n    return 'hi'\n")
    (home / "project" / "notes.txt").write_text("buy milk\ncall mom\n")
    (home / "project" / ".git").mkdir()
    (home / "project" / ".git" / "config").write_text("[core]\n")
    (home / "Documents").mkdir()
    (home / "Documents" / "diary.txt").write_text("dear diary\n")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    (tmp_path / "outside.txt").write_text("system file")
    return home


def policy(home: Path, *trusted: tuple[str, str], once: tuple[Path, ...] = ()) -> Policy:
    return Policy(
        home=home,
        trusted=tuple(Workspace(path=str(home / p), access=a) for p, a in trusted),
        granted_once=frozenset(once),
        private=(home / ".local" / "share" / "meitapo",),
    )


# --- the access policy -------------------------------------------------------------------


def test_paths_are_found_however_the_model_writes_them(home: Path):
    p = policy(home)
    for written in ("~/project/notes.txt", "project/notes.txt", str(home / "project" / "notes.txt")):
        assert p.locate(written) == home / "project" / "notes.txt"
    assert p.show(home / "project" / "notes.txt") == "~/project/notes.txt"


@pytest.mark.parametrize("path", ["~/.ssh/id_ed25519", "~/.ssh", "~/.local/share/meitapo/settings.json"])
def test_secrets_and_meitapo_itself_are_never_accessible(home: Path, path: str):
    with pytest.raises(PathError):
        policy(home).locate(path)


def test_symlinks_to_secrets_are_caught(home: Path):
    (home / "project" / "key").symlink_to(home / ".ssh" / "id_ed25519")
    with pytest.raises(PathError):
        policy(home).locate("~/project/key")


def test_reading_asks_outside_trusted_folders(home: Path):
    p = policy(home, ("project", "read"))
    assert p.check_read(home / "project" / "notes.txt") is None
    needed = p.check_read(home / "Documents" / "diary.txt")
    assert needed.folder == home / "Documents" and needed.allow_always
    assert not p.check_read(home).allow_always  # the whole home: only "once"
    assert not p.check_read(home.parent / "outside.txt").allow_always
    assert policy(home, once=(home / "Documents",)).check_read(home / "Documents" / "diary.txt") is None


def test_writing_rules(home: Path):
    p = policy(home, ("project", "auto"))
    assert p.check_write(home / "project" / "new.py") is True  # trusted with "auto": no approval
    assert p.check_write(home / "Documents" / "x.txt") is False  # needs approval
    with pytest.raises(PathError, match="home"):
        p.check_write(home.parent / "outside.txt")
    with pytest.raises(PathError, match="version-control"):
        p.check_write(home / "project" / ".git" / "config")


def test_old_settings_values_are_read_safely():
    assert Workspace.model_validate({"path": "/x", "access": "write"}).access == "read"


# --- tools ----------------------------------------------------------------------------------


def toolbox(home: Path, tmp_path: Path, *trusted: tuple[str, str]) -> Toolbox:
    return Toolbox(policy(home, *trusted), ChangeLog(tmp_path / "changes"), "chat1")


def test_reading_in_a_trusted_folder(home: Path, tmp_path: Path):
    box = toolbox(home, tmp_path, ("project", "read"))
    assert box.run("list_dir", '{"path": "~/project"}').output.splitlines()[1:4] == [".git/", "src/", "notes.txt  (18 B)"]
    assert "return 'hi'" in box.run("read_file", '{"path": "~/project/src/app.py"}').output
    assert box.run("search_files", '{"text": "MILK", "path": "~/project"}').output == "~/project/notes.txt:1: buy milk"
    assert box.run("find_files", '{"pattern": "*.py", "path": "~/project"}').output == "~/project/src/app.py"
    assert box.run("find_files", '{"pattern": "src/*.py", "path": "~/project"}').output == "~/project/src/app.py"


def test_reading_elsewhere_asks_first(home: Path, tmp_path: Path):
    result = toolbox(home, tmp_path).run("read_file", '{"path": "~/Documents/diary.txt"}')
    assert result.access is not None and result.access.folder == home / "Documents" and not result.output


def test_long_files_are_read_in_pages(home: Path, tmp_path: Path):
    (home / "project" / "long.txt").write_text("".join(f"line {i}\n" for i in range(1, 701)))
    box = toolbox(home, tmp_path, ("project", "read"))
    first = box.run("read_file", '{"path": "~/project/long.txt"}').output
    assert "lines 1-300 of 700" in first and first.endswith("[more: read_file with start_line=301]")


def test_bad_calls_come_back_as_errors_for_the_model(home: Path, tmp_path: Path):
    (home / "project" / "image.png").write_bytes(b"\x89PNG\0\0\0")
    box = toolbox(home, tmp_path, ("project", "read"))
    for name, args in [
        ("read_file", '{"path": "~/project/image.png"}'),
        ("read_file", '{"path": "~/project/missing.txt"}'),
        ("read_file", "not json"),
        ("delete_everything", "{}"),
        ("read_file", '{"path": "~/.ssh/id_ed25519"}'),
        ("write_file", f'{{"path": "{home.parent / "outside.txt"}", "content": "x"}}'),
        ("edit_file", '{"path": "~/project/notes.txt", "old_text": "nope", "new_text": "x"}'),
        ("run_command", '{"command": "ls", "cwd": "~/nope"}'),
    ]:
        result = box.run(name, args)
        assert result.failed and result.output.startswith("Error:"), (name, result.output)


def test_writes_wait_for_approval_unless_the_folder_is_auto(home: Path, tmp_path: Path):
    box = toolbox(home, tmp_path, ("project", "auto"))
    proposed = box.run("write_file", '{"path": "~/sublimeproj/hello.py", "content": "print(1)\\n"}')
    assert proposed.change.status == "pending" and not proposed.applied
    assert not (home / "sublimeproj").exists()  # nothing written yet
    auto = box.run("edit_file", '{"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy bread"}')
    assert auto.applied and (home / "project" / "notes.txt").read_text().startswith("buy bread")
    assert auto.output == "Changed ~/project/notes.txt (+1 -1 lines)."


def test_commands_wait_for_approval_then_run(home: Path, tmp_path: Path):
    result = toolbox(home, tmp_path).run("run_command", '{"command": "echo hi && exit 3", "cwd": "~/project"}')
    assert result.command.cwd == home / "project" and result.command.shown_cwd == "~/project"
    code, output = run_command(result.command)
    assert (code, output.strip()) == (3, "hi")


def test_commands_that_hang_are_stopped(home: Path):
    code, _ = run_command(Command(command="sleep 30", cwd=home, shown_cwd="~"), timeout=0.5)
    assert code is None


# --- changes ----------------------------------------------------------------------------------


def test_apply_undo_and_never_overwriting_someone_elses_edit(home: Path, tmp_path: Path):
    log = ChangeLog(tmp_path / "changes")
    target = home / "project" / "notes.txt"
    change = log.apply(log.propose("c", target, "~/project/notes.txt", "mine").id)
    assert target.read_text() == "mine"
    log.undo(change.id)
    assert target.read_text() == "buy milk\ncall mom\n"

    stale = log.propose("c", target, "~/project/notes.txt", "mine")
    target.write_text("edited meanwhile")
    with pytest.raises(ChangeError, match="changed after"):
        log.apply(stale.id)

    new = log.apply(log.propose("c", home / "new" / "f.txt", "~/new/f.txt", "hello").id)
    log.undo(new.id)
    assert not (home / "new" / "f.txt").exists()


# --- the agent loop -----------------------------------------------------------------------------


def sse(*deltas: dict) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def call(name: str, arguments: dict) -> dict:
    return {"tool_calls": [{"index": 0, "id": "call1", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class Scripted:
    """A model server that answers each request with the next scripted reply."""

    def __init__(self, *replies: bytes) -> None:
        self.replies = list(replies)
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return httpx.Response(200, content=self.replies.pop(0))


def run_agent(home: Path, tmp_path: Path, tool_call: dict, decisions: list[str | None], trusted=()) -> tuple[Chat, Scripted, list]:
    server = Scripted(sse({"content": "On it."}, tool_call), sse({"content": "Done."}))
    remembered: list[Path] = []
    service = ChatService(
        EventBus(),
        lambda: "http://model",
        root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home, *trusted),
        trust=remembered.append,
        changes=ChangeLog(tmp_path / "changes"),
    )

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "please")
        for decision in decisions:
            for _ in range(300):
                if "call1" in service._approvals:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("no decision was asked for")
            if decision is None:
                service.stop(chat.id)
            else:
                service.decide(chat.id, "call1", decision)
            await asyncio.sleep(0.05)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    return asyncio.run(scenario()), server, remembered


def test_creating_a_script_in_any_home_folder(home: Path, tmp_path: Path):
    tool = call("write_file", {"path": "~/sublimeproj/hello.py", "content": "print('hi')\n"})
    chat, server, _ = run_agent(home, tmp_path, tool, ["approve"])
    assert (home / "sublimeproj" / "hello.py").read_text() == "print('hi')\n"
    first, second = server.requests
    assert first["tools"] and str(home) in first["messages"][0]["content"]
    assert second["messages"][: len(first["messages"])] == first["messages"]  # the prompt cache stays valid
    assert second["messages"][-1]["content"] == "Created ~/sublimeproj/hello.py (+1 -0 lines)."
    assert chat.messages[1].tool_calls[0].change.status == "applied"


def test_rejected_changes_are_not_written(home: Path, tmp_path: Path):
    tool = call("write_file", {"path": "~/sublimeproj/hello.py", "content": "x"})
    _, server, _ = run_agent(home, tmp_path, tool, ["reject"])
    assert not (home / "sublimeproj").exists()
    assert server.requests[1]["messages"][-1]["content"] == "The user rejected this change."


def test_folder_access_once_or_always(home: Path, tmp_path: Path):
    tool = call("read_file", {"path": "~/Documents/diary.txt"})
    chat, server, remembered = run_agent(home, tmp_path, tool, ["always"])
    assert remembered == [home / "Documents"]
    assert "dear diary" in server.requests[1]["messages"][-1]["content"]
    access = chat.messages[1].tool_calls[0].access
    assert (access.folder, access.status) == ("~/Documents", "always")

    chat, server, remembered = run_agent(home, tmp_path / "2", tool, ["approve"])
    assert remembered == [] and chat.messages[1].tool_calls[0].access.status == "once"


def test_denied_access_tells_the_model(home: Path, tmp_path: Path):
    _, server, _ = run_agent(home, tmp_path, call("list_dir", {"path": "~/Documents"}), ["reject"])
    assert server.requests[1]["messages"][-1]["content"] == "The user did not allow access to ~/Documents."


def test_approved_commands_run_and_report(home: Path, tmp_path: Path):
    tool = call("run_command", {"command": "echo from-shell", "cwd": "~/project"})
    chat, server, _ = run_agent(home, tmp_path, tool, ["approve"])
    assert server.requests[1]["messages"][-1]["content"] == "[exit code 0]\nfrom-shell\n"
    command = chat.messages[1].tool_calls[0].command
    assert (command.status, command.exit_code) == ("done", 0)


def test_stop_while_waiting_rejects(home: Path, tmp_path: Path):
    chat, server, _ = run_agent(home, tmp_path, call("write_file", {"path": "~/x.txt", "content": "x"}), [None])
    assert len(server.requests) == 1 and not (home / "x.txt").exists()
    assert chat.messages[1].tool_calls[0].change.status == "rejected"


def test_undo_from_the_chat(home: Path, tmp_path: Path):
    tool = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy bread"})
    chat, _, _ = run_agent(home, tmp_path, tool, ["approve"], trusted=[("project", "read")])
    service = ChatService(EventBus(), lambda: None, root=tmp_path / "chats", changes=ChangeLog(tmp_path / "changes"))
    service.undo(chat.id, chat.messages[1].tool_calls[0].change.id)
    assert (home / "project" / "notes.txt").read_text() == "buy milk\ncall mom\n"
    assert service.get(chat.id).messages[1].tool_calls[0].change.status == "undone"


def test_answers_use_the_desktop_language(home: Path, monkeypatch):
    from meitapo.agent.tools import system_language

    monkeypatch.setenv("LC_ALL", "")
    monkeypatch.setenv("LC_MESSAGES", "")
    monkeypatch.setenv("LANG", "uk_UA.UTF-8")
    assert system_language() == "Ukrainian"
    assert "Reply in Ukrainian" in system_prompt(policy(home), "Ukrainian")
    assert "the user's language" in system_prompt(policy(home))


def test_without_a_policy_there_are_no_tools(home: Path):
    assert history(Chat(), None) == []
    assert "~" in system_prompt(policy(home))


# --- the API ------------------------------------------------------------------------------------


def test_trusted_folders_are_validated(tmp_path: Path, home: Path):
    from test_app import ORIGIN, _app

    from meitapo.app.server import TOKEN_HEADER

    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        put = lambda folders: client.put("/api/workspaces", headers=headers, json={"workspaces": folders})  # noqa: E731
        assert put([{"path": str(home / "project"), "access": "auto"}]).json()["workspaces"][0]["access"] == "auto"
        assert put([{"path": str(home / "nope"), "access": "read"}]).status_code == 400
        assert put([{"path": str(Path.home()), "access": "read"}]).status_code == 400
        assert client.post("/api/chats/x/tools/y", headers=headers, json={"decision": "approve"}).status_code == 409


def test_an_answer_copied_from_earlier_is_cut_and_the_model_reminded(home: Path, tmp_path: Path):
    refusal = "I cannot change files on your computer because I do not have any access to your file system at all."
    server = Scripted(
        sse({"content": refusal[:50]}, {"content": refusal[50:]}),
        sse({"content": "On it."}, call("write_file", {"path": "~/hi.py", "content": "x"})),
    )
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip
    chat = service.create()
    chat.messages += [Message(role="user", content="write a script"), Message(role="assistant", content=refusal)]

    async def scenario() -> None:
        service.send(chat.id, "try again")
        for _ in range(300):
            if "call1" in service._approvals:
                break
            await asyncio.sleep(0.01)
        service.decide(chat.id, "call1", "reject")
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)

    server.replies.append(sse({"content": "Ok."}))
    asyncio.run(scenario())
    roles = [(m.role, m.repeat) for m in chat.messages]
    assert roles[3:6] == [("assistant", True), ("note", False), ("assistant", False)]
    second = server.requests[1]["messages"]
    assert second[-1]["content"].startswith("[Meitapo]")  # the reminder went to the model
    assert sum(1 for m in second if m.get("content") == refusal) == 1  # the copy was left out


def test_an_announced_but_skipped_action_is_pushed_into_a_tool_call(home: Path, tmp_path: Path):
    server = Scripted(
        sse({"content": "Я створюю простий CRUD для Flask у ~/sublimeproj/."}),  # says it, does nothing
        sse(call("write_file", {"path": "~/sublimeproj/app.py", "content": "x"})),
        sse({"content": "Готово."}),
    )
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "додай простий crud на flask у ~/sublimeproj")  # not "create": free loop
        for _ in range(300):
            if "call1" in service._approvals:
                break
            await asyncio.sleep(0.01)
        service.decide(chat.id, "call1", "approve")
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    chat = asyncio.run(scenario())
    assert [m.role for m in chat.messages][1:4] == ["assistant", "note", "assistant"]
    assert "tool_choice" not in server.requests[0]
    assert server.requests[1]["tool_choice"] == "required"  # the retry must be a tool call
    assert (home / "sublimeproj" / "app.py").read_text() == "x"


def test_plain_answers_are_not_pushed():
    from meitapo.app.chat import _announces_action

    assert _announces_action("Зараз напишу скрипт.")
    assert _announces_action("Let me create the file.")
    assert not _announces_action("Привіт! Чим допомогти?")
    assert not _announces_action("Зараз " + "дуже довга відповідь " * 40)  # long answers are real answers


def test_a_file_task_that_only_looked_around_is_pushed_to_finish(home: Path, tmp_path: Path):
    server = Scripted(
        sse(call("list_dir", {"path": "~/project"})),
        sse({"content": "Я знайшов піддиректорії: src/."}),  # stops after only reading
        sse(call("write_file", {"path": "~/project/app.py", "content": "x"})),
        sse({"content": "Готово."}),
    )
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home, ("project", "read")), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "додай простий crud на flask у ~/project")  # not "create": free loop
        for _ in range(300):
            if "call1" in service._approvals and len(server.requests) == 3:
                break
            await asyncio.sleep(0.01)
        service.decide(chat.id, "call1", "approve")
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    asyncio.run(scenario())
    assert server.requests[2]["tool_choice"] == "required"
    assert "додай простий crud" in server.requests[2]["messages"][-1]["content"]  # the request is repeated
    assert (home / "project" / "app.py").read_text() == "x"


def test_file_requests_are_recognised():
    from meitapo.app.chat import _asks_for_file_work

    assert _asks_for_file_work("спробуй написати простенький crud на фласк у /home/me/proj/")
    assert _asks_for_file_work("create a script in ~/x")
    assert not _asks_for_file_work("напиши вірш про осінь")  # writing, but not into a file
    assert not _asks_for_file_work("що лежить у теці ~/x?")  # a question, not a task


def test_creating_files_is_guided_step_by_step(home: Path, tmp_path: Path):
    """Plan -> each file in a fresh context -> repaired from an exact error -> approved -> run."""
    from meitapo.agent.guided import wants_new_files

    assert wants_new_files("спробуй написати простенький crud на фласк у /home/me/sublimeproj/")
    assert not wants_new_files("виправ помилку у ~/project/app.py")  # edits stay in the free loop

    plan = {"folder": "~/shop", "files": [{"path": "app.py", "purpose": "Flask CRUD"}], "run": "python app.py"}
    replies = [
        json.dumps(plan),
        "```python\ndef create(:\n    pass\n```",  # a syntax error...
        "```python\ndef create():\n    return 1\n```",  # ...fixed from the exact message
    ]
    seen: list[dict] = []

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json={"choices": [{"message": {"content": replies.pop(0)}}]})

    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
        policy=lambda: policy(home), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "створи простий crud на flask у ~/shop")
        for call_index in range(2):  # the file, then the command
            for _ in range(300):
                waiting = [k for k in service._approvals]
                if waiting:
                    break
                await asyncio.sleep(0.01)
            service.decide(chat.id, waiting[0], "approve")
            await asyncio.sleep(0.05)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 10)
        return chat

    chat = asyncio.run(scenario())
    assert (home / "shop" / "app.py").read_text() == "def create():\n    return 1\n"
    assert seen[0]["response_format"]["type"] == "json_schema"  # the plan's shape is enforced
    assert "syntax error at line 1" in seen[2]["messages"][-1]["content"]  # repair got the exact error
    assert all(len(r["messages"]) == 2 for r in seen)  # every step: a fresh, short context
    answer = chat.messages[-1]
    assert answer.content == "- app.py: Flask CRUD"
    assert [c.name for c in answer.tool_calls] == ["write_file", "run_command"]


def test_a_failed_check_is_diagnosed():
    from meitapo.agent.guided import Plan, PlannedFile, diagnose, in_venv, setup_command

    plan = Plan(folder="~/shop", files=[PlannedFile("models.py", "m"), PlannedFile("app.py", "a")], run="python3 app.py")
    missing = diagnose("Traceback...\nModuleNotFoundError: No module named 'flask_sqlalchemy'", plan)
    assert missing.missing_module == "flask_sqlalchemy"
    assert setup_command("flask_sqlalchemy", False).endswith("pip install --quiet Flask-SQLAlchemy")
    assert setup_command("flask", True).endswith("-r requirements.txt")
    assert in_venv("python3 -c 'import app'") == ".venv/bin/python -c 'import app'"
    crash = diagnose('File "/home/me/shop/app.py", line 3, in <module>\nNameError: name \'db\' is not defined', plan)
    assert crash.file.path == "app.py" and "NameError" in crash.error
    assert diagnose("Segmentation fault", plan).file is None


def test_file_names_echoed_into_content_and_servers_as_checks():
    from meitapo.agent.guided import Plan, PlannedFile, check_command, diagnose, strip_fences

    assert strip_fences("requirements.txt\nflask\n", "requirements.txt") == "flask\n"
    assert strip_fences("```html\ntemplates/review.html\n<!DOCTYPE html>\n```", "templates/review.html") == "<!DOCTYPE html>\n"
    assert strip_fences("# app.py\nimport os\n", "app.py") == "import os\n"
    assert strip_fences("import os\n", "app.py") == "import os\n"

    plan = Plan(folder="~/p", files=[PlannedFile("models/review.py", "m"), PlannedFile("requirements.txt", "r")],
                run="python3 -m flask run --host=0.0.0.0 --port=5000")
    command = check_command(plan)
    assert "flask run" not in command and "smoke.py" in command and command.endswith(" models.review")
    assert check_command(Plan(folder="~", files=[], run="pytest -q")) == "pytest -q"
    assert diagnose("/usr/bin/python3: No module named flask", plan).missing_module == "flask"


def test_content_written_as_a_diff_becomes_the_file():
    from meitapo.agent.guided import strip_fences

    mimic = "+10\n−0\n@@ -0,0 +1,10 @@\n from flask import Flask\n\n app = Flask(__name__)\n-old = 1\n+new = 2\n"
    assert strip_fences(mimic, "app.py") == "from flask import Flask\n\napp = Flask(__name__)\nnew = 2\n"
    assert strip_fences(" flask-sqlalchemy\n flask-login\n", "requirements.txt") == "flask-sqlalchemy\nflask-login\n"
    assert strip_fences("x = 1\n- not a diff\n", "a.py") == "x = 1\n- not a diff\n"


def test_a_test_runner_needs_tests_in_the_plan():
    from meitapo.agent.guided import Plan, PlannedFile, check_command

    app = [PlannedFile("app.py", "the app")]
    assert "smoke.py" in check_command(Plan(folder="~/p", files=app, run="pytest"))
    with_tests = [*app, PlannedFile("tests/test_app.py", "tests")]
    assert check_command(Plan(folder="~/p", files=with_tests, run="pytest -q")) == "pytest -q"


def test_an_empty_diagnosis_is_not_sent_to_the_model():
    chat = Chat(id="c", title="t", created=0, updated=0, messages=[
        Message(role="user", content="make it"),
        Message(role="note", kind="diagnosis", content=""),
    ])  # fmt: skip
    assert [m["content"] for m in history(chat, None)] == ["make it"]


def test_commands_use_the_project_venv():
    from meitapo.agent.guided import in_venv

    assert in_venv("pip install flask-login") == ".venv/bin/python -m pip install flask-login"
    assert in_venv("pip3 install -r requirements.txt") == ".venv/bin/python -m pip install -r requirements.txt"
    assert in_venv("python3 app.py") == ".venv/bin/python app.py"
    assert in_venv("rm -rf build") == "rm -rf build"


def test_junk_lines_and_fake_requirements_are_cleaned():
    from meitapo.agent.guided import error_signature, strip_fences

    assert strip_fences("----------------\n\nflask\nflask_sqlalchemy>=3.0\n", "requirements.txt") == "flask\nflask_sqlalchemy>=3.0\n"
    assert strip_fences("====================\n\n<!DOCTYPE html>\n", "templates/review.html") == "<!DOCTYPE html>\n"
    cleaned = strip_fences("flask\nThese packages are needed:\nwerkzeug==3.0.1\n", "requirements.txt")
    assert cleaned == "flask\nwerkzeug==3.0.1\n"  # prose dropped; real (even fake-named) specs kept for pip to judge
    # Standard-library modules are not packages: pip fails the whole install on "sqlite3".
    assert strip_fences("flask\nflask-sqlalchemy\nsqlite3\nJSON==1.0\n", "requirements.txt") == "flask\nflask-sqlalchemy\n"
    assert error_signature("Traceback...\nNameError: name 'x' is not defined at line 12") == error_signature(
        "other\nNameError: name 'x' is not defined at line 40"
    )


def test_allow_everything_for_the_rest_of_the_task(home: Path, tmp_path: Path):
    server = Scripted(
        sse(
            {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "write_file", "arguments": json.dumps({"path": "~/p/a.txt", "content": "a"})}}]},
            {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "write_file", "arguments": json.dumps({"path": "~/p/b.txt", "content": "b"})}}]},
        ),
        sse({"content": "Done."}),
    )
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip

    async def scenario() -> None:
        chat = service.create()
        service.send(chat.id, "please")
        for _ in range(300):
            if "a" in service._approvals:
                break
            await asyncio.sleep(0.01)
        service.decide(chat.id, "a", "always")  # the second write must not ask
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        assert chat.id not in service._auto_approve  # it lasts one task only

    asyncio.run(scenario())
    assert (home / "p" / "a.txt").read_text() == "a" and (home / "p" / "b.txt").read_text() == "b"


# -- the smoke test (agent/smoke.py) runs in the project's own Python -----------------------

BROKEN_FLASK = {
    "models.py": "from flask_sqlalchemy import SQLAlchemy\ndb = SQLAlchemy()\n\n"
    "class Note(db.Model):\n    id = db.Column(db.Integer, primary_key=True)\n    text = db.Column(db.String(80))\n",
    "app.py": "from flask import Flask, render_template_string, request, redirect\n"
    "from flask_sqlalchemy import SQLAlchemy\nfrom models import Note\n\n"
    "app = Flask(__name__)\napp.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///notes.db'\ndb = SQLAlchemy(app)\n\n"
    "@app.route('/')\ndef index():\n    return render_template_string(PAGE, notes=Note.query.all())\n",
}


def _smoke(folder: Path, *modules: str):
    import subprocess
    import sys

    from meitapo.agent.guided import SMOKE_SCRIPT

    return subprocess.run(
        [sys.executable, str(SMOKE_SCRIPT), *modules], cwd=folder, capture_output=True, text=True, timeout=60
    )


def test_smoke_imports_plain_modules(tmp_path: Path):
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    assert _smoke(tmp_path, "calc").stdout.startswith("ok")
    (tmp_path / "calc.py").write_text("import nowhere_to_be_found\n")
    run = _smoke(tmp_path, "calc")
    assert run.returncode == 1 and "No module named 'nowhere_to_be_found'" in run.stderr


def test_smoke_finds_two_databases(tmp_path: Path):
    pytest.importorskip("flask_sqlalchemy")
    for name, text in BROKEN_FLASK.items():
        (tmp_path / name).write_text(text)
    run = _smoke(tmp_path, "models", "app")
    assert run.returncode == 1
    assert "2 separate SQLAlchemy() objects" in run.stderr
    assert f'File "{tmp_path}/app.py"' in run.stderr  # the project's paths, not the copy's


def test_smoke_sends_forms_and_checks_routes(tmp_path: Path):
    pytest.importorskip("flask_sqlalchemy")
    page = (
        "PAGE = '''{% for n in notes %}<p>{{ n.text }}</p>"
        "<form method=\"POST\" action=\"/delete/{{ n.id }}\"><button>x</button></form>{% endfor %}"
        "<form method=\"POST\" action=\"/add\"><input name=\"text\"></form>'''\n"
    )
    app = (
        "from flask import Flask, render_template_string, request, redirect\n"
        "from flask_sqlalchemy import SQLAlchemy\n\n"
        f"{page}"
        "app = Flask(__name__)\napp.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///notes.db'\ndb = SQLAlchemy(app)\n\n"
        "class Note(db.Model):\n    id = db.Column(db.Integer, primary_key=True)\n    text = db.Column(db.String(80))\n\n"
        "@app.route('/')\ndef index():\n    return render_template_string(PAGE, notes=Note.query.all())\n\n"
        "@app.route('/add', methods=['POST'])\ndef add():\n"
        "    db.session.add(Note(text=request.form['text']))\n    db.session.commit()\n    return redirect('/')\n\n"
        "@app.route('/delete/<int:note_id>')\ndef delete(note_id):\n    return redirect('/')\n\n"
        "if __name__ == '__main__':\n    app.run()\n"
    )
    (tmp_path / "app.py").write_text(app)
    run = _smoke(tmp_path, "app")
    assert run.returncode == 1
    # The form was sent (a note exists), so the per-note delete form showed up — and it
    # POSTs to a GET-only route.
    assert "sends POST to /delete/1, but that route accepts only GET" in run.stderr
    assert "in delete" in run.stderr  # names the view behind the route
    assert not list(tmp_path.rglob("notes.db"))  # the project folder was not touched

    (tmp_path / "app.py").write_text(app.replace("@app.route('/delete/<int:note_id>')", "@app.route('/delete/<int:note_id>', methods=['POST'])"))
    run = _smoke(tmp_path, "app")
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("ok:") and "2 forms work" in run.stdout


def test_a_wrong_import_of_project_code_is_fixed_exactly(tmp_path: Path):
    from meitapo.agent.guided import fix_import, module_facts, project_modules

    (tmp_path / "models").mkdir()
    (tmp_path / "routes").mkdir()
    (tmp_path / "models" / "review.py").write_text("db = object()\n\nclass Review:\n    pass\n")
    (tmp_path / "routes" / "reviews.py").write_text("import os\nfrom models import db, Review as R\n\nx = 1\n")
    output = (
        f'  File "{tmp_path}/routes/reviews.py", line 2, in <module>\n    from models import db\n'
        "ImportError: cannot import name 'db' from 'models' (unknown location)\n"
    )
    fix = fix_import(output, tmp_path)
    assert fix is not None and fix.path == "routes/reviews.py" and fix.right == ("models.review",)
    assert fix.content == "import os\nfrom models.review import db, Review as R\n\nx = 1\n"
    assert "models.review (models/review.py): defines Review, db" in module_facts(project_modules(tmp_path))

    # A missing third-party package is not ours to rewrite.
    assert fix_import(output.replace("cannot import name 'db' from 'models' (unknown location)", "No module named 'flask'"), tmp_path) is None
    # A name nobody defines: left to the model.
    (tmp_path / "routes" / "reviews.py").write_text("import os\nfrom models import nothing_here\n")
    assert fix_import(output, tmp_path) is None


def test_model_edits_replace_a_few_lines():
    from meitapo.agent.guided import apply_edit

    current = "import os\n\ndef f():\n    return 1\n\ndef g():\n    return 2\n"
    assert apply_edit(current, "    return 1\n", "    return 10\n") == current.replace("return 1\n", "return 10\n")
    # Re-indented copy of the old lines still matches, line by line.
    assert apply_edit(current, "def g():\nreturn 2", "def g():\n    return 20") == current.replace("return 2\n", "return 20\n")
    assert apply_edit(current, "return", "x") is None  # not unique
    assert apply_edit(current, "missing line", "x") is None


def test_smoke_drives_a_fastapi_app_without_httpx(tmp_path: Path):
    pytest.importorskip("fastapi")
    broken = (
        "from fastapi import FastAPI, Request\nfrom fastapi.responses import HTMLResponse\n\n"
        "app = FastAPI()\nitems = []\n\n"
        "@app.get('/', response_class=HTMLResponse)\ndef index(request):\n    return '<h1>hi</h1>'\n"
    )
    (tmp_path / "main.py").write_text(broken)
    run = _smoke(tmp_path, "main")
    assert run.returncode == 1 and "`request` has no type" in run.stderr and "in index" in run.stderr

    (tmp_path / "main.py").write_text(broken.replace("def index(request):", "def index(request: Request):"))
    run = _smoke(tmp_path, "main")
    assert run.returncode == 0, run.stderr
    assert "serve: asgi main:app -" in run.stdout


def test_how_to_start_the_app_comes_from_the_smoke_test(tmp_path: Path):
    from meitapo.agent.guided import serve_hint

    assert serve_hint("ok: 1 pages open and 0 forms work\n", tmp_path) is None
    hint = serve_hint("ok: 1 pages open\nserve: asgi app:app -\n", tmp_path)
    assert hint is not None and hint.command == "python3 -m uvicorn app:app" and hint.url == "http://127.0.0.1:8000"

    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("")
    hint = serve_hint("serve: asgi app:app -\n", tmp_path)
    assert hint is not None and hint.command.startswith(".venv/bin/python -m pip install --quiet uvicorn && ")

    (tmp_path / "routes").mkdir()
    (tmp_path / "routes" / "web.py").write_text("if __name__ == '__main__':\n    app.run(port=8080)\n")
    hint = serve_hint("serve: flask routes.web:app main\n", tmp_path)
    assert hint is not None and hint.command == ".venv/bin/python -m routes.web" and hint.url == "http://127.0.0.1:8080"


def test_the_reply_language_is_named_at_the_end_of_each_message():
    from meitapo.agent.tools import language_reminder

    chat = Chat(messages=[Message(role="user", content="як запустити?"), Message(role="note", content="[Meitapo] x")])
    sent = [m["content"] for m in history(chat, None, "Ukrainian")]
    assert sent == ["як запустити?\n\n(Відповідай українською.)", "[Meitapo] x"]
    assert language_reminder("Ukrainian", "how do I run it?") == ""  # wrote in English: answer in English
    assert language_reminder("German", "wie?") == "(Reply in German.)"
    assert language_reminder(None, "як?") == ""
