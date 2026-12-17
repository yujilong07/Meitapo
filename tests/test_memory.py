"""A project's memory (.meitapo/memory.md) reaches the model when a task starts, from the
project's own folder only, and the model is told how to start one when there is none."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripted import call, run_task, sse, words

from meitapo.agent import instructions
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService

NOTE = "Tests: python -m pytest -q\nThe API lives in shop/api.py.\n"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop").mkdir(parents=True)
    (home / "shop" / "main.py").write_text("print('shop')\n")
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


def test_the_model_is_told_the_projects_memory_when_the_task_starts(home: Path, tmp_path: Path):
    (home / "shop" / ".meitapo").mkdir()
    (home / "shop" / ".meitapo" / "memory.md").write_text(NOTE)
    _, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "The project's memory, from ~/shop/.meitapo/memory.md" in system
    assert NOTE.strip() in system
    assert "no memory yet" not in system
    assert all(r["messages"][0] == model.stepped[0]["messages"][0] for r in model.stepped)  # one prefix: cached


def test_without_a_memory_the_model_is_told_when_and_where_to_save_one(home: Path, tmp_path: Path):
    _, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "This project has no memory yet" in system
    assert ".meitapo/memory.md with write_file" in system


def test_a_memory_that_links_to_secrets_is_never_read(home: Path, tmp_path: Path):
    (home / "shop" / ".meitapo").mkdir()
    (home / "shop" / ".meitapo" / "memory.md").symlink_to(home / ".ssh" / "id_rsa")
    _, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "PRIVATE" not in system


def test_a_fact_the_model_learns_is_saved_to_the_memory_by_a_write(home: Path, tmp_path: Path):
    """The memory is an ordinary project file: the model saves a fact with write_file, and the
    write goes through the same approval as any other change."""
    fact = "Tests: python -m pytest -q\n"
    run_task(
        home, tmp_path, "Запам'ятай, як тут тестувати.",
        [sse(call("write_file", {"path": "~/shop/.meitapo/memory.md", "content": fact})), sse(call("answer", {})), words("Записав.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    assert (home / "shop" / ".meitapo" / "memory.md").read_text() == fact


def test_a_long_memory_is_cut_at_a_line_and_the_rest_is_said(home: Path):
    folder = home / "shop"
    (folder / ".meitapo").mkdir()
    (folder / ".meitapo" / "memory.md").write_text("".join(f"fact {n}\n" for n in range(200)))
    text = instructions.memory(folder, policy(home), limit=120)
    assert "fact 0" in text and "fact 199" not in text
    assert "memory.md goes on for" in text and "more lines, from line" in text
