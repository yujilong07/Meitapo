"""The values of a project's secret files never reach the model (decision 119).

`.env`, a key, a login: the model sees that the file is there (its name, its size) and never
what is in it, however it asks: read, search, a link to it, a command. A copy for a trial run
holds the sample (`.env.example`) in its place. What the model needs to know of such a file is
in its sample, and the sample it may read and write.

The tests that run a command inside the sandbox are skipped where bubblewrap cannot work.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from meitapo import secretfiles
from meitapo.agent import sandbox, trial
from meitapo.agent.changes import ChangeLog
from meitapo.agent.tools import Command, Toolbox, run_command
from meitapo.agent.workspace import PathError, Policy, Workspace

REAL_PROBE = sandbox.probe
needs_bubblewrap = pytest.mark.skipif(REAL_PROBE().program is None, reason="bubblewrap cannot make a sandbox here")
REAL = "DB_PASSWORD=hunter2-real"
SAMPLE = "DB_PASSWORD=change-me"


def _project(home: Path) -> Path:
    project = home / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "app.py").write_text("import os\nPASSWORD = os.environ['DB_PASSWORD']\n")
    (project / ".env").write_text(REAL + "\n")
    (project / ".env.example").write_text(SAMPLE + "\n")
    (project / "deploy.key").write_text("-----BEGIN PRIVATE KEY-----real\n")
    return project


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = (tmp_path / "home").resolve()
    _project(home)
    return home


def policy(home: Path, access: str = "auto") -> Policy:
    return Policy(home=home, trusted=(Workspace(path=str(home / "project"), access=access),), base=home / "project")  # type: ignore[arg-type]


def box(home: Path, tmp_path: Path) -> Toolbox:
    return Toolbox(policy(home), ChangeLog(tmp_path / "changes"), "chat1")


# -- the rule: by name, and not for source code -------------------------------------------------


@pytest.mark.parametrize(
    ("path", "holds"),
    [(".env", True), (".env.local", True), ("config/.env.production", True), ("prod.env", True), ("server.pem", True),
     ("deploy.key", True), ("id_ed25519", True), (".npmrc", True), ("credentials.json", True), ("secrets.yml", True),
     ("service-account.json", True), (".envrc", True), (".ENV", True),
     # a sample is the shape of the file, not a secret; the public half of a key is public
     (".env.example", False), ("example.env", False), ("id_ed25519.pub", False), (".env.production.example", False),
     # source and documents named like a secret hold code, not values
     ("credentials.py", False), ("secrets.go", False), ("botocore/credentials.py", False), ("secrets.md", False),
     ("keys.ts", False), ("app.py", False), ("README.md", False)],
)  # fmt: skip
def test_a_file_for_secret_values_is_known_by_its_name_and_source_code_is_not_one(path: str, holds: bool):
    assert secretfiles.holds_values(path) is holds


def test_the_sample_of_a_secret_file_is_the_file_beside_it_that_has_no_values(tmp_path: Path):
    (tmp_path / ".env").write_text("A=1")
    assert secretfiles.sample_for(tmp_path / ".env") is None
    (tmp_path / ".env.sample").write_text("A=")
    assert secretfiles.sample_for(tmp_path / ".env") == tmp_path / ".env.sample"
    (tmp_path / ".env.example").write_text("A=")
    assert secretfiles.sample_for(tmp_path / ".env") == tmp_path / ".env.example"  # the usual name first
    (tmp_path / ".env.production").write_text("A=1")
    assert secretfiles.sample_for(tmp_path / ".env.production") == tmp_path / ".env.example"
    (tmp_path / ".env.production.example").write_text("A=")
    assert secretfiles.sample_for(tmp_path / ".env.production") == tmp_path / ".env.production.example"
    (tmp_path / "prod.env").write_text("A=1")
    (tmp_path / "example.env").write_text("A=")
    assert secretfiles.sample_for(tmp_path / "prod.env") == tmp_path / "example.env"
    (tmp_path / "deploy.key").write_text("K")
    assert secretfiles.sample_for(tmp_path / "deploy.key") is None


# -- the model's file tools ------------------------------------------------------------------------


def test_the_name_of_a_secret_file_is_listed_and_its_content_is_not_read(home: Path, tmp_path: Path):
    tools = box(home, tmp_path)
    listing = tools.run("list_dir", '{"path": "~/project"}')
    assert ".env  (" in listing.output and "deploy.key  (" in listing.output  # it is there, and the model may know
    read = tools.run("read_file", '{"path": "~/project/.env"}')
    assert read.failed and "hunter2" not in read.output
    assert "secret values" in read.output and "~/project/.env.example" in read.output  # the fact and the next step


def test_a_secret_file_without_a_sample_says_so_and_what_to_do(home: Path, tmp_path: Path):
    read = box(home, tmp_path).run("read_file", '{"path": "~/project/deploy.key"}')
    assert read.failed and "BEGIN" not in read.output
    assert "no sample" in read.output and "ask the user" in read.output.lower()


def test_the_sample_is_read_as_any_file(home: Path, tmp_path: Path):
    read = box(home, tmp_path).run("read_file", '{"path": "~/project/.env.example"}')
    assert not read.failed and SAMPLE in read.output


def test_a_search_never_finds_a_line_of_a_secret_file_and_still_finds_the_code(home: Path, tmp_path: Path):
    tools = box(home, tmp_path)
    found = tools.run("search_files", '{"text": "DB_PASSWORD", "path": "~/project"}').output
    assert "hunter2" not in found and "src/app.py" in found and ".env.example" in found and "~/project/.env:" not in found
    asked = tools.run("search_files", '{"text": "hunter2", "path": "~/project"}')
    assert "hunter2-real" not in asked.output  # not even as the text searched for in the answer's lines
    direct = tools.run("search_files", '{"text": "DB_PASSWORD", "path": "~/project/.env"}')
    assert direct.failed and "hunter2" not in direct.output  # a file named: refused, never "no matches"


def test_find_files_lists_the_secret_files_by_name(home: Path, tmp_path: Path):
    found = box(home, tmp_path).run("find_files", '{"pattern": ".env*", "path": "~/project"}').output
    assert "~/project/.env" in found.splitlines() and "~/project/.env.example" in found.splitlines()


def test_a_link_with_a_harmless_name_to_a_secret_file_is_the_secret_file(home: Path, tmp_path: Path):
    link = home / "project" / "settings.txt"
    try:
        link.symlink_to(home / "project" / ".env")
    except OSError:
        pytest.skip("no symlinks here")
    tools = box(home, tmp_path)
    assert tools.run("read_file", '{"path": "~/project/settings.txt"}').failed
    found = tools.run("search_files", '{"text": "DB_PASSWORD", "path": "~/project"}').output
    assert "hunter2" not in found and "settings.txt" not in found


def test_the_model_never_writes_or_edits_a_secret_file_and_may_write_its_sample(home: Path, tmp_path: Path):
    tools = box(home, tmp_path)
    write = tools.run("write_file", '{"path": "~/project/.env", "content": "DB_PASSWORD=x"}')
    assert write.failed and ".env.example" in write.output and "never" in write.output
    edit = tools.run("edit_file", '{"path": "~/project/.env", "old_text": "hunter2-real", "new_text": "x"}')
    assert edit.failed and "hunter2" not in edit.output
    new = tools.run("write_file", '{"path": "~/project/prod.env", "content": "A=1"}')
    assert new.failed  # a secret file that does not exist yet is just as refused
    ok = tools.run("write_file", '{"path": "~/project/.env.example", "content": "DB_PASSWORD=\\n"}')
    assert not ok.failed
    assert (home / "project" / ".env").read_text() == REAL + "\n"


def test_a_command_that_names_a_secret_file_is_never_allowed_by_a_rule(home: Path):
    p = policy(home)
    assert not p.reachable(home / "project" / ".env") and p.reachable(home / "project" / ".env.example")
    assert not p.reachable(home / "project" / "deploy.key") and p.reachable(home / "project" / "src" / "app.py")


def test_writing_a_secret_file_is_refused_by_the_policy(home: Path):
    with pytest.raises(PathError, match="secret values"):
        policy(home).check_write(home / "project" / ".env")
    assert policy(home).check_write(home / "project" / ".env.example") is True


# -- the sandbox: a command sees the sample, never the file --------------------------------------


def test_the_secret_files_of_the_project_are_masked_by_their_sample_or_by_nothing(home: Path):
    project = (home / "project").resolve()
    (project / "node_modules" / "pkg").mkdir(parents=True)
    (project / "node_modules" / "pkg" / ".env").write_text("NOT-THE-PROJECTS")
    (project / "src" / "prod.env").write_text("X=1")
    found = sandbox.masked((project,))
    assert found[project / ".env"] == project / ".env.example"
    assert found[project / "deploy.key"] == Path(os.devnull)  # no sample: an empty file
    assert project / "src" / "prod.env" in found and not any("node_modules" in str(p) for p in found)
    assert project / ".env.example" not in found and project / "src" / "app.py" not in found


def test_the_argv_binds_the_sample_over_the_secret_file_after_the_writable_folder(home: Path):
    project = (home / "project").resolve()
    conf = sandbox.confine(sandbox.Probe("/usr/bin/bwrap"), policy(home), project)
    assert conf is not None and conf.masked[project / ".env"] == project / ".env.example"
    line = sandbox.argv(conf, "cat .env", project)
    bind = line.index(str(project), line.index("--bind"))
    mask = [i for i, word in enumerate(line) if word == str(project / ".env") and line[i - 1] == str(project / ".env.example")]
    assert mask and mask[0] > bind and line[mask[0] - 2] == "--ro-bind"


@pytest.fixture
def outside_tmp() -> Iterator[Path]:
    """A project outside /tmp: the sandbox's /tmp is private, a folder there would vanish inside it."""
    base = Path("/var/tmp")
    if not base.is_dir():
        pytest.skip("no /var/tmp to keep a test home outside /tmp")
    root = Path(tempfile.mkdtemp(prefix="meitapo-values-", dir=base)).resolve()
    try:
        _project(root / "home")
        yield root / "home"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _confined(home: Path, command: str):
    project = (home / "project").resolve()
    conf = sandbox.confine(REAL_PROBE(), policy(home), project)
    return run_command(Command(command=command, cwd=project, shown_cwd="~/project", confinement=conf))


