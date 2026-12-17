from __future__ import annotations

import asyncio
import json
import shlex
import stat
import sys
import threading
import time
from pathlib import Path, PureWindowsPath

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.app.chat import _not_allowed
from meitapo.agent.changes import ChangeError, ChangeLog
from meitapo.agent.tools import OUTPUT_LIMIT, Command, Toolbox, run_command, system_prompt
from meitapo.agent.workspace import PathError, Policy, Workspace
from meitapo.agent.workflows import guidance
from meitapo.app.chat import GUIDANCE_NOTE
from meitapo.app.chat import Chat, ChatService, Message, history
from meitapo.app.events import EventBus

def noted(notes: str) -> str:
    """The app's working note after a request, as the model is sent it."""
    return GUIDANCE_NOTE.format(notes=notes)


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


def test_a_file_that_runs_code_is_never_written_without_approval_even_in_an_auto_folder(home: Path):
    p = policy(home, ("project", "auto"))
    for runner in (
        ".github/workflows/ci.yml", ".github/actions/x/action.yml", ".githooks/pre-commit", ".husky/pre-commit",
        ".gitlab-ci.yml", "a/.circleci/c.yml", ".pre-commit-config.yaml", "lefthook.yml", "Jenkinsfile",
        ".vscode/tasks.json", ".travis.yml", "azure-pipelines.yml", "bitbucket-pipelines.yml",
    ):
        assert p.runs_code(home / "project" / runner)
        assert p.check_write(home / "project" / runner) is False, runner
    for plain in (".github/CODEOWNERS", "githooks/readme.md", "src/workflows/x.py", "ci.yml", ".vscode/settings.json"):
        assert not p.runs_code(home / "project" / plain)
        assert p.check_write(home / "project" / plain) is True, plain
    # `.envrc` runs code too, and holds values: the model does not write it at all (decision 119)
    assert p.runs_code(home / "project" / ".envrc")
    with pytest.raises(PathError, match="secret values"):
        p.check_write(home / "project" / ".envrc")


def test_a_file_that_runs_at_every_login_is_asked_about_even_where_the_whole_home_is_trusted(home: Path):
    """The files a shell, a desktop session or the service manager runs by themselves at login are a place to plant a
    command that runs with the user's rights every day: a change there is a card, never applied at once (decision 123)."""
    everything = Policy(home=home, trusted=(Workspace(path=str(home), access="auto"),))
    for name in (
        ".bashrc", ".bash_profile", ".profile", ".zshrc", ".zprofile", ".zshenv", ".xprofile", ".xinitrc",
        ".config/fish/config.fish", ".config/autostart/x.desktop", ".config/systemd/user/x.service",
        ".config/environment.d/x.conf", "Library/LaunchAgents/x.plist",
        "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/x.bat",
    ):
        assert everything.runs_code(home / name), name
        assert everything.check_write(home / name) is False, name  # not applied without asking
        assert everything.asked_for_code(home / name), name  # the card says it runs code
    for plain in (".config/app/settings.json", "bashrc.md", ".config/systemd/notes.txt", "Documents/profile.txt"):
        assert everything.check_write(home / plain) is True, plain


def test_the_user_is_asked_for_code_only_where_the_folder_would_not_ask(home: Path):
    auto, read = policy(home, ("project", "auto")), policy(home, ("project", "read"))
    workflow = home / "project" / ".github" / "workflows" / "ci.yml"
    assert auto.asked_for_code(workflow) and not read.asked_for_code(workflow)  # a read folder asks anyway
    assert not auto.asked_for_code(home / "project" / "src" / "app.py")  # an ordinary file
    assert not auto.asked_for_code(home / "Documents" / "ci.yml")  # not in an auto folder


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
    # A file is searched itself (Qwen3 1.7B searched app.py for "greet", was told "no matches"
    # although the file defines greet(), and looped on it).
    assert box.run("search_files", '{"text": "milk", "path": "~/project/notes.txt"}').output == (
        "~/project/notes.txt:1: buy milk"
    )
    assert box.run("find_files", '{"pattern": "*.py", "path": "~/project"}').output == "~/project/src/app.py"
    assert box.run("find_files", '{"pattern": "src/*.py", "path": "~/project"}').output == "~/project/src/app.py"


def test_a_missed_edit_says_where_the_text_really_is(home: Path, tmp_path: Path):
    (home / "project" / "src" / "app.h").write_text("int hello(void);\n")
    box = toolbox(home, tmp_path, ("project", "auto"))
    # The text is in one other project file: the file mixed up, so the edit is made there.
    moved = box.run("edit_file", '{"path": "~/project/src/app.h", "old_text": "def hello():", "new_text": "def hi():"}')
    assert not moved.failed and (home / "project" / "src" / "app.py").read_text().startswith("def hi():")
    assert moved.output.startswith("old_text is not in ~/project/src/app.h; it is in ~/project/src/app.py")
    # In two files: which one is meant is not known, so the model is told both.
    (home / "project" / "src" / "b.py").write_text("x = 'hi'\nreturn 'hi'\n")
    wrong = box.run("edit_file", '{"path": "~/project/src/app.h", "old_text": "return \'hi\'", "new_text": "x"}')
    assert wrong.failed and "That text is in ~/project/src/app.py (line 2), ~/project/src/b.py (line 2)" in wrong.output
    short = box.run("edit_file", '{"path": "~/project/notes.txt", "old_text": "buy eggs", "new_text": "x"}')
    assert short.output.endswith("as it is now:\nbuy milk\ncall mom\n")  # a short file is shown whole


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


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        ("serve --port {port}", True), ("serve --port={port}", True), ("PORT={port} npm start", True),
        ("curl http://localhost:{port}/", True), ("grep -c '{port}' app.py", False), ('grep "{port}" app.py', False),
        ("echo ${port}", False),
    ],
)  # fmt: skip
def test_only_a_placeholder_port_the_command_would_really_use_is_refused(home: Path, tmp_path: Path, command: str, refused: bool):
    box = toolbox(home, tmp_path)
    result = box.run("run_command", json.dumps({"command": command, "cwd": "~/project"}))
    assert ("placeholder" in result.output) is refused


def test_commands_that_hang_are_stopped(home: Path):
    code, _ = run_command(Command(command="sleep 30", cwd=home, shown_cwd="~"), timeout=0.5)
    assert code is None


def test_a_program_a_command_leaves_running_is_stopped_at_the_timeout(home: Path):
    """As `communicate` did: the command ends when its output closes, so a server started
    in the background with the output open is stopped, never left running."""
    started = time.monotonic()
    code, output = run_command(Command(command="sleep 30 & echo started", cwd=home, shown_cwd="~"), timeout=0.5)
    assert code is None and output.strip() == "started" and time.monotonic() - started < 5


def test_a_program_that_closes_its_output_is_still_stopped_at_the_timeout(home: Path):
    """`npm run dev >/dev/null 2>&1`: the output closes at once, the program goes on."""
    started = time.monotonic()
    code, _ = run_command(Command(command="sleep 30 >/dev/null 2>&1", cwd=home, shown_cwd="~"), timeout=0.5)
    assert code is None and time.monotonic() - started < 3


def test_a_command_that_announced_a_server_and_went_quiet_is_stopped_at_once(home: Path):
    """Qwen3.5 9B (DeskFlow) started `uvicorn ... &` through run_command five times, and each waited out the whole
    120 seconds: 6 of the run's 8.7 minutes. Whatever the command started is stopped with it, so a server that
    has said where it listens and printed nothing more has nothing left to wait for."""
    from meitapo.agent import serving

    serve = "print('Uvicorn running on http://127.0.0.1:8000', flush=True); import time; time.sleep(30)"
    started = time.monotonic()
    code, output = run_command(
        Command(command=f"{shlex.quote(sys.executable)} -c {shlex.quote(serve)}", cwd=home, shown_cwd="~"),
        timeout=20, settle=serving.announces_server, settle_after=0.5,
    )  # fmt: skip
    assert code is None and "running on http://127.0.0.1:8000" in output and time.monotonic() - started < 5


