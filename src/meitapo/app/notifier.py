"""The system's own notifications (decision 71): a task that ended, or waits for the user,
said by the desktop while the window is not in front. The interface decides when (it
knows whether the window has focus) and what (in the user's language); this shows it.

Each system its own way, with no library of ours: Linux the freedesktop notification
service over D-Bus (through GLib, which the window's toolkit brings; else `notify-send`),
macOS `osascript`, Windows a toast through PowerShell. The text goes as data (arguments,
the environment), never inside a command. Never raises: a desktop without notifications
loses only this popup (the window's own popup and its sound remain).
"""

from __future__ import annotations

import html
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger(__name__)

TITLE_LENGTH = 120  # characters shown of the title; the rest is cut with "…"
BODY_LENGTH = 300
TIMEOUT = 5.0  # seconds a system call may take
APP_NAME = "Meitapo"
ICON = Path(__file__).parent / "icon.svg"
# A toast needs an app the system knows; PowerShell's own is there on every Windows 10+.
WINDOWS_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
WINDOWS_TOAST = (
    "$ErrorActionPreference = 'Stop'\n"
    "[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]\n"
    "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]\n"
    "$e = [Security.SecurityElement]\n"
    "$audio = if ($env:MEITAPO_SILENT -eq '1') { \"<audio silent='true'/>\" } else { '' }\n"
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
    "$xml.LoadXml(\"<toast><visual><binding template='ToastGeneric'><text>\" + $e::Escape($env:MEITAPO_TITLE)"
    " + \"</text><text>\" + $e::Escape($env:MEITAPO_BODY) + \"</text></binding></visual>\" + $audio + \"</toast>\")\n"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:MEITAPO_APP)"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($xml))\n"
)
CREATE_NO_WINDOW = 0x08000000  # Windows: no console flashes up for the PowerShell above
DEFAULT_ACTION = "default"  # the freedesktop action a click on the notification invokes
NOTIFICATIONS = "org.freedesktop.Notifications"
NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"

Kind = Literal["approval", "done", "question", "report", "error"]
# The system's own sound with a notification, by what it says (the freedesktop sound theme
# on Linux, the system's sounds on macOS); Windows plays its notification sound.
SOUNDS: dict[Kind, str] = {
    "done": "complete", "approval": "message-new-instant", "question": "message-new-instant",
    "report": "dialog-warning", "error": "dialog-warning",
}  # fmt: skip
MAC_SOUNDS: dict[Kind, str] = {"done": "Glass", "approval": "Ping", "question": "Ping", "report": "Basso", "error": "Basso"}

Command = tuple[list[str], dict[str, str]]  # what to run, and what it reads from its environment
Run = Callable[..., "subprocess.CompletedProcess[bytes]"]
Bus = Callable[[str, str, int, "str | None"], "int | None"]  # title, body, id to replace, sound -> shown id


def clip(text: str, length: int) -> str:
    """One line of plain text, at most `length` characters."""
    line = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in text)).strip()
    return line if len(line) <= length else line[: length - 1].rstrip() + "…"


def command(platform: str, title: str, body: str, notify_send: str | None, sound: Kind | None = None) -> Command | None:
    """The command that shows a notification here, with the system's sound for `sound`
    (None: silent), or None where there is none."""
    if platform == "darwin":
        chime = f' sound name "{MAC_SOUNDS[sound]}"' if sound else ""
        script = ["on run argv", f"display notification (item 2 of argv) with title (item 1 of argv){chime}", "end run"]
        return ["osascript", *(part for line in script for part in ("-e", line)), title, body], {}
    if platform == "win32":
        return (
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_TOAST],
            {
                "MEITAPO_TITLE": title, "MEITAPO_BODY": body, "MEITAPO_APP": WINDOWS_APP_ID,
                "MEITAPO_SILENT": "" if sound else "1",
            },
        )  # fmt: skip
    if notify_send:  # the body may be read as markup: it is escaped
        hint = f"--hint=string:sound-name:{SOUNDS[sound]}" if sound else "--hint=boolean:suppress-sound:true"
        return [notify_send, f"--app-name={APP_NAME}", f"--icon={ICON}", hint, "--", title, html.escape(body, quote=False)], {}
    return None


def body_text(body: str, markup: bool) -> str:
    """The body as the notification service reads it: escaped where it reads markup (a
    task named `A & <B>` stays that), as it is where it does not (it would show `&amp;`)."""
    return html.escape(body, quote=False) if markup else body


_markup: bool | None = None  # whether the D-Bus service reads markup in the body (asked once)


def _reads_markup(bus: Any, Gio: Any, GLib: Any) -> bool:  # GLib modules, from the caller
    """Asked of the service once (its capabilities); not known: escaped, the safe side."""
    global _markup
    if _markup is None:
        try:
            reply = bus.call_sync(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                "GetCapabilities", None, GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, int(TIMEOUT * 1000), None,
            )  # fmt: skip
        except Exception as exc:  # GLib.Error
            log.info("the notification service's capabilities are not known: %s", exc)
            return True
        _markup = "body-markup" in reply.unpack()[0]
    return _markup


