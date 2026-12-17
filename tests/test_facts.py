"""Facts Meitapo finds exactly in a project, for the model to reason from (agent/facts.py)."""

from __future__ import annotations

from pathlib import Path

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
    (tmp_path / "app").mkdir()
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
