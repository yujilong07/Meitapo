"""The user's own instructions and a project's (AGENTS.md) reach the model."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from scripted import call, run_task, sse, words
from test_app import ORIGIN, _app

from meitapo.agent import instructions
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.server import TOKEN_HEADER

RULES = "# Shop\nTests: python -m pytest -q\nNever edit vendor/.\n"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop").mkdir(parents=True)
    (home / "shop" / "main.py").write_text("print('shop')\n")
    (home / "shop" / "AGENTS.md").write_text(RULES)
    (home / "shop" / "CLAUDE.md").write_text("Read AGENTS.md (this one is not read).\n")
    (home / "notes.txt").write_text("buy milk\n")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("PRIVATE KEY\n")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def policy(home: Path) -> Policy:
    return Policy(home=home, private=(home / ".local" / "share" / "meitapo",))


def in_project(folder: str = "~/shop"):
    def make(chats: ChatService):
        project = chats.new_project(folder)
        return chats.get(chats.new_feature(project.id, "Огляд").chat_id)

    return make


def test_the_model_is_told_the_users_and_the_projects_instructions(home: Path, tmp_path: Path):
    chat, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("list_dir", {"path": "~/shop"})), sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=in_project(), instructions="  Пиши коротко.  ",
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "The user's instructions, follow them:\nПиши коротко." in system
    assert f"The project's instructions, from ~/shop/AGENTS.md, follow them:\n{RULES.strip()}" in system
    assert "not read" not in system  # AGENTS.md first; CLAUDE.md only without it
    assert system.index("Reply in") < system.index("Пиши коротко.") < system.index("# Shop")  # last: they win
    assert all(r["messages"][0] == model.stepped[0]["messages"][0] for r in model.stepped)  # one prefix: cached

    _, plain = run_task(
        home, tmp_path / "plain", "Привіт", [sse(call("answer", {})), words("Привіт!")], instructions="Пиши коротко."
    )  # fmt: skip
    system = plain.stepped[0]["messages"][0]["content"]
    assert "Пиши коротко." in system and "project's instructions" not in system
    _, none = run_task(home, tmp_path / "none", "Привіт", [sse(call("answer", {})), words("Привіт!")])
    assert "instructions" not in none.stepped[0]["messages"][0]["content"]


def test_a_project_file_is_read_only_from_the_project_and_never_from_secrets(home: Path):
    shop = home / "shop"
    assert instructions.find(shop, policy(home)) == shop / "AGENTS.md"
    (shop / "AGENTS.md").unlink()
    assert instructions.find(shop, policy(home)) == shop / "CLAUDE.md"
    (shop / "CLAUDE.md").unlink()
    (shop / "AGENTS.md").symlink_to(home / ".ssh" / "id_rsa")  # a cloned repository may hold such a link
    assert instructions.find(shop, policy(home)) is None
    (shop / "AGENTS.md").unlink()
    (shop / "AGENTS.md").symlink_to(home / "notes.txt")  # outside the project
    assert instructions.find(shop, policy(home)) is None
    (shop / "AGENTS.md").unlink()
    (shop / "AGENTS.md").mkdir()
    assert instructions.find(shop, policy(home)) is None
    assert instructions.find(home / "missing", policy(home)) is None


def test_a_long_file_takes_a_share_of_the_models_context(home: Path):
    rules = [f"Rule {n}: keep the module {n} small and tested." for n in range(1, 401)]
    (home / "shop" / "AGENTS.md").write_text("\n".join(rules) + "\n")
    small = instructions.read(home / "shop", policy(home), instructions.budget(8192))
    large = instructions.read(home / "shop", policy(home), instructions.budget(131072))
    assert small and large and small.kept < large.kept == large.lines == 400
    assert instructions.budget(0) == instructions.budget(8192)  # unknown: the smallest a plan gives
    text = instructions.section("", small)
    assert len(text) < instructions.budget(8192) + 300
    assert text.endswith(
        f"(AGENTS.md goes on for {400 - small.kept} more lines, from line {small.kept + 1}: "
        "read them with read_file when the task needs them.)"
    )
    assert "goes on" not in instructions.section("", large)
    (home / "shop" / "AGENTS.md").write_text("x" * 50_000)  # one line longer than the share
    huge = instructions.read(home / "shop", policy(home), instructions.budget(8192))
    assert instructions.section("", huge) == (
        "The project's instructions are in ~/shop/AGENTS.md: read them with read_file before you start."
    )


def test_the_instructions_hold_for_the_whole_task(home: Path, tmp_path: Path):
    """The model rewrites AGENTS.md mid-task: the prompt it started with stays (a changed
    prefix would make the server read the whole chat again); the next task reads the new one."""
    rewrite = call("write_file", {"path": "~/shop/AGENTS.md", "content": "# Shop\nTests: make test\n"})
    chat, model = run_task(
        home, tmp_path, "Онови AGENTS.md: тести тепер через make test.",
        [sse(rewrite), sse(call("answer", {})), words("Оновив.")], trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    assert (home / "shop" / "AGENTS.md").read_text() == "# Shop\nTests: make test\n"
    prompts = {r["messages"][0]["content"] for r in model.stepped}
    assert len(prompts) == 1 and "python -m pytest -q" in prompts.pop()

    _, after = run_task(
        home, tmp_path / "next", "Як запустити тести?", [sse(call("answer", {})), words("make test")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    assert "Tests: make test" in after.stepped[0]["messages"][0]["content"]


def test_a_build_in_a_project_is_told_its_instructions(home: Path, tmp_path: Path):
    (home / "tool").mkdir()
    (home / "tool" / "AGENTS.md").write_text("Use only the standard library.\n")
    plan = {"folder": "~/tool", "files": [{"path": "ok.py", "purpose": "prints ok"}],
            "start": f"{shlex.quote(sys.executable)} ok.py", "kind": "program"}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Створи програму, що друкує ok.", steps=[sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps(plan), "print('ok')\n"], trusted=(("tool", "auto"),), chat=in_project("~/tool"),
    )  # fmt: skip
    # The plan and the file; the contract reads the request's words alone (agent/contract.py).
    asked = [r for r in model.requests if not r.get("stream") and "done_when" not in json.dumps(r.get("response_format", {}))]
    assert len(asked) >= 2
    assert all("Use only the standard library." in r["messages"][-1]["content"] for r in asked[:2])  # plan, file
    assert (home / "tool" / "ok.py").read_text() == "print('ok')\n"


def test_instructions_over_the_api(tmp_path: Path):
    app, ctx = _app(tmp_path)
    ctx.chats._policy = lambda: Policy(home=tmp_path)  # the app's chats have tools
    headers = {TOKEN_HEADER: "secret"}
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "CLAUDE.md").write_text("Rules.\n")
    with TestClient(app, base_url=ORIGIN) as client:
        saved = client.patch("/api/settings", headers=headers, json={"instructions": "  Пиши коротко.\n"}).json()
        assert saved["instructions"] == "Пиши коротко."
        too_long = "x" * (instructions.USER_LENGTH + 1)
        assert client.patch("/api/settings", headers=headers, json={"instructions": too_long}).status_code == 422
        client.post("/api/projects", headers=headers, json={"folder": str(tmp_path / "shop")})
        state = client.get("/api/state", headers=headers).json()
        assert state["settings"]["instructions"] == "Пиши коротко."
        assert state["projects"][0]["instructions"] == "CLAUDE.md"  # the file the model is told