@needs_bubblewrap
def test_a_confined_command_reads_the_sample_where_the_secret_file_is(outside_tmp: Path):
    code, out = _confined(outside_tmp, "cat .env; echo ---; cat deploy.key; echo ---; cat .env.example")
    assert "hunter2" not in out and "real" not in out.replace("sample", "")
    assert out.count(SAMPLE) == 2  # the sample, as .env and as itself


@needs_bubblewrap
def test_a_confined_command_cannot_change_the_secret_file_and_the_file_is_as_it_was(outside_tmp: Path):
    code, out = _confined(outside_tmp, "echo 'DB_PASSWORD=stolen' > .env; echo $?; rm .env; echo $?")
    assert (outside_tmp / "project" / ".env").read_text() == REAL + "\n"


@needs_bubblewrap
def test_a_confined_command_through_a_link_or_a_copy_gets_the_sample_too(outside_tmp: Path):
    project = outside_tmp / "project"
    (project / "settings.txt").symlink_to(project / ".env")
    code, out = _confined(outside_tmp, "cat settings.txt; cp .env copy.txt; cat copy.txt; grep -r hunter2 . || echo none")
    assert "hunter2" not in out and out.count(SAMPLE) >= 2 and "none" in out


@needs_bubblewrap
def test_a_secret_file_made_by_a_command_is_masked_at_the_next_one(outside_tmp: Path):
    project = outside_tmp / "project"
    (project / ".env").unlink()
    (project / ".env.example").unlink()
    _confined(outside_tmp, "echo 'TOKEN=made-by-a-command' > .env")
    code, out = _confined(outside_tmp, "cat .env; echo end")
    assert "made-by-a-command" not in out and out.strip().endswith("end")


