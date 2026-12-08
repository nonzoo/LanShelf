from __future__ import annotations

import threading
from typing import Callable

from .resources import resource_root

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None
    Image = ImageDraw = None


def _icon_image():
    try:
        with Image.open(resource_root() / "assets" / "lanshelf.ico") as icon:
            return icon.convert("RGBA").resize(
                (64, 64), Image.Resampling.LANCZOS
            )
    except (OSError, ValueError):
        pass

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill="#1f6feb")
    draw.rectangle((16, 20, 48, 26), fill="white")
    draw.rectangle((16, 31, 48, 37), fill="white")
    draw.rectangle((16, 42, 48, 48), fill="white")
    return image


class Tray:
    """Tray icon; silently disabled when pystray is unavailable."""

    def __init__(self, actions: dict[str, Callable[[], None]]) -> None:
        self._actions = actions
        self._icon = None
        if pystray is None:
            return

        menu = pystray.Menu(
            pystray.MenuItem(
                "Show LanShelf",
                lambda *_: self._actions["show"](),
                default=True,
            ),
            pystray.MenuItem("Copy URL", lambda *_: self._actions["copy_url"]()),
            pystray.MenuItem("Show QR code", lambda *_: self._actions["show_qr"]()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Stop server", lambda *_: self._actions["stop"]()),
            pystray.MenuItem("Quit", lambda *_: self._actions["quit"]()),
        )
        self._icon = pystray.Icon("LanShelf", _icon_image(), "LanShelf", menu)

    def start(self) -> None:
        if self._icon is not None:
            threading.Thread(
                target=self._icon.run,
                name="lanshelf-tray",
                daemon=True,
            ).start()

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon is not None:
            icon.stop()