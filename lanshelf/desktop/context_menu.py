"""Per-user Explorer context-menu entries for "Share with LanShelf"."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import winreg
from pathlib import Path

MENU_LABEL = "Share with LanShelf"
BASE_KEY = r"Software\Classes"
DIRECTORY_KEY = BASE_KEY + r"\Directory\shell\LanShelf"
BACKGROUND_KEY = BASE_KEY + r"\Directory\Background\shell\LanShelf"
DRIVE_KEY = BASE_KEY + r"\Drive\shell\LanShelf"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ICON_FILE = PROJECT_ROOT / "assets" / "lanshelf.ico"
SHCNE_ASSOCCHANGED = 0x08000000
SHCNF_IDLIST = 0x0000

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.SHChangeNotify.argtypes = (
    ctypes.c_long,
    ctypes.c_uint,
    ctypes.c_void_p,
    ctypes.c_void_p,
)
_shell32.SHChangeNotify.restype = None


def launcher() -> list[str]:
    """Return the command that starts the desktop app."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    python = Path(sys.executable)
    windowed = python.with_name("pythonw.exe")
    return [
        str(windowed if windowed.exists() else python),
        str(PROJECT_ROOT / "desktop.py"),
    ]


def command(placeholder: str) -> str:
    """Build the Explorer command line for %1 or %V.

    Explorer replaces the placeholder inside the quotes. The trailing \\. is
    deliberate: a drive root such as C:\\ would otherwise put a backslash
    directly before the closing quote and Windows would treat it as an
    escaped quote.
    """
    prefix = subprocess.list2cmdline(launcher() + ["--share"])
    return f'{prefix} "{placeholder}\\."'


def _icon() -> str:
    if getattr(sys, "frozen", False):
        return sys.executable
    if ICON_FILE.is_file():
        return str(ICON_FILE)
    return str(PROJECT_ROOT / "desktop.py")


def _write(
    key: str, placeholder: str, *, multiselect: bool = True
) -> None:
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_WRITE
    ) as handle:
        winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, MENU_LABEL)
        winreg.SetValueEx(handle, "Icon", 0, winreg.REG_SZ, _icon())
        if multiselect:
            winreg.SetValueEx(
                handle, "MultiSelectModel", 0, winreg.REG_SZ, "Single"
            )
        else:
            # Explorer silently drops a background verb that declares a
            # multi-select model, so remove any value left by older builds.
            try:
                winreg.DeleteValue(handle, "MultiSelectModel")
            except FileNotFoundError:
                pass
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        key + r"\command",
        0,
        winreg.KEY_WRITE,
    ) as handle:
        winreg.SetValueEx(
            handle, "", 0, winreg.REG_SZ, command(placeholder)
        )


def _remove(key: str) -> None:
    for target in (key + r"\command", key):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, target)
        except FileNotFoundError:
            pass


def _notify_shell() -> None:
    _shell32.SHChangeNotify(
        SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None
    )


def install(*, include_drives: bool = False) -> None:
    """Add the folder verbs; optionally add the drive-root verb."""
    _write(DIRECTORY_KEY, "%1")
    _write(BACKGROUND_KEY, "%V", multiselect=False)
    if include_drives:
        _write(DRIVE_KEY, "%1")
    _notify_shell()


def uninstall() -> None:
    _remove(DIRECTORY_KEY)
    _remove(BACKGROUND_KEY)
    _remove(DRIVE_KEY)
    _notify_shell()