@pytest.mark.parametrize(
    "text",
    ["GET http://localhost:8000/x 200", "see http://127.0.0.1:8000 for the docs", "listening on port 8000", "done"],
)
def test_a_quiet_command_that_only_names_an_address_is_not_taken_for_a_server(text: str):
    from meitapo.agent import serving

    assert not serving.announces_server(text)


@pytest.mark.parametrize(
    "text",
    [
        "INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)", "Listening on http://0.0.0.0:3000",
        "  ➜  Local:   http://localhost:5173/", "Serving HTTP on 0.0.0.0 port 8000 (http://0.0.0.0:8000/) ...",
        " * Running on http://127.0.0.1:5000",
    ],
)
def test_the_lines_servers_print_when_they_start(text: str):
    from meitapo.agent import serving

    assert serving.announces_server(text)


def test_a_quiet_command_that_is_no_server_waits_for_its_end(home: Path):
    from meitapo.agent import serving

    code, output = run_command(
        Command(command="echo building; sleep 1.5; echo done", cwd=home, shown_cwd="~"),
        timeout=20, settle=serving.announces_server, settle_after=0.5,
    )  # fmt: skip
    assert code == 0 and output.split() == ["building", "done"]


def test_a_command_stops_when_the_user_stops_it(home: Path):
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    code, output = run_command(Command(command="echo on; sleep 30", cwd=home, shown_cwd="~"), stop=stop)
    assert code is None and output.strip() == "on" and time.monotonic() - started < 3


def test_a_failing_output_callback_never_stalls_the_command(home: Path):
    """The window went away mid-command (the event loop closed): the pipe still drains."""

    def gone(text: str) -> None:
        raise RuntimeError("Event loop is closed")

    code, output = run_command(Command(command="seq 1 200000; echo end", cwd=home, shown_cwd="~"), timeout=10, on_output=gone)
    assert code == 0 and output.endswith("end\n")


def test_a_command_shows_its_output_while_it_runs_and_keeps_the_end(home: Path):
    seen: list[str] = []
    code, output = run_command(Command(command="echo one; sleep 0.6; echo two", cwd=home, shown_cwd="~"), on_output=seen.append)
    assert code == 0 and output.split() == ["one", "two"] and seen[0].split() == ["one"]
    code, output = run_command(Command(command="seq 1 100000", cwd=home, shown_cwd="~"))
    assert output.startswith("[… earlier output cut]\n") and output.endswith("99999\n100000\n")
    assert len(output) < OUTPUT_LIMIT + 30


def test_a_long_output_keeps_the_projects_own_lines(home: Path):
    """What the model sees of a command, and what a trial reports: the end, and the lines above it that name the project's
    own files. A library's frames alone do not say what to change."""
    from meitapo.agent import trial

    project = home / "project"
    (project / "shop").mkdir(parents=True, exist_ok=True)
    (project / "shop" / "db.py").write_text(
        "library = '  File \"/usr/lib/python3/site-packages/orm/load.py\", line 9, in load\\n    return fn(*args)\\n'\n"
        "print('  File \"' + __file__ + '\", line 7, in connect\\n    engine = create(URL)\\n' + library * 90 + 'LoadError: no driver')\n"
        "raise SystemExit(1)\n"
    )
    command = f"{shlex.quote(sys.executable)} shop/db.py"
    code, output = run_command(Command(command=command, cwd=project, shown_cwd="~/project"))
    assert code == 1 and output.startswith("[… earlier output cut]\n") and output.endswith("LoadError: no driver\n")
    assert 'shop/db.py", line 7, in connect\n    engine = create(URL)\n[…]\n' in output and len(output) < OUTPUT_LIMIT + 30
    tried = trial.trial(command, project, "program")
    assert 'shop/db.py", line 7, in connect' in tried.output and tried.output.endswith("LoadError: no driver")


def test_reads_and_searches_say_what_they_found_in_numbers(home: Path, tmp_path: Path):
    """The window shows "240 рядків", "11 збігів у 2 файлах" from numbers, not from the
    English the model reads."""
    box = toolbox(home, tmp_path, ("project", "read"))
    assert box.run("list_dir", '{"path": "~/project"}').counts == {"entries": 3}
    assert box.run("read_file", '{"path": "~/project/notes.txt"}').counts == {"lines": 2, "from": 1, "to": 2}
    assert box.run("search_files", '{"text": "i", "path": "~/project"}').counts == {"found": 2, "files": 2}
    assert box.run("find_files", '{"pattern": "*.py", "path": "~/project"}').counts == {"found": 1}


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



def test_a_change_keeps_the_files_line_endings(home: Path, tmp_path: Path):
    """An edit to a Windows (CRLF) file changes the edited line, not every line; an LF
    file stays LF (on Windows too); undo gives back the exact bytes."""
    log = ChangeLog(tmp_path / "changes")
    windows = home / "project" / "win.txt"
    windows.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    change = log.apply(log.propose("c", windows, "~/project/win.txt", "one\nTWO\nthree\n").id)
    assert windows.read_bytes() == b"one\r\nTWO\r\nthree\r\n"
    assert change.summary()["added"] == 1
    log.undo(change.id)
    assert windows.read_bytes() == b"one\r\ntwo\r\nthree\r\n"
    batch = home / "project" / "run.bat"
    log.apply(log.propose("c", batch, "~/project/run.bat", "@echo off\r\ngoto end\r\n:end\r\n").id)
    assert batch.read_bytes() == b"@echo off\r\ngoto end\r\n:end\r\n"  # a new file as written
    pasted = log.apply(log.propose("c", windows, "~/project/win.txt", "one\r\ntwo\r\nfour\r\n").id)
    assert windows.read_bytes() == b"one\r\ntwo\r\nfour\r\n"  # not "\r\r\n"
    log.undo(pasted.id)
    unix = home / "project" / "unix.txt"
    unix.write_bytes(b"a\nb\n")
    log.apply(log.propose("c", unix, "~/project/unix.txt", "a\nB\n").id)
    assert unix.read_bytes() == b"a\nB\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permission bits")
@pytest.mark.parametrize("mode", [0o755, 0o600, 0o640])
def test_a_change_and_its_undo_keep_the_files_permissions(home: Path, tmp_path: Path, mode: int):
    """A script stays a script, and a file only its owner reads is not opened to everyone: the file is
    replaced by a new one, which got the default permissions."""
    log = ChangeLog(tmp_path / "changes")
    target = home / "project" / "run.sh"
    target.write_text("echo one\n")
    target.chmod(mode)
    change = log.apply(log.propose("c", target, "~/project/run.sh", "echo two\n").id)
    assert stat.S_IMODE(target.stat().st_mode) == mode
    log.undo(change.id)
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert [p.name for p in target.parent.glob("*.tmp")] == []


def test_an_edit_across_lines_of_a_windows_file(home: Path, tmp_path: Path):
    """The model reads a CRLF file as lines and edits several of them: the text matches,
    and the file stays CRLF."""
    box = toolbox(home, tmp_path, ("project", "auto"))
    target = home / "project" / "win.py"
    target.write_bytes(b"def f():\r\n    return 1\r\n\r\nprint(f())\r\n")
    box.run("read_file", '{"path": "~/project/win.py"}')
    done = box.run("edit_file", json.dumps({"path": "~/project/win.py", "old_text": "def f():\n    return 1", "new_text": "def f():\n    return 2"}))
    assert not done.failed, done.output
    assert target.read_bytes() == b"def f():\r\n    return 2\r\n\r\nprint(f())\r\n"