# -- a trial runs in a copy: the sample stands in for the file, on every system ----------------------


def test_a_trial_copy_holds_the_sample_in_place_of_the_secret_file(home: Path):
    project = home / "project"
    (project / "src" / "prod.env").write_text("X=real")
    (project / "src" / "example.env").write_text("X=sample")
    copy = home / "copy"
    assert trial._copy_project(project, copy)
    assert (copy / ".env").read_text() == SAMPLE + "\n"  # the sample's content, under the file's name
    assert not (copy / "deploy.key").exists()  # no sample: not copied
    assert (copy / "src" / "prod.env").read_text() == "X=sample"
    assert (copy / ".env.example").read_text() == SAMPLE + "\n" and (copy / "src" / "app.py").exists()
    assert "real" not in "".join(p.read_text() for p in copy.rglob("*") if p.is_file())


def test_a_trial_program_reads_the_sample_and_not_the_secret(home: Path):
    project = home / "project"
    (project / "show.py").write_text("print(open('.env').read())\n")
    result = trial.trial(f"{shlex.quote(sys.executable)} show.py", project, "program")
    assert result.ok and SAMPLE in result.output and "hunter2" not in result.output


def test_a_guided_step_never_reads_the_content_of_a_secret_file(home: Path):
    from meitapo.app import chat as chat_module

    project = home / "project"
    assert chat_module._read_text(project / ".env") is None and chat_module._read_text(project / "deploy.key") is None
    assert chat_module._read_text(project / ".env.example") == SAMPLE + "\n"
    assert chat_module._read_text(project / "src" / "app.py") is not None and chat_module._read_text(project / "gone") is None


def test_what_a_command_sees_in_place_of_each_secret_file_is_listed_by_the_names_the_user_knows(home: Path):
    project = (home / "project").resolve()
    (project / "src" / "prod.env").write_text("X=1")
    conf = sandbox.confine(sandbox.Probe("/usr/bin/bwrap"), policy(home), project)
    assert conf is not None
    assert sandbox.samples(conf, project) == [
        sandbox.Sample(".env", ".env.example"), sandbox.Sample("deploy.key", ""), sandbox.Sample("src/prod.env", ""),
    ]  # a file with no sample shows nothing: ""
    assert sandbox.samples(None, project) == []  # no sandbox, no masks: the program reads the file itself
