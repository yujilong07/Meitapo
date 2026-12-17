"""Facts Meitapo finds exactly in a project, for the model to reason from (agent/facts.py)."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from meitapo.agent import facts

SAMPLE = """# DeskFlow
DATABASE_URL=postgresql://deskflow:deskflow@localhost:5432/deskflow
REDIS_URL=redis://localhost:6379/0
DEBUG=True
"""
DATABASE = """import os
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/deskflow")
engine = create_async_engine(DATABASE_URL)
"""


def trace(root: Path, relative: str) -> str:
    return (
        f'  File "{root}/{relative}", line 9, in init_db\n    engine = create_async_engine(DATABASE_URL)\n'
        "sqlalchemy.exc.InvalidRequestError: The asyncio extension requires an async driver to be used.\n"
    )


def project(tmp_path: Path) -> Path:
    (tmp_path / "app").mkdir(parents=True)
    (tmp_path / "app" / "database.py").write_text(DATABASE)
    (tmp_path / "app" / "main.py").write_text('import os\nDEBUG = os.environ.get("DEBUG")\n')
    (tmp_path / ".env.example").write_text(SAMPLE)
    return tmp_path


def test_a_setting_the_failing_file_reads_comes_with_the_sample_value(tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the engine would not start, and the cause was in `.env` (a URL for the
    synchronous driver), which the model never saw. The failure names app/database.py; what that file reads from
    the environment is given with the value the project's sample (.env.example) holds."""
    root = project(tmp_path)
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "DATABASE_URL" in found and "app/database.py" in found
    assert "postgresql://deskflow:deskflow@localhost:5432/deskflow" in found
    assert ".env.example" in found
    assert "change a value in .env.example" in found  # the real .env is the user's; the sample is what a check runs with


def test_a_value_that_differs_from_the_default_in_the_code_says_which_wins(tmp_path: Path):
    """The code's own default was right (`postgresql+asyncpg://`), the sample's value overrode it (`postgresql://`),
    and Qwen3.5 9B (DeskFlow) read the default as the setting: it edited the line that was already correct. Both are
    given, with the one the program gets."""
    root = project(tmp_path)
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "default in the code: postgresql+asyncpg://user:pass@localhost/deskflow" in found
    assert "used only when the setting is not given" in found
    (root / ".env.example").write_text("DATABASE_URL=postgresql+asyncpg://user:pass@localhost/deskflow\n")
    same = facts.settings(trace(root, "app/database.py"), root)
    assert "default in the code" not in same  # one value: nothing to tell apart


def test_a_setting_with_no_value_in_the_sample_still_gives_the_default(tmp_path: Path):
    root = project(tmp_path)
    (root / ".env.example").write_text("REDIS_URL=redis://localhost\n")
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "no value in the sample" in found and "default in the code: postgresql+asyncpg://" in found
    (root / "app" / "main.py").write_text("const url = process.env.API_URL || 'http://localhost:9000';\n")
    js = facts.settings("main.py\n  File app/main.py line 1", root)
    assert "default in the code: http://localhost:9000" in js


