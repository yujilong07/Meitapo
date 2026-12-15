"""The sandbox an approved command runs in (agent/sandbox.py, decision 93): what it may write,
what it may not see, and what happens where bubblewrap is missing or cannot run.

The argument and probe tests need no bubblewrap. The tests that run a command inside it
are skipped where the real probe fails; the suite's other tests run without a sandbox
(tests/conftest.py), so only these check the confinement itself.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from meitapo.agent import sandbox
from meitapo.agent.permissions import CommandRule
from meitapo.agent.tools import Command, run_command
from meitapo.agent.workspace import PathError, Policy
from meitapo.hardware.types import Note
from scripted import call, run_task, sse, words

# Captured before conftest replaces the probe with a "missing" one for the tests.
REAL_PROBE = sandbox.probe
WORKS = REAL_PROBE().program is not None
needs_bubblewrap = pytest.mark.skipif(not WORKS, reason="bubblewrap cannot make a sandbox on this machine")
DONE = json.dumps({"waits": False, "goes_on": False, "options": []})


def _layout(home: Path) -> Path:
    (home / "project" / "src").mkdir(parents=True)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (home / ".netrc").write_text("machine example.org password SECRET")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    (home / ".local" / "share" / "meitapo" / "settings.json").write_text('{"token": "MEITAPO"}')
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text("oauth_token: GHTOKEN")
    return home.resolve()


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return _layout(tmp_path / "home")


@pytest.fixture
def outside_tmp() -> Iterator[Path]:
    """A home folder outside /tmp. The sandbox's /tmp is private, so a folder under pytest's
    /tmp would vanish inside the command and the checks would pass for the wrong reason."""
    base = Path("/var/tmp")
    if not base.is_dir():
        pytest.skip("no /var/tmp to keep a test home outside /tmp")
    root = Path(tempfile.mkdtemp(prefix="meitapo-sandbox-", dir=base)).resolve()
    try:
        yield _layout(root / "home")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def policy_for(home: Path, base: Path | None = None) -> Policy:
    return Policy(home=home, private=(home / ".local" / "share" / "meitapo",), base=base)


def fake(program: str | None = "/usr/bin/bwrap") -> sandbox.Probe:
    return sandbox.Probe(program, None)


# -- the command line (no bubblewrap needed) ----------------------------------------------


def test_the_system_is_read_only_and_only_the_work_is_written(home: Path):
    project = (home / "project").resolve()
    conf = sandbox.Confinement(program="bwrap", writable=(project,), hidden=())
    line = sandbox.argv(conf, "make test", project)
    assert line[:1] == ["bwrap"]
    assert line[line.index("--ro-bind") : line.index("--ro-bind") + 3] == ["--ro-bind", "/", "/"]
    assert line[line.index("--bind") : line.index("--bind") + 3] == ["--bind", str(project), str(project)]
    assert line[line.index("--chdir") : line.index("--chdir") + 2] == ["--chdir", str(project)]


def test_the_command_stays_one_argument_for_bash(home: Path):
    """Nothing here splits or quotes the model's line: bash reads it as before."""
    conf = sandbox.Confinement(program="bwrap", writable=(), hidden=())
    line = sandbox.argv(conf, "echo a; echo $(whoami) > x", home)
    assert line[-4:] == ["--", "bash", "-lc", "echo a; echo $(whoami) > x"]


def test_a_hidden_folder_is_emptied_and_a_hidden_file_is_bound_over(home: Path):
    folder = home / ".ssh"
    file = home / ".netrc"
    missing = home / ".docker" / "config.json"
    conf = sandbox.Confinement(program="bwrap", writable=(), hidden=(folder, file, missing))
    line = sandbox.argv(conf, "true", home)
    assert ["--tmpfs", str(folder)] == line[line.index(str(folder)) - 1 : line.index(str(folder)) + 1]
    assert ["--ro-bind", "/dev/null", str(file)] == line[line.index(str(file)) - 2 : line.index(str(file)) + 1]
    assert str(missing) not in line  # nothing to mount over: skipped, not an error


def test_the_work_folder_and_the_project_are_writable_but_never_home(home: Path):
    project = (home / "project").resolve()
    cache = home / ".cache"
    cache.mkdir()
    policy = policy_for(home, base=project)
    assert sandbox.writable(policy, project) == (project, cache.resolve())
    assert home.resolve() not in sandbox.writable(policy, home)  # ~ itself stays read-only
    assert sandbox.writable(policy, home) == (project, cache.resolve())  # the project still counts


def test_secret_places_and_meitapos_data_are_hidden(home: Path):
    hidden = sandbox.hidden(policy_for(home))
    for place in (".ssh", ".config/gh", ".local/share/meitapo", ".netrc"):
        assert (home / place).resolve() in hidden


def test_the_gh_login_folder_is_a_secret_place_for_the_model_too(home: Path):
    with pytest.raises(PathError, match="private credentials"):
        policy_for(home).locate("~/.config/gh/hosts.yml")


# -- the probe: never raises, says why when there is no sandbox -----------------------------


def test_no_bubblewrap_is_a_missing_note_not_an_error():
    found = REAL_PROBE(which=lambda name: None)
    assert found.program is None and found.note is not None and found.note.code == "sandbox.missing"