def test_a_change_that_cannot_be_written_is_a_refusal_not_a_crash(home: Path, tmp_path: Path):
    """A read-only file, a file no longer UTF-8, a change record gone: each is a
    ChangeError with a code (the API answers it; the model reads it), never an OSError."""
    import os

    log = ChangeLog(tmp_path / "changes")
    folder = home / "project" / "locked"
    folder.mkdir()
    target = folder / "a.txt"
    target.write_text("one\n")
    change = log.propose("c", target, "~/project/locked/a.txt", "two\n")
    os.chmod(folder, 0o500)  # the folder cannot take the new file
    try:
        with pytest.raises(ChangeError) as refused:
            log.apply(change.id)
    finally:
        os.chmod(folder, 0o700)
    assert refused.value.code == "change.io_failed" and refused.value.params["path"] == "~/project/locked/a.txt"
    binary = home / "project" / "b.txt"
    binary.write_text("x\n")
    later = log.propose("c", binary, "~/project/b.txt", "y\n")
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ChangeError, match="not UTF-8"):
        log.apply(later.id)
    (tmp_path / "changes" / f"{later.id}.json").write_text("{broken")
    with pytest.raises(ChangeError) as gone:
        log.get(later.id)
    assert gone.value.code == "change.missing"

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
        body = json.loads(request.content)
        if not body.get("stream"):  # a narrow question (the task contract): none given
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        self.requests.append(body)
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
    first, second = [r for r in server.requests if r.get("stream")]  # the steps (not the check of the words)
    assert first["tools"] and str(home) in first["messages"][0]["content"]
    assert second["messages"][: len(first["messages"])] == first["messages"]  # the prompt cache stays valid
    assert second["messages"][-1]["content"] == "Created ~/sublimeproj/hello.py (+1 -0 lines)."
    assert chat.messages[1].tool_calls[0].change.status == "applied"


def test_rejected_changes_are_not_written(home: Path, tmp_path: Path):
    tool = call("write_file", {"path": "~/sublimeproj/hello.py", "content": "x"})
    _, server, _ = run_agent(home, tmp_path, tool, ["reject"])
    assert not (home / "sublimeproj").exists()
    assert server.requests[1]["messages"][-1]["content"] == _not_allowed("this change")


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
    assert server.requests[1]["messages"][-1]["content"] == _not_allowed("access to ~/Documents")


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


def run_steps(
    home: Path, tmp_path: Path, *replies: bytes, trusted=(), request: str = "що в проекті?"
) -> tuple[Chat, Scripted]:
    """A task with no approvals needed: the model's replies, one per request."""
    server = Scripted(*replies)
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
        policy=lambda: policy(home, *trusted), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, request)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    return asyncio.run(scenario()), server


def test_a_step_may_answer_in_words(home: Path, tmp_path: Path):
    # Forcing a tool call on every step made models write their call format into plain
    # answers (Gemma 4: "<|tool_call>call:answer{}<tool_call|>" and nothing else) and
    # answer worse (decision 18): words are the answer, one request.
    chat, server = run_steps(home, tmp_path, sse({"content": "Привіт!"}))
    assert server.requests[0]["tool_choice"] == "auto"
    assert "answer" not in {t["function"]["name"] for t in server.requests[0]["tools"]}
    assert len(server.requests) == 1
    answer = chat.messages[1]
    assert (answer.content, answer.tool_calls) == ("Привіт!", [])


def test_an_answer_call_still_ends_in_words(home: Path, tmp_path: Path):
    # Models still call `answer` (habit, older chats): its text is the answer; without
    # one, the words are asked for, with the same prompt so the cache holds.
    chat, server = run_steps(home, tmp_path, sse(call("answer", {"text": "Готово."})))
    assert chat.messages[1].content == "Готово." and len(server.requests) == 1
    chat, server = run_steps(home, tmp_path, sse(call("answer", {})), sse({"content": "Привіт!"}))
    assert server.requests[1]["tool_choice"] == "none"
    assert server.requests[1]["messages"] == server.requests[0]["messages"]
    assert server.requests[1]["tools"] == server.requests[0]["tools"]
    assert (chat.messages[1].content, chat.messages[1].tool_calls) == ("Привіт!", [])


def test_the_model_can_ask_the_user(home: Path, tmp_path: Path):
    question = call("ask_user", {"question": "Яку базу даних узяти?", "options": ["SQLite", "PostgreSQL"]})
    look = call("list_dir", {"path": "~/project"})
    chat, server = run_steps(home, tmp_path, sse(look), sse(question), trusted=[("project", "read")])
    asked = chat.messages[-1]
    assert (asked.kind, asked.content, asked.options) == ("question", "Яку базу даних узяти?", ["SQLite", "PostgreSQL"])
    assert asked.tool_calls == [] and len(server.requests) == 2  # the task waits for the user's reply
    assert history(chat, None)[-1] == {"role": "assistant", "content": "Яку базу даних узяти?"}


def test_changed_code_is_checked_only_inside_a_project(home: Path):
    from meitapo.app.chat import _project_root

    assert _project_root(home / "project" / "src" / "app.py", home) == home / "project"  # has .git
    assert _project_root(home / "Documents" / "diary.txt", home) is None  # no manifest, no .git
    assert _project_root(home / "loose.py", home) is None  # never the home folder itself


def test_a_repair_request_is_never_a_new_project(home: Path, tmp_path: Path):
    from meitapo.agent.guided import named_paths, wants_new_files

    request = "У теці ~/project є програма на C. Команда make test не проходить. Розберись і виправ."
    assert not wants_new_files(request)  # "make" is there, but it asks for a repair
    assert named_paths("тест у ~/project/src, а не в /tmp/x.") == ["~/project/src", "/tmp/x"]
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        policy=lambda: policy(home), changes=ChangeLog(tmp_path / "changes"),
    )  # fmt: skip
    chat = service.create()
    assert not service._wants_build(chat, "make a test file in ~/project")  # existing code: the free loop
    assert service._wants_build(chat, "make a todo app in ~/todo")  # nothing there yet


def test_the_diagnosis_sees_the_files_the_failure_names(tmp_path: Path):
    from meitapo.app.chat import _diagnosis_files

    (tmp_path / "main.c").write_text("int main() { return tolower(1); }\n")
    (tmp_path / "other.c").write_text("int x;\n")
    files = _diagnosis_files(tmp_path, {"notes.md": "old"}, "main.c:1:21: error: implicit declaration of 'tolower'", "make")
    assert list(files) == ["main.c", "notes.md", "other.c"]  # named by the error, written, the rest
    assert files["notes.md"] == "old"  # not on disk: as written


def test_the_diagnosis_sees_the_sample_of_the_settings_the_failing_code_reads(tmp_path: Path):
    """Qwen3.5 9B (DeskFlow) was told the URL the engine was given and still changed packages, again and again: the
    line that held it was not among the files it could edit. The sample (.env.example) comes second, after the file
    the failure names, only when the failing code reads a setting."""
    from meitapo.app.chat import _diagnosis_files, _with_sample

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "database.py").write_text('import os\nURL = os.getenv("DATABASE_URL")\n')
    (tmp_path / "app" / "main.py").write_text("x = 1\n")
    (tmp_path / ".env.example").write_text("DATABASE_URL=postgresql://app:app@db/app\n")
    output = f'  File "{tmp_path}/app/database.py", line 2\nRuntimeError: bad url\n'
    files = _diagnosis_files(tmp_path, {}, output, "uvicorn app.main:app")
    assert list(_with_sample(tmp_path, files)) == ["app/database.py", ".env.example", "app/main.py"]
    assert _with_sample(tmp_path, files)[".env.example"].startswith("DATABASE_URL=")
    (tmp_path / ".env.example").unlink()
    assert _with_sample(tmp_path, files) == files  # no sample: nothing to add


def test_the_diagnosis_of_containers_sees_what_makes_them(tmp_path: Path):
    """The compose file, the Dockerfile and the manifest of the packages that the image installs, then the file a path inside
    the container names. For a program run here the manifest says nothing that its installer did not."""
    from meitapo.app.chat import _diagnosis_files

    (tmp_path / "app").mkdir()
    for name in ("app/a.py", "app/db.py", "compose.yml", "Dockerfile", "requirements.txt"):
        (tmp_path / name).write_text("x = 1\n")
    output = '  File "/app/app/db.py", line 1, in <module>\nModuleNotFoundError: No module named \'jinja2\'\n'
    files = _diagnosis_files(tmp_path, {}, output, "docker compose up -d --build", "requirements.txt")
    assert list(files) == ["compose.yml", "Dockerfile", "requirements.txt", "app/db.py", "app/a.py"]
    assert list(_diagnosis_files(tmp_path, {}, output, "uvicorn app.db:app", "requirements.txt")) == ["app/db.py", "app/a.py"]