def test_a_value_a_compose_file_gives_is_told_beside_the_sample(tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the sample and the code's default had the right address (`postgresql+asyncpg://`),
    and docker-compose.yml gave the containers another. The model read the two that were right, and changed packages."""
    root = project(tmp_path)
    (root / ".env.example").write_text("DATABASE_URL=postgresql+asyncpg://deskflow@localhost/deskflow\n")
    (root / "docker-compose.yml").write_text(
        "services:\n  app:\n    environment:\n      - DATABASE_URL=postgresql://deskflow@postgres/deskflow\n"
        "  worker:\n    environment:\n      DATABASE_URL: 'postgresql://deskflow@postgres/deskflow'  # the same\n"
        "      # DATABASE_URL: sqlite:///old.db\n      DATABASE_URL_OLD: x\n"
    )
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "postgresql+asyncpg://deskflow@localhost/deskflow" in found and "sqlite" not in found
    assert "docker-compose.yml gives the containers postgresql://deskflow@postgres/deskflow (lines 4, 7)" in found
    (root / ".env.example").unlink()
    assert "docker-compose.yml gives the containers" in facts.settings(trace(root, "app/database.py"), root)


def test_in_a_container_the_compose_files_value_is_the_one_the_program_got(tmp_path: Path):
    """The output of a container: the value the compose file gives comes first, and the sample, which the container does
    not read, is not told. A setting the compose file leaves to `.env` is told as everywhere."""
    root = project(tmp_path)
    (root / "app" / "database.py").write_text(DATABASE + 'CACHE = os.environ["REDIS_URL"]\n')
    compose = root / "docker-compose.yml"
    compose.write_text("services:\n  app:\n    environment:\n      - DATABASE_URL=postgresql://deskflow@postgres/deskflow\n")
    log = trace(Path("/app"), "app/database.py")
    found = facts.settings(log, root, contained=True)
    url, cache = [line for line in found.splitlines() if line.startswith("- ")]
    assert url.startswith("- DATABASE_URL (read in app/database.py): docker-compose.yml gives the containers postgresql://deskflow@postgres")
    assert "@localhost:5432" not in url and "default in the code: postgresql+asyncpg://" in url
    assert "redis://localhost:6379/0" in cache and "change a value in .env.example" in found
    compose.write_text(compose.read_text() + "      - REDIS_URL=redis://redis:6379/0\n")
    alone = facts.settings(log, root, contained=True)
    assert ".env.example" not in alone and "redis://redis:6379/0 (line 5)" in alone
    compose.write_text(compose.read_text().replace("postgresql://deskflow@postgres", "postgresql+asyncpg://user:pass@localhost"))
    assert "default in the code" not in facts.settings(log, root, contained=True)  # one value: nothing to tell apart


def test_the_end_of_an_output_keeps_the_projects_own_lines(tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): an app in a container ended with "No module named 'psycopg2'". The end of its output
    named libraries only. The line that gave them the address, in app/database.py, was above the cut, and the model
    installed the driver that the project forbids, in two runs, and took it out again."""
    root = project(tmp_path)
    library = '  File "/usr/local/lib/python3.12/site-packages/sqlalchemy/create.py", line 9, in warned\n    return fn(*args)\n           ^^^^^^^^^\n'
    log = (
        "INFO:     Waiting for application startup.\nTraceback (most recent call last):\n"
        + library
        + '  File "/app/app/main.py", line 23, in lifespan\n    init_db()\n'
        + '  File "/app/app/database.py", line 17, in init_db\n    engine = create_async_engine(DATABASE_URL)\n             ^^^^^^^\n'
        + library * 40
        + "ModuleNotFoundError: No module named 'psycopg2'\n\nERROR:    Application startup failed. Exiting.\n"
    )
    shown = facts.end_of(log, 1000, root)
    assert 600 < len(shown) <= 1000
    assert "app/main.py" in shown and 'database.py", line 17' in shown and "create_async_engine(DATABASE_URL)" in shown
    assert "No module named 'psycopg2'" in shown and shown.endswith("Exiting.")
    assert "^^^" not in shown  # drawn under the code: the first to go
    assert "DATABASE_URL (read in app/database.py)" in facts.settings(shown, root)
    assert facts.end_of("one\ntwo\n", 1000, root) == "one\ntwo"
    assert facts.end_of("x" * 3000, 1000, root) == "[…] " + "x" * 996  # one line longer than the limit


@pytest.mark.parametrize(
    ("line", "ran", "number"),
    [
        ("command: arq run app.main:app", "arq run app.main:app", 6),
        ("command: 'arq run app.main:app'  # the queue", "arq run app.main:app", 6),
        ('command: ["arq", "run", "app.main:app"]', "arq run app.main:app", 6),
        ("command: arq run app.main:app", "docker-entrypoint.sh arq run app.main:app", 6),  # the image's entrypoint before it
        ("command: sh -c \"alembic upgrade head && arq run\"", "sh -c 'alembic upgrade head && arq run'", 6),
        ("command:\n      - arq\n      # the queue\n      - 'run'\n      - app.main:app", "arq run app.main:app", 6),
        ("command:\n    - arq\n    environment:\n    - A=b", "arq", 6),
        ("command: arq app.main", "arq run app.main:app", 0),  # the file was changed after the container was made
        ("image: tool", "arq run app.main:app", 0),  # the image's own command
        ("image: tool", "uvicorn app.main:app", 0),  # another service's, above it and below it
        ("image: tool", "celery beat", 0),
    ],
)
def test_finds_the_line_of_a_compose_file_that_a_container_ran(tmp_path: Path, line: str, ran: str, number: int):
    (tmp_path / "docker-compose.yml").write_text(
        f"services:\n  web:\n    command: uvicorn app.main:app\n  worker: &worker\n    image: x\n    {line}\n"
        "  beat:\n    command: celery beat\nvolumes:\n  data:\n"
    )
    file, found = facts.composed_command(tmp_path, "worker", shlex.split(ran))
    assert (file, found) == (("docker-compose.yml", number) if number else ("", 0))


@pytest.mark.parametrize(
    ("path", "own"),
    [
        ("app/main.py", "app/main.py"),
        ("{root}/app/main.py", "app/main.py"),
        ("/app/app/main.py", "app/main.py"),  # the project in a container's folder
        ("/usr/src/app/./app/main.py", "app/main.py"),
        ("C:\\src\\app\\main.py", "app/main.py"),
        ("/usr/local/lib/python3.12/site-packages/app/main.py", ""),  # a library with a file of the same name
        ("/usr/local/lib/python3.12/run.py", ""),
        ("/usr/local/go/src/net/http/run.py", ""),
        ("{root}/.venv/lib/python3.12/site-packages/app/main.py", ""),
        ("/app/app/other.py", ""),
        ("../../app/main.py", "app/main.py"),
        ("Db.java", "src/main/java/shop/Db.java"),  # a JVM names the file alone
        ("shop/Db.java", "src/main/java/shop/Db.java"),  # from a folder of the project
        ("ArrayList.java", ""),
        ("util.py", ""),  # two of the project's have this name
        ("/opt/other/shop/Db.java", ""),
    ],
)
def test_knows_the_projects_own_file_by_a_path_in_an_output(tmp_path: Path, path: str, own: str):
    root = project(tmp_path)
    (root / "run.py").write_text("")
    for name in ("src/main/java/shop/Db.java", "app/util.py", "tests/util.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("")
    inside = root / ".venv" / "lib" / "python3.12" / "site-packages" / "app"
    inside.mkdir(parents=True)
    (inside / "main.py").write_text("")
    assert facts.own_file(path.format(root=root), root) == own


@pytest.mark.parametrize(
    "line",
    [
        '  File "{root}/app/main.py", line 3, in start', "    at start (/app/app/main.py:3:14)", "app/main.py(3,14): error TS2304: x",
        "app/main.py:3: error: x", "\t/app/app/main.py:3 +0x1d", "   at Start() in /app/app/main.py:line 3", "in /app/app/main.py on line 3",
        "   at start (file:///app/app/main.py:3:14)", "             at ./app/main.py:3:14", "\tat shop.Main.start(main.py:3)",
    ],
)  # fmt: skip
def test_keeps_a_line_that_names_a_line_of_the_projects_file(tmp_path: Path, line: str):
    """As the languages write it: Python, JS, TypeScript, C, Go, C#, PHP, ES modules, Rust, Java."""
    root = project(tmp_path / "with a space")
    line = line.format(root=root)
    other = "    at wrap (/app/node_modules/lib/app/main.py:9:1)\n" * 40
    assert line in facts.end_of(f"{line}\n{other}Error: it fell\n", 600, root)
    named = "INFO: reloads app/main.py on a change\n"  # the file, and no line of it: nothing that failed
    assert named not in facts.end_of(f"{named}{other}Error: it fell\n", 600, root)


def test_a_test_is_named_by_its_file(tmp_path: Path):
    root = project(tmp_path)
    assert list(facts.named_files("FAILED app/main.py::test_start - KeyError: 'DEBUG'", root)) == ["app/main.py"]


def test_a_folder_that_is_no_project_is_not_searched_to_its_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A command may run in the user's home: looking for the file a name belongs to ends after so many entries."""
    for n in range(30):
        (tmp_path / f"{n:02}").mkdir()
    (tmp_path / "29" / "db.py").write_text("")
    assert facts.own_file("db.py", tmp_path) == "29/db.py"
    monkeypatch.setattr(facts, "MAX_LOOKED_AT", 20)
    assert facts.code_files(tmp_path) == [] and facts.own_file("db.py", tmp_path) == ""


def test_the_same_trace_again_takes_no_room(tmp_path: Path):
    """A container that starts again and again writes the same trace each time: its lines are kept once, with the others."""
    root = project(tmp_path)
    library = '  File "/usr/lib/python3/site-packages/orm/load.py", line 9, in load\n    return fn(*args)\n'
    first = f'  File "/app/app/main.py", line 1, in start\n    connect()\n{library * 9}OldError: another failure\n'
    again = f'  File "/app/app/database.py", line 7, in connect\n    engine = create(URL)\n{library * 9}LoadError: no driver\n'
    shown = facts.end_of(first + again * 12, 700, root)
    assert len(shown) <= 700 and shown.count("app/database.py") == 1 and shown.count("app/main.py") == 1


def test_a_setting_only_other_files_read_is_left_out(tmp_path: Path):
    root = project(tmp_path)
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "DEBUG" not in found and "REDIS_URL" not in found


def test_the_real_env_file_is_never_read(tmp_path: Path):
    root = project(tmp_path)
    (root / ".env").write_text("DATABASE_URL=postgresql://admin:hunter2@prod.example.com/db\n")
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "hunter2" not in found and "prod.example.com" not in found
    assert "postgresql://deskflow:deskflow@localhost" in found  # the sample's


def test_without_a_sample_the_setting_is_named_and_said_to_have_none(tmp_path: Path):
    root = project(tmp_path)
    (root / ".env.example").unlink()
    found = facts.settings(trace(root, "app/database.py"), root)
    assert "DATABASE_URL" in found and "no sample" in found


def test_settings_are_read_the_same_way_in_other_languages(tmp_path: Path):
    (tmp_path / "server.js").write_text("const port = process.env.PORT || 3000;\nconst db = process.env['DB_HOST'];\n")
    (tmp_path / ".env.example").write_text("PORT=8080\nDB_HOST=localhost\n")
    output = f"Error: listen EACCES\n    at Object.<anonymous> ({tmp_path}/server.js:1:14)\n"
    found = facts.settings(output, tmp_path)
    assert "PORT" in found and "8080" in found and "DB_HOST" in found and "localhost" in found


def test_nothing_is_said_when_the_failure_names_no_file_that_reads_settings(tmp_path: Path):
    root = project(tmp_path)
    (root / "app" / "util.py").write_text("def add(a, b):\n    return a + b\n")
    assert facts.settings(trace(root, "app/util.py"), root) == ""
    assert facts.settings("", root) == ""
