"""Projects group the chats of one folder; a feature is a piece of work with its own chat."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from scripted import call, run_task, sse, words
from test_app import ORIGIN, RecordingBus, _app

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.projects import ProjectError
from meitapo.app.server import TOKEN_HEADER


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop" / "app").mkdir(parents=True)
    (home / "shop" / "app" / "main.py").write_text("print('shop')\n")
    (home / "shop" / ".git").mkdir()
    (home / "notes.txt").write_text("a file\n")
    (home / ".ssh").mkdir()
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def service(home: Path, tmp_path: Path) -> tuple[ChatService, RecordingBus]:
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    bus = RecordingBus()
    chats = ChatService(
        bus, lambda: None, root=tmp_path / "data" / "chats", policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))),
    )  # fmt: skip
    return chats, bus


def test_a_project_is_a_folder_the_model_may_use(home: Path, tmp_path: Path):
    chats, bus = service(home, tmp_path)
    project = chats.new_project("~/shop")
    assert project.name == "shop" and project.path == str(home / "shop")
    view = chats.project_views()[0]
    assert view["folder"] == "~/shop" and view["git"] is True and view["exists"] is True
    assert bus.events[-1]["type"] == "projects"
    new = chats.new_project("~/games/snake", name="  Змійка  ")  # built later into a new folder
    assert new.name == "Змійка" and chats.project_views()[1]["exists"] is False
    for folder, why in [
        ("~/shop", "already"),
        ("~", "not the whole home folder"),
        ("/", "not the whole home folder"),
        ("~/notes.txt", "is a file"),
        ("~/.ssh/keys", "private credentials"),
        ("~/.local/share/meitapo/x", "belongs to Meitapo"),
        ("  ", "name the project's folder"),
    ]:
        with pytest.raises(ProjectError, match=why):
            chats.new_project(folder)
    again, _ = service(home, tmp_path)  # kept across launches
    assert [p.name for p in again.projects.projects] == ["shop", "Змійка"]


def test_a_feature_is_a_chat_of_its_own_and_goes_with_it(home: Path, tmp_path: Path):
    chats, _ = service(home, tmp_path)
    project = chats.new_project("~/shop")
    feature = chats.new_feature(project.id, " Кошик ", "Кнопка «у кошик» і сторінка кошика.")
    chat = chats.get(feature.chat_id)
    assert (chat.title, chat.project, chat.feature) == ("Кошик", project.id, feature.id)
    assert {"project": project.id, "feature": feature.id}.items() <= chats.list()[0].items()
    with pytest.raises(ProjectError, match="needs a title"):
        chats.new_feature(project.id, "   ")
    assert len(chats.list()) == 1  # no chat left behind by the refused one

    chats.update_feature(feature.id, title="Кошик покупця", done=True)
    assert chats.get(feature.chat_id).title == "Кошик покупця"
    assert chats.projects.get(project.id).features[0].done is True

    chats.delete(feature.chat_id)  # a feature without its chat is nothing
    assert chats.projects.get(project.id).features == []
    other = chats.new_feature(project.id, "Пошук")
    chats.delete_feature(other.id)
    assert chats.list() == [] and chats.projects.get(project.id).features == []


def test_removing_a_project_forgets_its_chats_never_its_folder(home: Path, tmp_path: Path):
    chats, _ = service(home, tmp_path)
    project = chats.new_project("~/shop")
    chats.new_feature(project.id, "Кошик")
    chats.create(project=project.id)
    own = chats.create()
    chats.delete_project(project.id)
    assert [c["id"] for c in chats.list()] == [own.id]
    assert chats.projects.projects == []
    assert (home / "shop" / "app" / "main.py").read_text() == "print('shop')\n"


def _feature_chat(home: Path, title: str, details: str = ""):
    def make(chats: ChatService):
        project = chats.new_project("~/shop")
        return chats.get(chats.new_feature(project.id, title, details).chat_id)

    return make


def test_the_model_is_told_the_project_and_the_feature(home: Path, tmp_path: Path):
    chat, model = run_task(
        home, tmp_path, "Що тут є?", [sse(call("answer", {})), words("Магазин.")],
        trusted=(("shop", "auto"),), chat=_feature_chat(home, "Кошик", "Сторінка кошика."),
    )  # fmt: skip
    system = model.stepped[0]["messages"][0]["content"]
    assert "This chat is about the project 'shop' in ~/shop: work in that folder " in system
    assert "The feature this chat is for: Кошик. What it should do: Сторінка кошика." in system
    assert all(r["messages"][0] == model.stepped[0]["messages"][0] for r in model.stepped)  # one prefix: cached
    _, plain = run_task(home, tmp_path / "plain", "Що тут є?", [sse(call("answer", {})), words("Не знаю.")])
    assert "This chat is about" not in plain.stepped[0]["messages"][0]["content"]


def test_a_request_in_a_project_starts_from_its_folder(home: Path, tmp_path: Path):
    """"Додай кошик" names no folder: in the project's chat it is about the project's."""
    chat, model = run_task(
        home, tmp_path, "Що робить програма?", [sse(call("answer", {})), words("Друкує shop.")],
        trusted=(("shop", "auto"),), chat=_feature_chat(home, "Огляд"),
    )  # fmt: skip
    first = [c for m in chat.messages for c in m.tool_calls][0]
    # The project's map: its code files and what each defines, not its folder's top level.
    assert first.name == "project_outline" and json.loads(first.arguments)["path"] == "~/shop"
    assert first.output.startswith("The project's code files and the names each defines")
    assert chat.messages[0].content == "Що робить програма?"  # the user's words stay as written


def test_projects_over_the_api(tmp_path: Path):
    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    (tmp_path / "shop").mkdir()
    with TestClient(app, base_url=ORIGIN) as client:
        project = client.post("/api/projects", headers=headers, json={"folder": str(tmp_path / "shop")}).json()
        assert client.post("/api/projects", headers=headers, json={"folder": str(tmp_path / "shop")}).status_code == 409
        feature = client.post(
            f"/api/projects/{project['id']}/features", headers=headers, json={"title": "Кошик", "details": "Сторінка."}
        ).json()  # fmt: skip
        assert client.post(f"/api/projects/{project['id']}/features", headers=headers, json={"title": ""}).status_code == 409
        chat = client.post(f"/api/projects/{project['id']}/chats", headers=headers).json()
        assert chat["project"] == project["id"] and chat["feature"] == ""
        assert client.post("/api/projects/nope/chats", headers=headers).status_code == 404
        assert client.post(f"/api/features/{feature['id']}/start", headers=headers, json={}).status_code == 409  # no model yet
        assert client.patch(f"/api/features/{feature['id']}", headers=headers, json={"done": True}).json() == {"ok": True}
        assert client.patch(f"/api/projects/{project['id']}", headers=headers, json={"name": "Shop"}).json() == {"ok": True}
        state = client.get("/api/state", headers=headers).json()
        assert [(p["name"], p["features"][0]["done"]) for p in state["projects"]] == [("Shop", True)]
        assert client.delete(f"/api/features/{feature['id']}", headers=headers).json() == {"ok": True}
        assert client.delete(f"/api/projects/{project['id']}", headers=headers).json() == {"ok": True}
        assert client.get("/api/state", headers=headers).json()["projects"] == []


def test_starting_a_feature_sends_its_description_as_the_first_request(home: Path, tmp_path: Path):
    def make(chats: ChatService):
        project = chats.new_project("~/shop")
        feature = chats.new_feature(project.id, "Кошик", "Сторінка кошика з підсумком.")
        chats.start_feature(feature.id)
        return chats.get(feature.chat_id)

    # run_task sends its own request after the one the feature started: both run, in order.
    chat, model = run_task(
        home, tmp_path, "Дякую.", [words("Почну з кошика."), words("Будь ласка.")], trusted=(("shop", "auto"),), chat=make
    )  # fmt: skip
    requests = [m.content for m in chat.messages if m.role == "user"]
    assert requests == ["Кошик\n\nСторінка кошика з підсумком.", "Дякую."]
    assert "The feature this chat is for: Кошик." in model.stepped[0]["messages"][0]["content"]


def test_the_folder_dialog_is_the_windows_opened_by_the_core(tmp_path: Path):
    """pywebview's JavaScript bridge needs `new Function`, which the page's content policy
    forbids: the dialog is asked of the core instead, like any other request."""
    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/state", headers=headers).json()["can_pick_folder"] is False
        assert client.post("/api/pick-folder", headers=headers, json={}).status_code == 404  # no window: typed instead
        asked: list[str] = []
        ctx.pick_folder = lambda start: asked.append(start) or "/home/me/shop"
        assert client.get("/api/state", headers=headers).json()["can_pick_folder"] is True
        assert client.post("/api/pick-folder", headers=headers, json={"start": "~/sh"}).json() == {"path": "/home/me/shop"}
        assert asked == ["~/sh"]
        assert client.post("/api/pick-folder", json={}).status_code == 403  # the token, as everywhere


def test_the_dialog_opens_in_the_nearest_folder_that_exists(tmp_path: Path):
    from meitapo.app.desktop import FolderPicker

    (tmp_path / "projects").mkdir()
    opened: list[str] = []

    class Window:
        def create_file_dialog(self, dialog, directory=""):
            opened.append(directory)
            return (str(tmp_path / "projects" / "shop"),) if len(opened) == 1 else None

    picker = FolderPicker()
    assert picker(str(tmp_path)) is None  # no window yet
    picker.window = Window()
    assert picker(str(tmp_path / "projects" / "new-game" / "src")) == str(tmp_path / "projects" / "shop")
    assert picker("") is None  # cancelled
    assert opened == [str(tmp_path / "projects"), str(Path.home())]


def test_addresses_in_a_specification_are_not_paths_the_user_named(home: Path, tmp_path: Path):
    """A spec lists `/bookings` and `/api/v1`: they look like paths, but the request still
    names no place, so in a project's chat it is about the project's folder."""
    chat, model = run_task(
        home, tmp_path, "API: POST /bookings, GET /api/v1/resources. Що вже є?",
        [sse(call("answer", {})), words("Є main.py.")], trusted=(("shop", "auto"),), chat=_feature_chat(home, "API"),
    )  # fmt: skip
    first = [c for m in chat.messages for c in m.tool_calls][0]
    assert first.name == "project_outline" and json.loads(first.arguments)["path"] == "~/shop"