def test_a_librarys_file_name_does_not_bring_the_projects_file_of_that_name_first(tmp_path: Path):
    """A 9B model was shown `repositories/base.py` for starlette's `middleware/base.py`; the file to fix came
    third, was cut mid-line at the budget, and the model "found" a missing parenthesis in it."""
    from meitapo.agent import guided
    from meitapo.app.chat import _diagnosis_files

    lines = [f"line_{n} = {n}\n" for n in range(60)]
    # The command's file (app/web.py) is last by name: only being named by the command puts it second.
    for path in ("app/auth.py", "app/database.py", "app/repositories/base.py", "app/web.py"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("".join(lines))
    output = (
        '  File "/usr/lib/python3/site-packages/starlette/middleware/base.py", line 4, in call\n'
        f'  File "{tmp_path}/app/database.py", line 21, in get_db\nRuntimeError: no database\n'
    )
    files = _diagnosis_files(tmp_path, {}, output, "uvicorn app.web:app --port {port}")
    assert list(files) == ["app/database.py", "app/web.py", "app/auth.py", "app/repositories/base.py"]
    # What does not fit is cut between lines, and said to be cut: the room left ends inside the eleventh line.
    room = len("".join(lines)) + len("".join(lines[:10])) + 5
    shown = guided.evidence(files, budget=room)
    assert shown.endswith("--- app/web.py ---\n" + "".join(lines[:10]) + "[… the file goes on: 50 more lines are not shown]\n")


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('File "/home/x/shop/app/db.py", line 2', True), ("app/db.py:2: error", True), ("./app/db.py:2", True),
        ("db.py:2: error", True), ('File "/usr/lib/python3/sqlite3/db.py", line 2', False),
        ("site-packages/other/app/db.py", False), ("app/db.pyc", False), ("nothing here", False),
    ],
)  # fmt: skip
def test_how_a_failure_names_a_file_of_the_project(text: str, named: bool):
    from meitapo.app.chat import _named_at

    assert (_named_at(text, "app/db.py", Path("/home/x/shop")) >= 0) is named


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('File "C:\\x\\shop\\app\\repositories\\db.py", line 2', True),
        ("app\\repositories\\db.py:2: error", True),
        ("repositories/db.py:2: error", True),  # named from a folder of the project
        ('File "C:\\Python\\Lib\\sqlite3\\db.py", line 2', False),
        ("site-packages/other/repositories/db.py", False),
    ],
)  # fmt: skip
def test_how_a_failure_names_a_file_on_windows_and_from_a_folder(text: str, named: bool):
    from meitapo.app.chat import _named_at

    assert (_named_at(text, "app/repositories/db.py", PureWindowsPath("C:/x/shop")) >= 0) is named


def test_tools_include_the_control_actions():
    from meitapo.agent.tools import CONTROL_TOOLS, STEP_SPECS

    names = [spec["function"]["name"] for spec in STEP_SPECS]
    assert {"ask_user", "build_project"} <= set(names) and "answer" not in names  # words answer
    assert CONTROL_TOOLS == {"answer", "ask_user", "build_project"}  # a call to answer is still understood
    assert "read_file" in names and "run_command" in names


def test_creating_files_is_guided_step_by_step(home: Path, tmp_path: Path):
    """Plan -> each file in a fresh context -> repaired from an exact error -> approved -> trial run."""
    import sys

    from meitapo.agent.guided import wants_new_files

    assert wants_new_files("спробуй написати простенький crud на фласк у /home/me/sublimeproj/")
    assert not wants_new_files("виправ помилку у ~/project/app.py")  # edits stay in the free loop

    plan = {"folder": "~/shop", "files": [{"path": "app.py", "purpose": "Flask CRUD"}],
            "start": f"{shlex.quote(sys.executable)} app.py", "kind": "program"}
    replies = [
        json.dumps(plan),
        "```python\ndef create(:\n    pass\n```",  # a syntax error...
        "```python\ndef create():\n    return 1\n```",  # ...fixed from the exact message
    ]
    seen: list[dict] = []

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "done_when" in json.dumps(body.get("response_format", {})):  # the task's contract
            terms = {"changes": True, "done_when": ["~/shop/app.py has a Flask CRUD"]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(terms)}}]})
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
        for _call in range(2):  # the file, then the trial run
            for _ in range(300):
                waiting = list(service._approvals)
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
    answer, hint = chat.messages[-2], chat.messages[-1]
    assert answer.content == "- app.py: Flask CRUD"
    # What counts as done is shown before the first file, for the user to see and change.
    assert [c.name for c in answer.tool_calls] == ["task_contract", "write_file", "trial_run"]
    assert hint.kind == "run_hint" and hint.detail["command"] == f"{shlex.quote(sys.executable)} app.py"


def test_a_build_goes_where_the_request_says():
    from meitapo.agent.guided import Plan, PlannedFile, named_folder, named_paths, settle_folder

    assert named_folder("Створи в теці ~/x/py-new-wc програму wc.py: python3 wc.py ФАЙЛ") == "~/x/py-new-wc"
    assert named_folder("створи ~/tool/main.py") == "~/tool"  # the folder of a named file
    assert named_folder("скопіюй ~/a у ~/b") is None  # two: which is the model's reading
    assert named_paths("сайт як https://example.com/x у ~/site, див. src/app.py") == ["~/site"]
    planned = Plan(folder="/home/me", files=[PlannedFile("wc.py", "counts")])
    assert settle_folder(planned, "у ~/x/y створи wc.py", "/home/me").folder == "~/x/y"
    inside = Plan(folder="/home/me/x/y/app", files=[])
    assert settle_folder(inside, "у ~/x/y створи wc.py", "/home/me") is inside
    assert settle_folder(planned, "створи wc.py", "/home/me") is planned  # nothing named


def test_file_names_echoed_into_content_are_dropped():
    from meitapo.agent.guided import strip_fences

    assert strip_fences("requirements.txt\nflask\n", "requirements.txt") == "flask\n"
    assert strip_fences("```html\ntemplates/review.html\n<!DOCTYPE html>\n```", "templates/review.html") == "<!DOCTYPE html>\n"
    assert strip_fences("# app.py\nimport os\n", "app.py") == "import os\n"
    assert strip_fences("import os\n", "app.py") == "import os\n"


def test_content_written_as_a_diff_becomes_the_file():
    from meitapo.agent.guided import strip_fences

    mimic = "+10\n−0\n@@ -0,0 +1,10 @@\n from flask import Flask\n\n app = Flask(__name__)\n-old = 1\n+new = 2\n"
    assert strip_fences(mimic, "app.py") == "from flask import Flask\n\napp = Flask(__name__)\nnew = 2\n"
    assert strip_fences(" flask-sqlalchemy\n flask-login\n", "requirements.txt") == "flask-sqlalchemy\nflask-login\n"
    assert strip_fences("x = 1\n- not a diff\n", "a.py") == "x = 1\n- not a diff\n"


