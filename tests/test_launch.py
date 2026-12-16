"""How a project is started, found by the app (agent/launch.py, decision 103): what its files declare, and
what the model is shown and answers when they declare nothing."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from meitapo.agent import launch, structured
from meitapo.app import preview

# The shape of a real project's file: a health check whose own CMD is not what the image runs.
DOCKERFILE = """FROM python:3.12-slim
WORKDIR /app
COPY . .
EXPOSE 8000
HEALTHCHECK --interval=30s --retries=3 \\
    CMD python -c "import requests; requests.get('http://localhost:8000/health')"
# CMD ["python", "commented.py"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
"""


def test_a_dockerfiles_command_runs_here_on_a_free_port(tmp_path: Path):
    (tmp_path / "Dockerfile").write_text(DOCKERFILE)
    assert launch.declared(tmp_path) == launch.Found("uvicorn app.main:app --host 127.0.0.1 --port {port}", "Dockerfile")


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("FROM x\nEXPOSE 3000\nCMD node server.js --listen 0.0.0.0:3000", "node server.js --listen 127.0.0.1:{port}"),
        ('FROM x\nENTRYPOINT ["python"]\nCMD ["app.py"]', "python app.py"),
        ("FROM x\nENTRYPOINT python app.py\nCMD ignored", "python app.py"),
        ('FROM x\nENTRYPOINT ["/sbin/tini", "--"]\nCMD ["python", "app.py"]', "python app.py"),
        ('FROM x\nENTRYPOINT ["docker-entrypoint.sh"]\nCMD ["node", "a.js"]', "node a.js"),
        ('FROM x\nENTRYPOINT ["/sbin/tini", "-s", "--"]\nCMD ["python", "app.py"]', "python app.py"),
        ('FROM x\nENTRYPOINT ["/usr/bin/dumb-init", "--", "node", "a.js"]', "node a.js"),
        # The program at a path of the image is the image's copy of one of ours; its arguments stay.
        ('FROM x\nEXPOSE 80\nENTRYPOINT ["/usr/local/bin/python", "server.py"]\nCMD ["--port", "80"]', "python server.py --port {port}"),
        ('FROM x\nWORKDIR /app\nENTRYPOINT ["/app/serve.sh"]\nCMD ["--all"]', "./serve.sh --all"),
        ('FROM x\nENTRYPOINT ["/app/server"]\nCMD ["--verbose"]', ""),  # a program of the image only
        ('FROM x\nENTRYPOINT ["/docker-entrypoint.sh"]\nCMD ["--appendonly"]', ""),  # arguments, of no program
        ('FROM x\nENTRYPOINT ["./entrypoint.sh"]\nCMD ["web"]', "./entrypoint.sh web"),  # the project's own
        ('FROM x\nCMD ["sh", "-c", "python app.py --port ${PORT:-8000}"]', "python app.py --port ${PORT:-8000}"),
        ('FROM node AS build\nCMD ["npm", "test"]\nFROM node\nCMD ["npm", "run", "serve"]', "npm run serve"),
        ('FROM x\nWORKDIR /srv\nCMD ["python", "/srv/app/main.py"]', "python ./app/main.py"),
        ('FROM x\nEXPOSE 80\nCMD ["python", "app.py", "--workers", "800"]', "python app.py --workers 800"),
        ('FROM x\nCMD ["/usr/local/nowhere/server"]', ""),  # a program of the image only
        ('FROM nginx\nCOPY . /usr/share/nginx/html\nEXPOSE 80', ""),  # nothing of its own to run
        ('FROM x\nCMD ["python", "app.py"]\nHEALTHCHECK --retries=3 \\\n    CMD curl localhost', "python app.py"),
        ('FROM x\nCMD ["python", \\\n     "app.py"]', "python app.py"),
        ("", ""),
    ],
)  # fmt: skip
def test_the_forms_a_dockerfile_says_what_runs(tmp_path: Path, text: str, command: str):
    (tmp_path / "Dockerfile").write_text(text)
    found = launch.declared(tmp_path)
    assert (found.command if found else "") == command


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("dev:\n\techo\nrun: dev\n\techo\n", "make run"),
        ("serve:\n\tpython3 -m http.server\n", "make serve"),
        ("run := python\nSTART = 1\ntest:\n\tpytest\n", ""),  # variables are not targets
    ],
)
def test_a_makefiles_run_target(tmp_path: Path, text: str, command: str):
    (tmp_path / "Makefile").write_text(text)
    found = launch.declared(tmp_path)
    assert (found.command if found else "") == command


def test_the_declarations_have_an_order(tmp_path: Path):
    (tmp_path / "Makefile").write_text("run:\n\techo\n")
    assert launch.declared(tmp_path).source == "Makefile"  # type: ignore[union-attr]
    (tmp_path / "Dockerfile").write_text('FROM x\nCMD ["python", "a.py"]')
    assert launch.declared(tmp_path).source == "Dockerfile"  # type: ignore[union-attr]
    (tmp_path / "package.json").write_text('{"scripts": {"dev": "vite"}}')
    assert launch.declared(tmp_path) == launch.Found("npm run dev", "package.json")
    (tmp_path / "Procfile").write_text("web: python3 app.py")
    assert launch.declared(tmp_path) == launch.Found("python3 app.py", "Procfile")


def test_a_file_that_leads_out_of_the_project_or_to_a_secret_is_not_read(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "elsewhere").write_text("web: cat secrets")
    (project / ".env").write_text("web: python3 app.py")
    (project / "Procfile").symlink_to(tmp_path / "elsewhere")
    (project / "Makefile").symlink_to(project / ".env")
    assert launch.declared(project) is None
    assert launch.read_text(project, "Procfile") == "" and launch.read_text(project, "Makefile") == ""


def test_the_model_is_shown_the_files_that_say_how_to_start_and_no_secrets(tmp_path: Path):
    (tmp_path / "README.md").write_text("# Shop\n" + "words\n" * 500 + "```bash\nuvicorn app.main:app --reload\n```\n")
    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("app = FastAPI()\n")
    (tmp_path / ".env").write_text("TOKEN=hunter2\n")
    (tmp_path / "id_rsa").write_text("PRIVATE\n")
    for folder in (".venv", "node_modules"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "main.py").write_text("fetched\n")
    (tmp_path / "server.py").symlink_to(tmp_path / ".env")
    told = launch.facts(tmp_path, 10_000)
    assert "uvicorn app.main:app --reload" in told and "words" not in told  # the commands, not the prose
    assert "app = FastAPI()" in told and "fastapi\nuvicorn" in told and "app/main.py" in told
    for hidden in ("hunter2", "PRIVATE", "fetched", "id_rsa", ".venv", "node_modules"):
        assert hidden not in told


def test_what_the_model_is_shown_stays_within_its_limit_and_no_file_crowds_out_another(tmp_path: Path):
    for number in range(300):
        (tmp_path / f"page{number}.py").write_text("x = 1\n" * 100)
    (tmp_path / "README.md").write_text("notes\n" * 2000)
    (tmp_path / "requirements.txt").write_text("package\n" * 2000)
    (tmp_path / "pyproject.toml").write_text("[project]\n" * 2000)
    (tmp_path / "main.py").write_text("y = 2\n" * 2000)
    told = launch.facts(tmp_path, 3000)  # the least the app gives: a small model's context
    assert len(told) <= 3000
    for part in ("Files:", "notes", "package", "[project]", "y = 2"):
        assert part in told


def test_a_command_offered_says_what_it_would_do(tmp_path: Path):
    (tmp_path / "Procfile").write_text("web: rm -rf build && python3 app.py")
    assert preview.suggest(tmp_path).risks == ("deletes",)
    assert preview.suggest(tmp_path, "git push && python3 app.py").risks == ("sends",)


@pytest.mark.parametrize(
    ("answer", "command"),
    [
        ("uvicorn app:app --host 0.0.0.0 --port 8000", "uvicorn app:app --host 127.0.0.1 --port {port}"),
        ("`$ python3 app.py`", "python3 app.py"),
        ("\n flask run --port={port}\nthen open the page", "flask run --port={port}"),
        ("", ""),
        ("x" * 2000, ""),
    ],
)
def test_the_models_answer_as_a_command(answer: str, command: str):
    assert launch.clean(answer) == command


def ask(content: str, told: list[dict]) -> str:
    def model(request: httpx.Request) -> httpx.Response:
        told.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    async def run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            return await launch.guess(client, "http://model", "Files:\napp.py")

    return asyncio.run(run())


def test_the_model_is_asked_for_one_command_in_a_form():
    told: list[dict] = []
    assert ask(json.dumps({"command": "python3 app.py"}), told) == "python3 app.py"
    assert told[0]["response_format"]["type"] == "json_schema" and "app.py" in told[0]["messages"][-1]["content"]
    assert ask(json.dumps({"command": ""}), []) == ""


def test_an_answer_that_is_not_the_form_is_an_error():
    with pytest.raises(structured.StructuredError):
        ask("just run it", [])


def test_a_procfiles_command_listens_on_this_computer_only(tmp_path: Path):
    (tmp_path / "Procfile").write_text("web: gunicorn app:app -b 0.0.0.0:$PORT\n")
    assert launch.declared(tmp_path) == launch.Found("gunicorn app:app -b 127.0.0.1:$PORT", "Procfile")


@pytest.mark.parametrize(
    ("command", "bare"),
    [
        ("python3 -m http.server {port} --bind 127.0.0.1", True), ("python -m SimpleHTTPServer", True),
        ("npx http-server -p {port}", True), ("cd site && python3 -m http.server", True),
        ("python3 app.py", False), ("uvicorn my_http.server:app", False), ("node http-server.js", False),
    ],
)  # fmt: skip
def test_a_bare_file_server_is_known(command: str, bare: bool):
    assert launch.serves_files(command) is bare
