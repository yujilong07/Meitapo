"""The system's notifications (app/notifier.py, decision 71) and their way through the API."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from test_app import ORIGIN, _app

from meitapo.app.notifier import BODY_LENGTH, Notifier, body_text, clip, command
from meitapo.app.server import TOKEN_HEADER, create_app
from meitapo.settings import load_settings

# What a task title can hold: quotes, a would-be command, markup, a line break.
TRICKY = "Fix \"it\"; $(rm -rf ~) `id` <b>&</b>\nnext line"


class Runs:
    def __init__(self, code: int = 0) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.code = code

    def __call__(self, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, self.code, b"", b"")


def test_the_text_is_passed_as_data_never_inside_a_command():
    title, body = "Meitapo", clip(TRICKY, BODY_LENGTH)
    mac, env = command("darwin", title, body, None)  # type: ignore[misc]
    assert mac[-2:] == [title, body] and env == {}  # arguments of the script, not its text
    assert not any(body in part for part in mac[:-2])
    windows, env = command("win32", title, body, None)  # type: ignore[misc]
    assert env["MEITAPO_TITLE"] == title and env["MEITAPO_BODY"] == body
    assert not any(body in part or "rm -rf" in part for part in windows)
    linux, env = command("linux", title, body, "/usr/bin/notify-send")  # type: ignore[misc]
    assert linux[-3:] == ["--", title, 'Fix "it"; $(rm -rf ~) `id` &lt;b&gt;&amp;&lt;/b&gt; next line']
    assert command("linux", title, body, None) is None  # nothing to show it with


def test_the_system_plays_its_own_sound_only_when_asked():
    """The window is not in front, so the system's notification carries the sound (a
    window behind others, or minimised, may not play its own); none when turned off."""
    mac, _ = command("darwin", "M", "b", None, "done")  # type: ignore[misc]
    assert 'sound name "Glass"' in mac[4]
    mac, _ = command("darwin", "M", "b", None)  # type: ignore[misc]
    assert "sound" not in mac[4]
    _, env = command("win32", "M", "b", None, "approval")  # type: ignore[misc]
    assert env["MEITAPO_SILENT"] == ""
    _, env = command("win32", "M", "b", None)  # type: ignore[misc]
    assert env["MEITAPO_SILENT"] == "1"
    linux, _ = command("linux", "M", "b", "notify-send", "error")  # type: ignore[misc]
    assert "--hint=string:sound-name:dialog-warning" in linux
    linux, _ = command("linux", "M", "b", "notify-send")  # type: ignore[misc]
    assert "--hint=boolean:suppress-sound:true" in linux
    sounds: list[str | None] = []
    notifier = Notifier(platform="linux", bus=lambda title, body, replaces, sound: sounds.append(sound) or 1)
    notifier("M", "b", kind="done", sound=True)
    notifier("M", "b", kind="approval", sound=True)
    notifier("M", "b", kind="done", sound=False)
    assert sounds == ["complete", "message-new-instant", None]


def test_a_notification_is_one_line_of_bounded_text():
    assert clip("a\n\tb\x07  c", 100) == "a b c"
    cut = clip("слово " * 100, 20)
    assert len(cut) == 20 and cut.endswith("…")


def test_on_linux_a_task_has_one_notification_at_a_time():
    """Its approval, then its end: the second replaces the first where the system can."""
    sent: list[tuple[str, str, int]] = []

    def bus(title: str, body: str, replaces: int, sound: str | None) -> int:
        sent.append((title, body, replaces))
        return 7 if title == "first" else 8

    notifier = Notifier(platform="linux", run=Runs(), which=lambda _: None, bus=bus)
    assert notifier("first", "Задача", key="chat1")
    assert notifier("then", "Задача", key="chat1")
    assert notifier("other", "Інша", key="chat2")
    assert [replaces for _, _, replaces in sent] == [0, 7, 0]


def test_two_notifications_of_one_task_at_once_still_replace_each_other():
    """The API runs each request in a worker thread: both read "nothing shown" before
    either was shown, and the task had two notifications side by side."""
    import threading
    import time

    sent: list[int] = []
    ids = iter([7, 8])

    def bus(title: str, body: str, replaces: int, sound: str | None) -> int:
        sent.append(replaces)
        time.sleep(0.05)  # the service answers
        return next(ids)

    notifier = Notifier(platform="linux", run=Runs(), which=lambda _: None, bus=bus)
    both = [threading.Thread(target=notifier, args=(title, "Задача"), kwargs={"key": "chat1"}) for title in "ab"]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    assert sent == [0, 7]


def test_the_body_is_escaped_only_for_a_service_that_reads_markup():
    assert body_text("A & <B>", markup=True) == "A &amp; &lt;B&gt;"
    assert body_text("A & <B>", markup=False) == "A & <B>"  # it would show "&amp;"


def test_without_a_notification_service_linux_tries_notify_send_and_never_raises():
    runs = Runs()
    notifier = Notifier(platform="linux", run=runs, which=lambda name: f"/usr/bin/{name}", bus=lambda *a: None)
    assert notifier("Meitapo", "Задачу виконано") and runs.calls[0][0][0] == "/usr/bin/notify-send"
    assert not Notifier(platform="linux", run=runs, which=lambda _: None, bus=lambda *a: None)("Meitapo", "x")

    def broken(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise OSError("no such program")

    assert not Notifier(platform="darwin", run=broken)("Meitapo", "x")
    assert not Notifier(platform="win32", run=Runs(code=1))("Meitapo", "x")


def test_windows_runs_powershell_without_a_console_window():
    runs = Runs()
    assert Notifier(platform="win32", run=runs)("Meitapo", TRICKY)
    args, kwargs = runs.calls[0]
    assert args[0] == "powershell" and kwargs["creationflags"] == 0x08000000
    assert kwargs["env"]["MEITAPO_BODY"] == clip(TRICKY, BODY_LENGTH)


def test_the_window_asks_the_core_for_a_notification(tmp_path: Path):
    app, ctx = _app(tmp_path)
    shown: list[tuple[str, str, str]] = []
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        # Without a notifier (tests): nothing to show it with.
        assert client.post("/api/notify", headers=headers, json={"title": "Meitapo"}).json() == {"shown": False}
        assert client.post("/api/notify", json={"title": "Meitapo"}).status_code == 403  # the token, as everywhere
    windowed = create_app(replace(ctx, notify=lambda *a: shown.append(a) or True))
    with TestClient(windowed, base_url=ORIGIN) as client:
        asked = {"title": "Задачу виконано", "body": "Напиши тест", "key": "abc", "kind": "done", "sound": True}
        assert client.post("/api/notify", headers=headers, json=asked).json() == {"shown": True}
        assert client.post("/api/notify", headers=headers, json={"title": ""}).status_code == 422
        assert client.post("/api/notify", headers=headers, json={"title": "x", "run": "id"}).status_code == 422
        assert client.post("/api/notify", headers=headers, json={"title": "x", "kind": "beep"}).status_code == 422
    assert shown == [("Задачу виконано", "Напиши тест", "abc", "done", True)]


def test_the_sound_is_a_setting_kept_by_the_core(tmp_path: Path):
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        start = client.get("/api/state", headers=headers).json()["settings"]["notifications"]
        assert start == {"sound": True, "tune": "chiptune"}
        quiet = {"sound": False, "tune": "music_box"}
        assert client.patch("/api/settings", headers=headers, json={"notifications": quiet}).json()["notifications"] == quiet
        bad = {"sound": True, "tune": "a famous theme"}
        assert client.patch("/api/settings", headers=headers, json={"notifications": bad}).status_code == 422
        extra = {"sound": True, "tune": "bell", "volume": 11}
        assert client.patch("/api/settings", headers=headers, json={"notifications": extra}).status_code == 422
    saved = load_settings(tmp_path / "settings.json").notifications
    assert (saved.sound, saved.tune) == (False, "music_box")


def test_a_sound_setting_that_cannot_be_read_resets_only_itself(tmp_path: Path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"thinking": True, "notifications": {"sound": "loud", "tune": "music_box"}}))
    settings = load_settings(path)
    assert settings.thinking is True and settings.notifications.sound is True
    assert settings.notifications.tune == "music_box"  # the part it can read is kept
    path.write_text(json.dumps({"notifications": {"sound": False, "volume": 11}}))  # a newer version's
    assert load_settings(path).notifications.sound is False
