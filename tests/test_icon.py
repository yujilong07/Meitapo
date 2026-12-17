"""The app's icon (decision 127): one PNG with transparent corners, used by the window, the application menu, the
notifications and the interface; the old SVG is gone from every place that used it."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import pytest

from meitapo.app import desktop, notifier

ROOT = Path(__file__).parent.parent
RGBA = 6  # a PNG's colour type with an alpha channel


def header(path: Path) -> tuple[int, int, int]:
    """Width, height and colour type of a PNG, from its first chunk."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height, data[25]


def test_the_icon_is_a_square_png_with_an_alpha_channel():
    for path in (desktop.ICON, ROOT / "frontend" / "public" / "icon.png"):
        width, height, colour = header(path)
        assert (width, height, colour) == (512, 512, RGBA), path


def test_the_window_the_menu_and_the_notifications_use_the_same_file():
    assert notifier.ICON == desktop.ICON and desktop.ICON.exists()
    assert (ROOT / "frontend" / "public" / "icon.png").read_bytes() == desktop.ICON.read_bytes()
    assert header(ROOT / "docs" / "design" / "avatar-1024.png")[:2] == (1024, 1024)  # the master it was made from


def test_the_interface_points_at_the_png():
    assert 'href="./icon.png"' in (ROOT / "frontend" / "index.html").read_text()
    assert 'src="./icon.png"' in (ROOT / "frontend" / "src" / "components" / "SetupScreen.svelte").read_text()
    assert not (ROOT / "frontend" / "public" / "icon.svg").exists() and not (desktop.ICON.parent / "icon.svg").exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the application menu entry is made on Linux")
def test_the_shortcut_installs_the_png_and_drops_the_old_svg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    old = tmp_path / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "meitapo.svg"
    old.parent.mkdir(parents=True)
    old.write_text("<svg/>")
    entry = desktop.install_shortcut()
    icon = tmp_path / ".local" / "share" / "icons" / "hicolor" / "512x512" / "apps" / "meitapo.png"
    assert icon.read_bytes() == desktop.ICON.read_bytes() and not old.exists()
    assert "Icon=meitapo\n" in entry.read_text()