def test_finished_tasks_are_sent_compacted():
    """An old failed attempt shrinks to what was asked, done and said: shorter prompts on a
    slow CPU, and its errors no longer look like the current state to a small model."""
    from meitapo.app.chat import CommandView, ToolCall

    read = ToolCall(id="b", name="read_file", arguments=json.dumps({"path": "~/x/main.c"}), status="done", output="int main")
    run = ToolCall(
        id="a", name="run_command", arguments=json.dumps({"command": "make test", "cwd": "~/x"}), status="error",
        output="error: implicit declaration " * 200, command=CommandView(command="make test", cwd="~/x", status="done", exit_code=2),
    )  # fmt: skip
    chat = Chat(messages=[
        Message(role="user", content="виправ ~/x"),
        Message(role="assistant", tool_calls=[read]),
        Message(role="assistant", tool_calls=[run]),
        Message(role="note", kind="diagnosis", content="Немає ctype.h"),
        Message(role="assistant", content="Не вийшло: бракує ctype.h."),
        Message(role="user", content="спробуй ще"),
        Message(role="assistant", tool_calls=[read]),
    ])  # fmt: skip
    sent = history(chat, None)
    # The chat works on files: its words are a quote in the facts, not a turn of the model's.
    assert sent[:3] == [
        {"role": "user", "content": f"виправ ~/x\n\n{noted(guidance('виправ ~/x'))}"},
        {"role": "user", "content": "[Meitapo] Steps taken for that request: read_file ~/x/main.c; run_command make test -> exit 2.\n"
                                    "[Meitapo] The reply that ended it, quoted (only the steps above were done):\n"
                                    "> Не вийшло: бракує ctype.h."},
        {"role": "user", "content": f"спробуй ще\n\n{noted(guidance('спробуй ще'))}"},
    ]  # fmt: skip
    assert sent[3]["tool_calls"][0]["id"] == "b" and sent[4] == {"role": "tool", "tool_call_id": "b", "content": "int main"}
    chat.messages.append(Message(role="assistant", content="Готово."))
    assert history(chat, None)[: len(sent)] == sent  # the task goes on: the prefix, and the cache, hold



def test_earlier_words_become_quotes_once_the_chat_works_on_files():
    """A plain chat keeps its answers as the model's turns. Once a task called a tool, the
    earlier tasks' words go as quotes (they may have narrated work that was never done),
    and that form then holds at every later request."""
    from meitapo.app.chat import ToolCall

    read = ToolCall(id="r", name="read_file", arguments=json.dumps({"path": "~/x/a.py"}), status="done", output="x = 1")
    chat = Chat(messages=[
        Message(role="user", content="зроби сайт"),
        Message(role="assistant", content="(Пишу app.py)"),
        Message(role="user", content="прочитай ~/x/a.py"),
        Message(role="assistant", tool_calls=[read]),
    ])  # fmt: skip
    assert history(chat, None)[1] == {"role": "assistant", "content": "(Пишу app.py)"}  # plain so far
    chat.messages += [Message(role="assistant", content="Там x = 1."), Message(role="user", content="продовжи")]
    sent = history(chat, None)
    assert sent[1]["role"] == "user" and "> (Пишу app.py)" in sent[1]["content"]
    chat.messages += [Message(role="assistant", content="Готово."), Message(role="user", content="ще")]
    assert history(chat, None)[: len(sent) - 1] == sent[:-1]  # from then on the prefix holds
    project = Chat(project="p1", messages=[Message(role="user", content="зроби сайт"),
                                           Message(role="assistant", content="(Пишу app.py)"),
                                           Message(role="user", content="продовжи")])  # fmt: skip
    assert history(project, None)[1]["role"] == "user"  # a project's chat works on files from the start


def test_an_empty_diagnosis_is_not_sent_to_the_model():
    chat = Chat(id="c", title="t", created=0, updated=0, messages=[
        Message(role="user", content="make it"),
        Message(role="note", kind="diagnosis", content=""),
    ])  # fmt: skip
    assert [m["content"] for m in history(chat, None)] == [f"make it\n\n{noted(guidance('make it'))}"]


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


def test_a_build_that_moves_on_to_the_next_error_is_progress():
    """Seen on c-wordfreq with Gemma 4: a localized make says "Помилка", not "Error"; every
    failure looked the same, so fixing main.c (the next error was in counter.c) ended the repair."""
    from meitapo.agent.trial import TrialResult

    def failed(output: str) -> TrialResult:
        return TrialResult(ok=False, problems=["The program stopped with exit code 2."], output=output)

    first = failed("main.c:16:13: помилка: Неявне оголошення функції «isalpha»\nmake: *** [Makefile:7: main.o] Помилка 1")
    then = failed("counter.c:17:34: помилка: Неявне оголошення функції «strdup»\nmake: *** [Makefile:7: counter.o] Помилка 1")
    again = failed("counter.c:18:34: помилка: Неявне оголошення функції «strdup»\nmake: *** [Makefile:7: counter.o] Помилка 1")
    assert first.signature() != then.signature()
    assert then.signature() == again.signature()  # the same error, moved by a line: no progress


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


def test_a_wrong_import_of_project_code_is_fixed_exactly(tmp_path: Path):
    from meitapo.agent.facts import outline
    from meitapo.agent.guided import fix_import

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
    assert "- models/review.py (import as models.review): db, Review" in outline(tmp_path)

    # A module of the project's own, imported by its bare name from inside a package
    # (py-import: Qwen3 1.7B never found it, and the app tried `pip install models`).
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "__init__.py").write_text("")
    (tmp_path / "shop" / "goods.py").write_text("class Item:\n    pass\n")
    (tmp_path / "shop" / "cart.py").write_text("from goods import Item\n\nx = Item()\n")
    nested = (
        f'  File "{tmp_path}/main.py", line 1, in <module>\n    from shop.cart import x\n'
        f'  File "{tmp_path}/shop/cart.py", line 1, in <module>\n    from goods import Item\n'
        "ModuleNotFoundError: No module named 'goods'\n"
    )
    fix = fix_import(nested, tmp_path)
    assert fix is not None and fix.path == "shop/cart.py" and fix.content.startswith("from shop.goods import Item\n")

    # A missing third-party package is not ours to rewrite.
    assert fix_import(output.replace("cannot import name 'db' from 'models' (unknown location)", "No module named 'flask'"), tmp_path) is None
    # A name nobody defines: left to the model.
    (tmp_path / "routes" / "reviews.py").write_text("import os\nfrom models import nothing_here\n")
    assert fix_import(output, tmp_path) is None


def test_a_wrong_relative_import_in_a_package_is_fixed_exactly(tmp_path: Path):
    """deskflow-mini (Gemma 4 12B): the package's __init__ imported its service class from
    `.models`, where only the data classes are; the import is corrected, still relative."""
    import subprocess
    import sys

    from meitapo.agent.guided import fix_import

    package = tmp_path / "deskflow"
    package.mkdir()
    (package / "__init__.py").write_text("from .models import Resource, BookingService\n")
    (package / "models.py").write_text("class Resource:\n    pass\n")
    (package / "service.py").write_text("from .models import Resource\n\nclass BookingService:\n    pass\n")
    loaded = subprocess.run([sys.executable, "-c", "import deskflow"], cwd=tmp_path, capture_output=True, text=True)
    assert "cannot import name 'BookingService'" in loaded.stderr
    fix = fix_import(loaded.stderr, tmp_path)
    assert fix is not None and fix.path == "deskflow/__init__.py" and fix.wrong == ".models"
    assert fix.right == (".models", ".service")
    assert fix.content == "from .models import Resource\nfrom .service import BookingService\n"
    (package / "__init__.py").write_text(fix.content)
    assert subprocess.run([sys.executable, "-c", "import deskflow"], cwd=tmp_path).returncode == 0

    # In a module of the package (not its __init__), the dots count from the module's package.
    (package / "__init__.py").write_text("")
    (package / "api.py").write_text("from .models import BookingService\n")
    loaded = subprocess.run([sys.executable, "-c", "import deskflow.api"], cwd=tmp_path, capture_output=True, text=True)
    fix = fix_import(loaded.stderr, tmp_path)
    assert fix is not None and fix.path == "deskflow/api.py" and fix.content == "from .service import BookingService\n"


def test_model_edits_replace_a_few_lines():
    from meitapo.agent.guided import apply_edit

    current = "import os\n\ndef f():\n    return 1\n\ndef g():\n    return 2\n"
    assert apply_edit(current, "    return 1\n", "    return 10\n") == current.replace("return 1\n", "return 10\n")
    # Re-indented copy of the old lines still matches, line by line.
    assert apply_edit(current, "def g():\nreturn 2", "def g():\n    return 20") == current.replace("return 2\n", "return 20\n")
    assert apply_edit(current, "return", "x") is None  # not unique
    assert apply_edit(current, "missing line", "x") is None