def dbus_notify(title: str, body: str, replaces: int, sound: str | None) -> int | None:
    """The freedesktop notification service, called in process through GLib (no program
    to start), with a sound of the desktop's theme (None: silent). The shown
    notification's id, or None where it cannot be reached."""
    try:
        from gi.repository import Gio, GLib  # type: ignore[import-untyped]  # the window's toolkit brings it
    except ImportError:
        return None
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        hints = {"desktop-entry": GLib.Variant("s", "meitapo")}
        if sound:
            hints["sound-name"] = GLib.Variant("s", sound)
        else:
            hints["suppress-sound"] = GLib.Variant("b", True)
        text = body_text(body, _reads_markup(bus, Gio, GLib))
        # The default action is a click on the notification itself: no button, so no words of ours.
        args: tuple[object, ...] = (APP_NAME, replaces, str(ICON), title, text, [DEFAULT_ACTION, ""], hints, -1)
        reply = bus.call_sync(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "Notify", GLib.Variant("(susssasa{sv}i)", args), GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE,
            int(TIMEOUT * 1000), None,
        )  # fmt: skip
        return int(reply.unpack()[0])
    except Exception as exc:  # GLib.Error: no notification service on this desktop
        log.info("no D-Bus notification: %s", exc)
        return None


def dbus_listen(on_invoked: Callable[[int], None]) -> bool:
    """Calls `on_invoked` with the id of each notification the user clicks (its default
    action). Call it from the main thread before the window's loop runs: GLib delivers the
    signal in the context the subscription was made in. False where there is no service."""
    try:
        from gi.repository import Gio  # the window's toolkit brings it (typed as in dbus_notify)
    except ImportError:
        return False
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:  # GLib.Error: no session bus
        log.info("notification clicks are not heard: %s", exc)
        return False

    def invoked(_connection: Any, _sender: Any, _path: Any, _interface: Any, _signal: Any, params: Any, *_: Any) -> None:
        notification_id, action = params.unpack()
        if action == DEFAULT_ACTION:
            try:
                on_invoked(int(notification_id))
            except Exception:
                log.exception("a notification click was not handled")

    bus.signal_subscribe(
        NOTIFICATIONS, NOTIFICATIONS, "ActionInvoked", NOTIFICATIONS_PATH, None, Gio.DBusSignalFlags.NONE, invoked, None
    )
    return True


class Notifier:
    """Shows the system's notification. One per key (a task) at a time: a later one
    replaces it where the system can (an approval, then the end). Called from the API's
    worker threads."""

    def __init__(
        self,
        platform: str = sys.platform,
        run: Run = subprocess.run,
        which: Callable[[str], str | None] = shutil.which,
        bus: Bus = dbus_notify,
        on_click: Callable[[str], None] | None = None,
    ) -> None:
        self._platform, self._run, self._which, self._bus = platform, run, which, bus
        self._shown: dict[str, int] = {}  # key -> the notification shown for it (D-Bus)
        self._lock = threading.Lock()
        self._on_click = on_click  # called with the key (a task) whose notification was clicked

    def clicked(self, notification_id: int) -> None:
        """The user clicked a notification this shows: its key is passed on. A notification
        already replaced by a newer one for its task is not that task's any more."""
        with self._lock:
            key = next((k for k, shown in self._shown.items() if shown == notification_id), "")
        if key and self._on_click is not None:
            self._on_click(key)

    def __call__(self, title: str, body: str, key: str = "", kind: Kind = "done", sound: bool = False) -> bool:
        """Whether the system took it. `sound`: with the system's sound for this `kind`."""
        title, body = clip(title, TITLE_LENGTH), clip(body, BODY_LENGTH)
        chime: Kind | None = kind if sound else None
        try:
            if self._platform.startswith("linux"):
                with self._lock:  # whole: two of one task at once would both replace nothing
                    replaces = self._shown.get(key, 0) if key else 0
                    shown = self._bus(title, body, replaces, SOUNDS[chime] if chime else None)
                    if shown is not None and key:
                        self._shown[key] = shown
                if shown is not None:
                    return True
            made = command(self._platform, title, body, self._which("notify-send"), chime)
            if made is None:
                return False
            args, env = made
            done = self._run(
                args, env={**os.environ, **env} if env else None, capture_output=True, timeout=TIMEOUT, check=False,
                creationflags=CREATE_NO_WINDOW if self._platform == "win32" else 0,
            )  # fmt: skip
            if done.returncode != 0:
                log.info("the notification was not shown: %s", done.stderr[-300:])
            return done.returncode == 0
        except Exception as exc:  # OSError, a timeout: the window's own popup remains
            log.info("the notification was not shown: %s", exc)
            return False
