from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

RULE_NAME = "LanShelf"
CREATE_NO_WINDOW = 0x08000000

_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.ShellExecuteW.argtypes = (
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_int,
)
_shell32.ShellExecuteW.restype = wintypes.HINSTANCE


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def rule_exists() -> bool:
    result = subprocess.run(
        ["netsh", "advfirewall", "firewall", "show", "rule", f"name={RULE_NAME}"],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    return result.returncode == 0 and RULE_NAME in result.stdout


def add_rule(program: Path | None = None) -> bool:
    """Prompt for UAC and add an inbound Private-profile rule."""
    target = str(program or sys.executable)
    arguments = (
        f'advfirewall firewall add rule name="{RULE_NAME}" '
        f"dir=in action=allow program=\"{target}\" "
        "enable=yes profile=private"
    )
    result = _shell32.ShellExecuteW(None, "runas", "netsh.exe", arguments, None, 1)
    return int(result or 0) > 32