def test_an_edit_that_names_a_masked_secret_changes_the_text_before_it():
    """Qwen3.5 9B (DeskFlow) was shown `postgresql://deskflow:[hidden: password]@localhost/db` and wrote that line,
    stand-in and all, into `old`: the file has the secret, so the fix to the driver was "cannot be applied" in the
    last round of the check. The text before the stand-in is what changes; the secret stays where it is."""
    from meitapo.agent.guided import apply_edit

    current = "A=1\nDATABASE_URL=postgresql://deskflow:Zq81xk2LmP@localhost:5432/deskflow\nB=2\n"
    old = "DATABASE_URL=postgresql://deskflow:[hidden: password]@localhost:5432/deskflow"
    new = "DATABASE_URL=postgresql+asyncpg://deskflow:[hidden: password]@localhost:5432/deskflow"
    assert apply_edit(current, old, new) == current.replace("postgresql://", "postgresql+asyncpg://")
    both = current.replace("postgresql:", "postgresql+asyncpg:").replace("5432", "5433")
    assert apply_edit(current, old, new.replace("5432", "5433")) == both  # on both sides of the secret
    assert apply_edit(current, old, new.replace("[hidden: password]", "x")) is None  # no stand-in on the other side
    assert "Zq81xk2LmP@db:" in (apply_edit(current, "[hidden: password]@localhost", "[hidden: password]@db") or "")


def test_the_reply_language_is_named_at_the_end_of_each_message():
    from meitapo.agent.tools import language_reminder

    chat = Chat(messages=[Message(role="user", content="як запустити?"), Message(role="note", content="[Meitapo] x")])
    sent = [m["content"] for m in history(chat, None, "Ukrainian")]
    # the task's note first, the language last (decision 48)
    assert sent == [f"як запустити?\n\n{noted(guidance('як запустити?') + ' (Відповідай українською.)')}", "[Meitapo] x"]
    assert language_reminder("Ukrainian", "how do I run it?") == ""  # wrote in English: answer in English
    assert language_reminder("German", "wie?") == "(Reply in German.)"
    assert language_reminder(None, "як?") == ""


def test_a_package_pip_installs_is_added_to_the_requirements_file(tmp_path: Path):
    """pip does not record what it installs: the dependencies Meitapo adds to a project's environment must also be
    in its requirements file, or the next install (a container's build) lacks them (DeskFlow: jinja2 and
    pydantic's e-mail extra were never listed). npm, cargo and go record their own."""
    from meitapo.agent.toolchains import detect, with_package

    python = detect(["app.py", "requirements.txt"])
    assert python is not None and not python.records
    (tmp_path / "requirements.txt").write_text("# web\nfastapi==0.109.0\nSQLAlchemy[asyncio]>=2.0\npython_dotenv\n")
    assert with_package(python, tmp_path, "jinja2") == (
        "# web\nfastapi==0.109.0\nSQLAlchemy[asyncio]>=2.0\npython_dotenv\njinja2\n"
    )
    for listed in ("fastapi", "FastAPI", "sqlalchemy", "python-dotenv", "sqlalchemy[asyncio]"):  # there, by any spelling
        assert with_package(python, tmp_path, listed) is None
    assert with_package(python, tmp_path, "fastapi[all]") is not None  # an extra the line does not name
    (tmp_path / "requirements.txt").write_text("fastapi")  # no line break at the end
    assert with_package(python, tmp_path, "jinja2") == "fastapi\njinja2\n"
    (tmp_path / "requirements.txt").unlink()
    assert with_package(python, tmp_path, "jinja2") is None  # no requirements file: none is made for it
    node = detect(["index.js"])
    assert node is not None and node.records and with_package(node, tmp_path, "express") is None


def test_packages_a_command_installed_that_the_requirements_file_lacks(tmp_path: Path):
    from meitapo.agent.toolchains import detect, unrecorded

    python = detect(["app.py", "requirements.txt"])
    assert python is not None
    (tmp_path / "requirements.txt").write_text("fastapi==0.109.0\nJinja2\n")
    assert unrecorded(python, tmp_path, ".venv/bin/pip install jinja2 psycopg2-binary") == ["psycopg2-binary"]
    assert unrecorded(python, tmp_path, "python3 -m venv .venv && .venv/bin/python -m pip install --quiet 'pydantic[email]'") == [
        "pydantic[email]"
    ]
    assert unrecorded(python, tmp_path, "pip install -r requirements.txt") == []  # the file is the source
    assert unrecorded(python, tmp_path, "pip install -U pip setuptools") == []  # the tools, not the project's
    assert unrecorded(python, tmp_path, "pip install ./local/pkg git+https://example.org/x.git") == []  # not names
    assert unrecorded(python, tmp_path, "pip install --index-url https://example.org/simple pytz==2024.1") == ["pytz==2024.1"]
    assert unrecorded(python, tmp_path, "pip list | grep jinja2") == []
    # An extra is a package of its own (DeskFlow: `pydantic>=2.9` was listed, the e-mail extra was not).
    (tmp_path / "requirements.txt").write_text("pydantic>=2.9.2\n")
    assert unrecorded(python, tmp_path, "pip install 'pydantic[email]'") == ["pydantic[email]"]
    assert unrecorded(python, tmp_path, "pip install pydantic") == []
    (tmp_path / "requirements.txt").write_text("pydantic[email,dotenv]>=2.9.2\n")
    assert unrecorded(python, tmp_path, "pip install 'pydantic[email]'") == []
    (tmp_path / "requirements.txt").unlink()
    assert unrecorded(python, tmp_path, "pip install pytz") == []  # no requirements file to keep
    node = detect(["index.js"])
    assert node is not None and unrecorded(node, tmp_path, "npm install express") == []  # npm records it


def test_a_package_a_comment_of_the_requirements_file_names_was_set_aside(tmp_path: Path):
    from meitapo.agent.toolchains import detect, set_aside

    python = detect(["app.py", "requirements.txt"])
    assert python is not None
    (tmp_path / "requirements.txt").write_text("# jinja2 renders the pages\njinja2\n# Psycopg2_binary must NOT be installed\n#flask==2.0\n")
    assert set_aside(python, tmp_path, "pip install psycopg2-binary") == "# Psycopg2_binary must NOT be installed"
    assert set_aside(python, tmp_path, "pip install flask") == "#flask==2.0"  # commented out
    assert set_aside(python, tmp_path, "pip install jinja2") == ""  # listed: the comment is about a line that is there
    assert set_aside(python, tmp_path, "pip install asyncpg") == "" and set_aside(python, tmp_path, "ls") == ""


# -- checking any project: toolchains, trial runs, facts -------------------------------------


def test_toolchains_are_detected_and_filled_in(tmp_path: Path):
    from meitapo.agent.toolchains import detect, install_command, local_command, missing_package

    python = detect(["app.py", "templates/index.html", "requirements.txt"])
    assert python is not None and python.id == "python"
    assert detect(["package.json", "public/index.html"]).id == "node"
    assert detect(["main.go"]).id == "go"
    assert detect(["index.html", "style.css"]).id == "web"
    assert detect(["notes.txt"]) is None

    assert missing_package(python, "ModuleNotFoundError: No module named 'flask_sqlalchemy'", tmp_path) == "Flask-SQLAlchemy"
    (tmp_path / "models").mkdir()
    assert missing_package(python, "No module named 'models.reviews'", tmp_path) is None  # our own code
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "goods.py").write_text("")
    assert missing_package(python, "No module named 'goods'", tmp_path) is None  # ours, inside a package
    node = detect(["index.js"])
    assert missing_package(node, "Error: Cannot find module 'express'", tmp_path) == "express"
    assert missing_package(node, "Cannot find module '@scope/pkg/lib/x'", tmp_path) == "@scope/pkg"
    assert missing_package(node, "Cannot find module './routes'", tmp_path) is None
    assert install_command(python, tmp_path, "Flask-SQLAlchemy").endswith("pip install --quiet Flask-SQLAlchemy")

    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    for name in ("python", "uvicorn", "pip"):
        (tmp_path / ".venv" / "bin" / name).write_text("")
    assert local_command("uvicorn app:app", tmp_path, python) == ".venv/bin/uvicorn app:app"
    assert local_command("python3 app.py", tmp_path, python) == ".venv/bin/python app.py"
    assert local_command("pip install x", tmp_path, python) == ".venv/bin/pip install x"
    assert local_command("rm -rf build", tmp_path, python) == "rm -rf build"


