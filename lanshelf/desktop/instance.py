from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\LanShelfDesktop"
WINDOW_TITLE = "LanShelf"
SW_RESTORE = 9

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
_user32.FindWindowW.restype = wintypes.HWND
_user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.SetForegroundWindow.argtypes = (wintypes.HWND,)


def acquire() -> int | None:
    """Return a mutex handle, or None when another instance owns it."""
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return None
    return handle


def release(handle: int) -> None:
    _kernel32.CloseHandle(handle)


def focus_existing(timeout: float = 2.0) -> bool:
    """Restore and focus the running window, waiting briefly for startup."""
    deadline = time.monotonic() + timeout
    while True:
        hwnd = _user32.FindWindowW(None, WINDOW_TITLE)
        if hwnd:
            break
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)

    _user32.ShowWindow(hwnd, SW_RESTORE)
    _user32.SetForegroundWindow(hwnd)
    return True