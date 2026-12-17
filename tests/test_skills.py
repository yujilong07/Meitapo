"""A project's skills (.meitapo/skills/*.md) are listed to the model when a task starts; the
model reads one with read_file when the task is that kind of work."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripted import call, run_task, sse, words
from test_memory import in_project

from meitapo.agent import skills
from meitapo.agent.workspace import Policy


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop" / ".meitapo" / "skills").mkdir(parents=True)
    (home / "shop" / "main.py").write_text("print('shop')\n")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("PRIVATE KEY\n")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def policy(home: Path) -> Policy:
    return Policy(home=home, private=(home / ".local" / "share" / "meitapo",))


def skill_folder(home: Path) -> Path:
    return home / "shop" / ".meitapo" / "skills"


def test_a_skill_is_a_markdown_file_named_by_its_file_and_described_by_its_first_line(home: Path):
    (skill_folder(home) / "review.md").write_text("# Review: check a change for bugs\n\nRead the diff first.\n")
    (skill_folder(home) / "release.md").write_text("\n\nRelease steps: tag, changelog, publish\n")
    (skill_folder(home) / "notes.txt").write_text("not a skill: not markdown\n")
    (skill_folder(home) / "secret.md").symlink_to(home / ".ssh" / "id_rsa")  # a link to secrets
    found = skills.find(home / "shop", policy(home))
    assert [(s.name, s.description) for s in found] == [
        ("release", "Release steps: tag, changelog, publish"),
        ("review", "Review: check a change for bugs"),
    ]
    assert found[0].shown == "~/shop/.meitapo/skills/release.md"


def test_the_listing_names_each_skill_and_says_to_read_it_first(home: Path):
    (skill_folder(home) / "review.md").write_text("# Review: check a change for bugs\n")
    text = skills.section(home / "shop", policy(home), limit=4000)
    assert "Skills in this project" in text and "read the skill with read_file first" in text
    assert "- review: Review: check a change for bugs (~/shop/.meitapo/skills/review.md)" in text


def test_no_skill_folder_means_no_listing(home: Path):
    assert skills.section(home / "shop", policy(home), limit=4000) == ""
    assert skills.find(home / "shop", policy(home)) == []


def test_a_long_listing_lists_what_fits_and_says_where_the_rest_is(home: Path):
    for n in range(30):
        (skill_folder(home) / f"step{n:02d}.md").write_text(f"# Step {n}: a long description of one guide {'x' * 60}\n")
    text = skills.section(home / "shop", policy(home), limit=400)
    assert "step00" in text and "step29" not in text
    assert "more skills are in ~/shop/.meitapo/skills" in text


def test_the_model_is_told_the_skills_of_the_project_when_the_task_starts(home: Path, tmp_path: Path):
    (skill_folder(home) / "review.md").write_text("# Review: check a change for bugs\n")
    _, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "- review: Review: check a change for bugs (~/shop/.meitapo/skills/review.md)" in system
    assert all(r["messages"][0] == model.stepped[0]["messages"][0] for r in model.stepped)  # one prefix: cached


def test_the_model_reads_a_skill_with_read_file(home: Path, tmp_path: Path):
    (skill_folder(home) / "review.md").write_text("# Review: check a change for bugs\nRead the diff first.\n")
    _, model = run_task(
        home, tmp_path, "Перевір зміну.",
        [sse(call("read_file", {"path": "~/shop/.meitapo/skills/review.md"})), sse(call("answer", {})), words("Прочитав.")],
        trusted=(("shop", "auto"),), chat=in_project(),
    )  # fmt: skip
    assert "Read the diff first." in model.stepped[1]["messages"][-1]["content"]