def test_the_start_command_comes_from_the_plan_or_the_toolchain():
    from meitapo.agent.guided import Plan, PlannedFile, program_kind, start_command
    from meitapo.agent.toolchains import detect

    web = detect(["index.html"])
    page = Plan(folder="~/site", files=[PlannedFile("index.html", "page")], start="xdg-open index.html", kind="program")
    assert start_command(page, web).startswith("python3 -m http.server {port}")  # not a browser window
    assert program_kind(page, web) == "server"
    api = Plan(folder="~/api", files=[PlannedFile("app.py", "api")], start="uvicorn app:app", kind="server")
    assert start_command(api, detect(["app.py"])) == "uvicorn app:app"
    notes = Plan(folder="~/notes", files=[PlannedFile("hello.txt", "one line")], start="python3 hello.txt", kind="program")
    assert start_command(notes, None) == ""  # a text file is no program: nothing to run
    mixed = Plan(folder="~/p", files=[PlannedFile("hello.txt", "x"), PlannedFile("app.py", "y")], start="python3 app.py", kind="program")
    assert start_command(mixed, None) == "python3 app.py"  # a program that writes a text file too


SITE = """
import os
from http.server import BaseHTTPRequestHandler, HTTPServer

NOTES = []

class Handler(BaseHTTPRequestHandler):
    def page(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/":
            items = "".join(f"<li>{n}</li>" for n in NOTES)
            self.page(200, f'<ul>{items}</ul><a href="/about">about</a><a href="/broken">x</a>'
                           '<form method="post" action="/add"><input name="text"></form>'
                           '<form method="DELETE" action="/clear"></form>')
        elif self.path == "/about":
            self.page(200, "<p>about</p>")
        elif self.path == "/broken":
            print("Traceback (most recent call last):\\nZeroDivisionError: division by zero", flush=True)
            self.page(500, "<title>Internal Server Error</title>")
        else:
            self.page(404, "<title>Not Found</title>")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        NOTES.append(self.rfile.read(length).decode())
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()

    def log_message(self, *args):
        pass

port = int(os.environ["PORT"])
print(f"Serving on http://127.0.0.1:{port}", flush=True)
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""


def test_a_trial_run_uses_a_site_like_a_browser(tmp_path: Path):
    import sys

    from meitapo.agent.trial import trial

    (tmp_path / "server.py").write_text(SITE)
    result = trial(f"{shlex.quote(sys.executable)} server.py", tmp_path, "server", wait=15)
    assert result.url is not None and result.port_from_env
    assert not result.ok
    assert "GET /broken (a link on /) answered 500: Internal Server Error." in result.problems
    assert any('uses method="DELETE"' in p for p in result.problems)
    assert result.forms == 1  # the note form was sent; nothing else failed
    assert "ZeroDivisionError" in result.output  # the program's own error, for the model
    assert result.report().splitlines()[-1].startswith("- ")  # problems last
    assert list(tmp_path.iterdir()) == [tmp_path / "server.py"]  # it ran in a copy


def test_a_trial_never_tests_a_port_that_was_busy_before_it_started(tmp_path: Path):
    """The program names a port another service already holds (it failed to bind it, or
    printed that service's address): the trial must not take that service for it."""
    import socket
    import sys

    from meitapo.agent.trial import trial

    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        busy = other.getsockname()[1]
        (tmp_path / "server.py").write_text(
            f"import time\nprint('Serving on http://127.0.0.1:{busy}', flush=True)\ntime.sleep(30)\n"
        )
        result = trial(f"{shlex.quote(sys.executable)} server.py", tmp_path, "server", wait=2)
    assert result.url is None


def test_a_trial_run_of_a_program(tmp_path: Path):
    import sys

    from meitapo.agent.trial import trial

    (tmp_path / "ok.py").write_text("print('done')\n")
    assert trial(f"{shlex.quote(sys.executable)} ok.py", tmp_path, "program").ok
    (tmp_path / "crash.py").write_text("import sys\nprint('bad', file=sys.stderr)\nsys.exit(3)\n")
    crashed = trial(f"{shlex.quote(sys.executable)} crash.py", tmp_path, "program")
    assert not crashed.ok and "exit code 3" in crashed.problems[0] and "bad" in crashed.output
    (tmp_path / "ask.py").write_text("name = input('name? ')\nprint(name)\n")
    asked = trial(f"{shlex.quote(sys.executable)} ask.py", tmp_path, "program")
    assert asked.ok and "reads input" in asked.note
    exited = trial(f"{shlex.quote(sys.executable)} ok.py", tmp_path, "server", wait=5)
    assert not exited.ok and "instead of starting a server" in exited.problems[0]


# A server that closes the connection after an answer that failed, as uvicorn does: the next request sent into
# it gets nothing.
CLOSES_AFTER_AN_ERROR = """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    failed = False

    def do_GET(self):
        if self.failed:
            self.close_connection = True
            return
        self.failed = self.path == "/boom"
        body = b'<a href="/boom">x</a><a href="/fine">y</a>' if self.path == "/" else b"ok"
        self.send_response(500 if self.failed else 200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


def test_a_connection_closed_after_an_error_does_not_end_the_trial(tmp_path: Path):
    """It was reported as "The server stopped answering", and no page after it was looked at."""
    import sys

    from meitapo.agent.trial import trial

    (tmp_path / "server.py").write_text(CLOSES_AFTER_AN_ERROR)
    result = trial(f"{shlex.quote(sys.executable)} server.py", tmp_path, "server", wait=15)
    assert result.problems == ["GET /boom (a link on /) answered 500: ok."]
    assert "GET /fine" in result.requests  # the pages after it were still looked at


def test_a_program_that_keeps_running_after_it_failed_is_not_passed(tmp_path: Path):
    """`uvicorn --reload`: the watcher named its address and stayed, the server it started died on an import.
    The trial said "still running: it may be waiting for input", passed, and told the user how to run it."""
    import sys

    from meitapo.agent.trial import trial

    (tmp_path / "watch.py").write_text(
        "import time\n"
        "print('Uvicorn running on http://127.0.0.1:1 (Press CTRL+C to quit)', flush=True)\n"
        "print('Traceback (most recent call last):', flush=True)\n"
        "print(\"ModuleNotFoundError: No module named 'psycopg2'\", flush=True)\n"
        "print('ERROR:    Application startup failed. Exiting.', flush=True)\n"
        "time.sleep(60)\n"
    )
    result = trial(f"{shlex.quote(sys.executable)} watch.py", tmp_path, "program", wait=2)
    assert not result.ok and "served nothing" in result.problems[0]
    (tmp_path / "wait.py").write_text("import time\nprint('waiting for work', flush=True)\ntime.sleep(60)\n")
    assert trial(f"{shlex.quote(sys.executable)} wait.py", tmp_path, "program", wait=2).ok  # still only waiting


def test_a_check_still_at_work_is_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A test suite of 24 s that ends in a failure passed: after 20 s the trial said "still running, it may be
    waiting for input". A program that is at work is waited for; one that only waits is not."""
    import sys

    from meitapo.agent import trial

    monkeypatch.setattr(trial, "STEP", 0.5)
    python = shlex.quote(sys.executable)
    work = "import time\nend = time.time() + {seconds}\nwhile time.time() < end: sum(range(1000))\nraise SystemExit('a test fails')\n"
    (tmp_path / "slow.py").write_text(work.format(seconds=4))
    result = trial.trial(f"{python} slow.py", tmp_path, "program", wait=1)
    assert not result.ok and "a test fails" in result.output

    (tmp_path / "prints.py").write_text(  # at work elsewhere (a build in a container): it only prints
        "import time\nfor n in range(20):\n    print(n, flush=True)\n    time.sleep(0.2)\nraise SystemExit('the build fails')\n"
    )
    assert "the build fails" in trial.trial(f"{python} prints.py", tmp_path, "program", wait=2).output

    monkeypatch.setattr(trial, "BUSY_WAIT", 2.0)
    (tmp_path / "long.py").write_text(work.format(seconds=60))
    result = trial.trial(f"{python} long.py", tmp_path, "program", wait=1)
    assert result.ok and result.unfinished and "waiting for input" not in result.report()

    (tmp_path / "wait.py").write_text("import time\ntime.sleep(60)\n")
    assert not trial.trial(f"{python} wait.py", tmp_path, "program", wait=1).unfinished


def test_a_stopped_task_ends_its_trial(tmp_path: Path):
    """The trial runs on a thread: without being told, it would keep a busy program going for minutes."""
    import sys
    import threading
    import time

    from meitapo.agent import trial

    (tmp_path / "long.py").write_text("while True: pass\n")
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    started = time.monotonic()
    trial.trial(f"{shlex.quote(sys.executable)} long.py", tmp_path, "program", wait=1, stop=stop)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    ("command", "outside"),
    [
        ("docker compose up -d --build", True),
        ("cd web && sudo docker-compose up", True),
        ("NAME=$(date) podman run x", True),  # a line the rules cannot read
        ("kubectl apply -f k8s/", True),
        ("python3 docker.py", False),
        ("cat docker-compose.yml", False),
        ("pytest -k docker", False),
    ],
)
def test_knows_a_command_whose_work_a_copy_does_not_hold(command: str, outside: bool):
    from meitapo.agent.trial import works_outside

    assert works_outside(command) is outside