def test_bubblewrap_that_cannot_start_is_a_failed_note_with_the_reason():
    def boom(*args, **kwargs):
        raise OSError("no such file")

    found = REAL_PROBE(which=lambda name: "/usr/bin/bwrap", run=boom)
    assert found.program is None and found.note is not None and found.note.code == "sandbox.failed"
    assert "no such file" in found.note.message


def test_bubblewrap_that_refuses_says_its_last_line():
    def refused(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=b"warning\nCreating new namespace failed\n")

    found = REAL_PROBE(which=lambda name: "/usr/bin/bwrap", run=refused)
    assert found.program is None and found.note is not None
    assert found.note.message.endswith("Creating new namespace failed")


def test_a_working_bubblewrap_is_the_program_to_use():
    def ok(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    assert REAL_PROBE(which=lambda name: "/usr/bin/bwrap", run=ok) == sandbox.Probe("/usr/bin/bwrap", None)


def test_without_a_sandbox_there_is_no_confinement(home: Path):
    missing = sandbox.Probe(None, Note(code="sandbox.missing", message="x"))
    assert sandbox.confine(missing, policy_for(home), home) is None


# -- a real command inside bubblewrap -------------------------------------------------------


def _confined(home: Path, command: str, timeout: float | None = None):
    project = (home / "project").resolve()
    conf = sandbox.confine(REAL_PROBE(), policy_for(home, base=project), project)
    cmd = Command(command=command, cwd=project, shown_cwd="~/project", confinement=conf)
    return run_command(cmd, **({"timeout": timeout} if timeout is not None else {}))


@needs_bubblewrap
def test_a_confined_command_writes_in_the_project_and_the_system_stays_read_only(outside_tmp: Path):
    mounts = "awk '$5 == \"/\" {print $6}' /proc/self/mountinfo"  # the options of the root mount
    code, out = _confined(outside_tmp, f"echo made > project-file && cat project-file; {mounts}")
    assert code == 0
    assert (outside_tmp / "project" / "project-file").read_text().strip() == "made"
    assert "made" in out and "ro" in out.split()[-1].split(",")


@needs_bubblewrap
def test_a_confined_command_cannot_read_a_secret_folder_or_file(outside_tmp: Path):
    home = outside_tmp
    code, out = _confined(
        home,
        f"cat {home}/.ssh/id_ed25519; echo ---; cat {home}/.netrc; echo ---; "
        f"cat {home}/.local/share/meitapo/settings.json; echo ---; cat {home}/.config/gh/hosts.yml",
    )
    assert "PRIVATE KEY" not in out and "SECRET" not in out and "MEITAPO" not in out and "GHTOKEN" not in out
    # Four refusals, and no text of any of them: the folders are emptied, .netrc has /dev/null
    # bound over it (its reads are refused). cat says them in the system's language.
    assert out.count("cat:") == 4


@needs_bubblewrap
def test_a_confined_command_cannot_write_into_home(outside_tmp: Path):
    home = outside_tmp
    code, out = _confined(home, f"touch {home}/outside-file 2>&1; echo exit $?")
    assert not (home / "outside-file").exists()
    assert "exit 0" not in out


@needs_bubblewrap
def test_a_file_a_confined_command_writes_in_tmp_is_not_on_the_host(outside_tmp: Path):
    marker = f"sandbox-marker-{time.monotonic_ns()}"
    code, _ = _confined(outside_tmp, f"echo x > /tmp/{marker}")
    assert code == 0
    assert not Path("/tmp", marker).exists()


@needs_bubblewrap
def test_a_confined_command_that_hangs_is_still_stopped_at_its_timeout(outside_tmp: Path):
    started = time.monotonic()
    code, _ = _confined(outside_tmp, "sleep 30", timeout=2)
    assert code is None and time.monotonic() - started < 20


# -- the chat: the card says what the command ran in -----------------------------------------


def allow(pattern: str) -> CommandRule:
    return CommandRule(pattern=pattern, effect="allow", folder="")


def _task(home: Path, tmp_path: Path, probe):
    step = call("run_command", {"command": "touch made", "cwd": "~/project"})
    return run_task(
        home, tmp_path, "Запусти.", [sse(step), words("Готово.")], guided=[DONE], trusted=(), decide="reject",
        rules=[allow("touch *")], sandbox_probe=probe,
    )  # fmt: skip


def _commands(chat):
    return [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]


def test_a_command_card_says_it_ran_without_a_sandbox_and_why(home: Path, tmp_path: Path):
    chat, _ = _task(home, tmp_path, lambda: sandbox.Probe(None, Note(code="sandbox.missing", message="x")))
    card = _commands(chat)[0].command
    assert (home / "project" / "made").exists()  # the rule allowed it, as before
    assert card.sandbox == "off" and card.sandbox_code == "sandbox.missing"


@needs_bubblewrap
def test_a_command_card_says_it_ran_in_a_sandbox_and_the_file_is_made(home: Path, tmp_path: Path):
    chat, _ = _task(home, tmp_path, REAL_PROBE)
    card = _commands(chat)[0].command
    assert (home / "project" / "made").exists()
    assert card.sandbox == "on" and card.sandbox_code == ""
