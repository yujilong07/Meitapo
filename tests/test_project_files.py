"""A project's memory as the user edits it, its skills as listed, and its folder opened in the
file manager: only inside the project, never through a link to secrets or outside it."""

from __future__ import annotations

import shutil
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app import project_files
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.projects import ProjectError
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.errors import Refusal

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "secret"}
LIMIT = project_files.MEMORY_LIMIT


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop").mkdir(parents=True)
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("private key")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def service(tmp_path: Path, home: Path) -> ChatService:
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    return ChatService(
        EventBus(), lambda: None, root=tmp_path / "chats", policy=lambda: policy,
        changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip


def project_of(chats: ChatService, home: Path) -> str:
    return chats.new_project(str(home / "shop"), "Shop").id


def test_the_memory_is_read_and_saved_whole_inside_the_project(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    empty = chats.project_memory(pid)
    assert (empty.exists, empty.text, empty.shown) == (False, "", "~/shop/.meitapo/memory.md")
    chats.save_project_memory(pid, "Run the tests with pytest\n")
    assert (home / "shop" / ".meitapo" / "memory.md").read_text() == "Run the tests with pytest\n"
    assert chats.project_memory(pid).text == "Run the tests with pytest\n"
    assert [p.name for p in (home / "shop" / ".meitapo").iterdir()] == ["memory.md"]  # no temporary file left


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no permission bits")
def test_saving_the_memory_keeps_its_permissions_and_a_new_one_gets_the_usual_ones(tmp_path: Path, home: Path):
    """The memory is a file of the project, shared like the others: saved through a temporary file it became
    readable by its owner only."""
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    memory = home / "shop" / ".meitapo" / "memory.md"
    usual = home / "shop" / "usual.txt"
    usual.write_text("x")  # what a new file gets here (the user's umask)
    chats.save_project_memory(pid, "one\n")
    assert stat.S_IMODE(memory.stat().st_mode) == stat.S_IMODE(usual.stat().st_mode)
    memory.chmod(0o664)
    chats.save_project_memory(pid, "two\n")
    assert stat.S_IMODE(memory.stat().st_mode) == 0o664


def test_a_memory_bigger_than_the_limit_is_refused_not_cut(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    with pytest.raises(ProjectError) as refused:
        chats.save_project_memory(pid, "x" * (LIMIT + 1))
    assert refused.value.code == "project.memory_too_big"
    assert not (home / "shop" / ".meitapo" / "memory.md").exists()
    (home / "shop" / ".meitapo").mkdir()
    (home / "shop" / ".meitapo" / "memory.md").write_text("x" * (LIMIT + 1))
    with pytest.raises(ProjectError) as too_big:
        chats.project_memory(pid)  # the user never sees part of it, so nothing is saved over it either
    assert too_big.value.code == "project.memory_too_big"


def test_a_memory_that_links_to_secrets_or_outside_the_project_is_not_used(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    (home / "shop" / ".meitapo").mkdir()
    link = home / "shop" / ".meitapo" / "memory.md"
    link.symlink_to(home / ".ssh" / "id_ed25519")
    with pytest.raises(ProjectError) as secret:
        chats.project_memory(pid)
    assert secret.value.code == "project.unreachable"
    (home / "notes.txt").write_text("kept elsewhere")
    link.unlink()
    link.symlink_to(home / "notes.txt")
    with pytest.raises(ProjectError) as outside:
        chats.save_project_memory(pid, "overwritten")
    assert outside.value.code == "project.outside"
    assert (home / "notes.txt").read_text() == "kept elsewhere"


def test_a_memory_that_is_a_folder_or_a_missing_project_folder_is_refused(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    (home / "shop" / ".meitapo" / "memory.md").mkdir(parents=True)
    with pytest.raises(ProjectError) as not_file:
        chats.save_project_memory(pid, "text")
    assert not_file.value.code == "project.memory_not_file"
    shutil.rmtree(home / "shop")
    with pytest.raises(ProjectError) as missing:
        chats.project_memory(pid)
    assert missing.value.code == "project.missing_folder"
    assert not (home / "shop").exists()  # saving does not build the folder back


def test_the_skills_are_listed_by_their_first_line_and_links_to_secrets_are_left_out(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    folder = home / "shop" / ".meitapo" / "skills"
    folder.mkdir(parents=True)
    (folder / "release.md").write_text("# Release\n\nTag, build, upload.")
    (folder / "secret.md").symlink_to(home / ".ssh" / "id_ed25519")
    assert [(s.name, s.description) for s in chats.project_skills(pid)] == [("release", "Release")]


def test_the_files_and_the_folder_are_reached_through_the_api(tmp_path: Path, home: Path):
    bus = EventBus()
    chats = service(tmp_path, home)
    pid = project_of(chats, home)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    opened: list[Path] = []
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=PORT, static_dir=static,
        settings_path=tmp_path / "settings.json", open_folder=opened.append,
    )  # fmt: skip
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        saved = client.put(f"/api/projects/{pid}/memory", headers=HEADERS, json={"text": "Use uv\n"})
        assert saved.status_code == 200 and saved.json() == {"path": "~/shop/.meitapo/memory.md", "text": "Use uv\n", "exists": True}
        assert client.get(f"/api/projects/{pid}/memory", headers=HEADERS).json()["text"] == "Use uv\n"
        assert client.get(f"/api/projects/{pid}/skills", headers=HEADERS).json() == {"skills": []}
        assert client.post(f"/api/projects/{pid}/open", headers=HEADERS).json() == {"ok": True}
        assert opened == [(home / "shop").resolve()]
        missing = client.get("/api/projects/none/memory", headers=HEADERS)
        assert (missing.status_code, missing.json()["code"]) == (404, "project.missing")
        big = client.put(f"/api/projects/{pid}/memory", headers=HEADERS, json={"text": "x" * (LIMIT + 1)})
        assert (big.status_code, big.json()["code"], big.json()["params"]) == (409, "project.memory_too_big", {"limit": str(LIMIT)})

        def refuse(folder: Path) -> None:
            raise Refusal("no file manager", "folder.no_viewer", folder=folder)

        ctx.open_folder = refuse
        refused = client.post(f"/api/projects/{pid}/open", headers=HEADERS)
        assert (refused.status_code, refused.json()["code"]) == (409, "folder.no_viewer")
        ctx.open_folder = None
        assert client.post(f"/api/projects/{pid}/open", headers=HEADERS).status_code == 404