_TRACE = ["Traceback (most recent call last):", '  File "a.py", line 1, in <module>']


@pytest.mark.parametrize(
    ("said", "broke"),
    [
        # errors a working program printed and went on after
        (["ConnectionError: broker not reachable, retrying in 5 s"], False),
        (["Error: config not found, using defaults"], False),
        ([*_TRACE, "ValueError: a bad job", "3 jobs done, waiting for more"], False),
        (["worker failed to start, trying another", "worker 2 ready"], False),
        # what it said last is that it broke
        ([*_TRACE, "ModuleNotFoundError: No module named 'x'"], True),
        (["Error: Cannot find module 'x'", "    at require (node:internal)", "", "Node.js v22.0.0"], True),
        (["Error: listen EADDRINUSE: address already in use", "    at Server.setup", "[nodemon] app crashed - waiting"], True),
        (["panic: runtime error: nil map", "", "goroutine 1 [running]:", "exit status 2"], True),
        (["APPLICATION FAILED TO START"], True),
        # under a reloader: it named an address it does not serve, and the error's words run over lines
        (["Uvicorn running on http://127.0.0.1:1 (Press CTRL+C to quit)", *_TRACE,
          "pydantic_core.ValidationError: 1 validation error for Settings", "database_url", "  Field required"], True),
    ],
)  # fmt: skip
def test_only_a_program_that_broke_fails_while_it_stays_running(tmp_path: Path, said: list[str], broke: bool):
    import sys

    from meitapo.agent.trial import trial

    (tmp_path / "work.py").write_text(f"import time\nprint({chr(10).join(said)!r}, flush=True)\ntime.sleep(60)\n")
    result = trial(f"{shlex.quote(sys.executable)} work.py", tmp_path, "program", wait=1)
    assert result.ok is not broke, result.problems


def test_facts_cover_any_language(tmp_path: Path):
    from meitapo.agent.facts import definitions, outline, top_level_names

    assert top_level_names("export async function load() {}\nconst db = x\nclass A {}\n  inner = 1\n") == ["load", "db", "A"]
    assert top_level_names("func (s *Server) Start() {}\ntype Server struct {}\n") == ["Start", "Server"]
    (tmp_path / "db.js").write_text("const pool = makePool()\nmodule.exports = { pool }\n")
    (tmp_path / "app.js").write_text("const { pool } = require('./db')\n")
    assert "- db.js: pool" in outline(tmp_path)
    found = definitions("ReferenceError: pool is not defined\n    at app.js:3", tmp_path)
    assert "- pool: defined in db.js line 1" in found
    assert "- nothing: not defined in the project" in definitions("NameError: name 'nothing' is not defined", tmp_path)


def test_searches_never_reach_secrets_or_meitapos_data_inside_the_folder(home: Path, tmp_path: Path):
    """Only the searched folder went through the policy: walking ~/.local/share entered
    meitapo/ (settings with the search key) and keyrings/, and a symlink in a project read
    the file it points to (a private key)."""
    (home / ".local" / "share" / "meitapo" / "settings.json").write_text('{"search_key": "BSA-secret"}')
    (home / ".local" / "share" / "keyrings").mkdir()
    (home / ".local" / "share" / "keyrings" / "login.txt").write_text("search_key=hunter2")
    (home / ".local" / "share" / "notes.txt").write_text("search_key is set in the settings")
    (home / "project" / "key.txt").symlink_to(home / ".ssh" / "id_ed25519")
    box = Toolbox(policy(home, ("project", "read"), once=(home / ".local" / "share",)), ChangeLog(tmp_path / "c"), "c1")
    found = box.run("search_files", '{"text": "search_key", "path": "~/.local/share"}').output
    assert found == "~/.local/share/notes.txt:1: search_key is set in the settings"
    assert box.run("search_files", '{"text": "PRIVATE", "path": "~/project"}').output == (
        'no line in ~/project contains "PRIVATE" (file names are not searched; find_files finds a file by its name)'
    )
    assert "key.txt" not in box.run("find_files", '{"pattern": "*.txt", "path": "~/project"}').output
    assert "settings.json" not in box.run("find_files", '{"pattern": "*.json", "path": "~/.local/share"}').output


def test_inside_compares_whole_folder_names():
    from meitapo.agent.workspace import _inside

    assert _inside(Path("/home/a/b/c.py"), Path("/home/a/b")) and _inside(Path("/home/a/b"), Path("/home/a/b"))
    assert not _inside(Path("/home/a/bc"), Path("/home/a/b"))  # a name that starts the same
    assert _inside(Path("/etc/x"), Path("/")) and not _inside(Path("/home/a"), Path("/home/a/b"))


def test_a_port_held_only_on_a_lan_address_is_not_busy_for_a_trial():
    import socket

    from meitapo.agent.serving import busy_ports as _busy_ports

    try:
        lan = next(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                   if not a[4][0].startswith("127."))  # fmt: skip
    except (OSError, StopIteration):
        pytest.skip("this machine has no LAN address")
    with socket.socket() as held, socket.socket() as local:
        held.bind((lan, 0))
        held.listen()
        local.bind(("127.0.0.1", 0))
        local.listen()
        busy = _busy_ports()
        assert held.getsockname()[1] not in busy and local.getsockname()[1] in busy


@pytest.mark.parametrize(
    ("command", "adopted"),
    [
        ("export PYTHONPATH=$PYTHONPATH:. && pytest t.py", "export PYTHONPATH=$PYTHONPATH:. && pytest t.py"),
        ("PYTHONPATH=. pytest t.py", "PYTHONPATH=. pytest t.py"),
        ("python -m pytest t.py", "python -m pytest t.py"),
        ("cd {root} && source .venv/bin/activate && PYTHONPATH={root}:$PYTHONPATH pytest t.py", "PYTHONPATH=.:$PYTHONPATH pytest t.py"),
        ("cd . && pytest t.py", "pytest t.py"),
        ("pytest t.py", ""),  # the same line: nothing changes
        ("pip install x && pytest t.py", ""),  # more than a setting
        ("cd /tmp && pytest t.py", ""),  # somewhere else
        ("mypytest t.py", ""),  # the end of another word
        ("X=$(cat /etc/passwd) pytest t.py", ""),
        ("pytest t.py -x", ""),
    ],
)  # fmt: skip
def test_the_same_run_in_another_setting(tmp_path: Path, command: str, adopted: str):
    from meitapo.agent.guided import in_another_setting

    command, adopted = command.replace("{root}", str(tmp_path)), adopted.replace("{root}", str(tmp_path))
    assert in_another_setting(command, "pytest t.py", tmp_path) == adopted
