"""Pass a folder path to the already-running LanShelf window."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

WINDOW_CLASS = "LanShelfShareIPC"
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_COPYDATA = 0x004A
MAX_PATH_BYTES = 32768
SMTO_ABORTIFHUNG = 0x0002
ERROR_CLASS_ALREADY_EXISTS = 1410

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class COPYDATASTRUCT(ctypes.Structure):
    _fields_ = [
        ("dwData", ctypes.c_size_t),
        ("cbData", wintypes.DWORD),
        ("lpData", ctypes.c_void_p),
    ]


_user32.RegisterClassW.argtypes = (ctypes.POINTER(WNDCLASSW),)
_user32.RegisterClassW.restype = wintypes.ATOM
_user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
_user32.UnregisterClassW.restype = wintypes.BOOL
_user32.CreateWindowExW.argtypes = (
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
)
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DefWindowProcW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.DestroyWindow.argtypes = (wintypes.HWND,)
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.PostQuitMessage.argtypes = (ctypes.c_int,)
_user32.PostMessageW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
)
_user32.PostMessageW.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = (
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
)
_user32.GetMessageW.restype = wintypes.BOOL
_user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
_user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
_user32.DispatchMessageW.restype = ctypes.c_ssize_t
_user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
_user32.FindWindowW.restype = wintypes.HWND
_user32.SendMessageTimeoutW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
)
_user32.SendMessageTimeoutW.restype = wintypes.LPARAM
_kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class ShareListener:
    """Hidden window that receives folder paths from a second instance."""

    def __init__(
        self,
        callback: Callable[[Path], None],
        *,
        window_class: str = WINDOW_CLASS,
    ) -> None:
        self._callback = callback
        self._window_class = window_class
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._hinstance = None
        self._error: BaseException | None = None
        self._proc = None
        self._class = None

    def start(self, timeout: float = 3.0) -> None:
        if self._thread is not None:
            return
        self._error = None
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, name="lanshelf-share-ipc", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            raise OSError("share listener did not start in time")
        if self._error is not None:
            raise OSError(
                f"share listener failed: {self._error}"
            ) from self._error

    def stop(self, timeout: float = 2.0) -> None:
        thread = self._thread
        hwnd = self._hwnd
        self._thread = None
        if hwnd:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if thread is not None:
            thread.join(timeout)
        if (
            thread is not None
            and not thread.is_alive()
            and self._hinstance is not None
            and _user32.UnregisterClassW(self._window_class, self._hinstance)
        ):
            self._proc = None
            self._class = None

    def _run(self) -> None:
        try:
            self._hinstance = _kernel32.GetModuleHandleW(None)
            self._proc = WNDPROC(self._handle_message)
            window_class = WNDCLASSW()
            window_class.lpfnWndProc = self._proc
            window_class.hInstance = self._hinstance
            window_class.lpszClassName = self._window_class
            self._class = window_class
            atom = _user32.RegisterClassW(ctypes.byref(window_class))
            if not atom and (
                ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            # No title: focus_existing() finds the real "LanShelf" window.
            hwnd = _user32.CreateWindowExW(
                0,
                self._window_class,
                None,
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                self._hinstance,
                None,
            )
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hwnd = hwnd
        except BaseException as exc:  # surfaced to start()
            self._error = exc
            self._ready.set()
            return

        self._ready.set()
        message = wintypes.MSG()
        while _user32.GetMessageW(
            ctypes.byref(message), None, 0, 0
        ) > 0:
            _user32.TranslateMessage(ctypes.byref(message))
            _user32.DispatchMessageW(ctypes.byref(message))
        self._hwnd = None

    def _handle_message(self, hwnd, message, wparam, lparam):
        if message == WM_COPYDATA:
            if not lparam:
                return 0
            data = ctypes.cast(
                lparam, ctypes.POINTER(COPYDATASTRUCT)
            ).contents
            if 0 < data.cbData <= MAX_PATH_BYTES and data.lpData:
                try:
                    raw = ctypes.string_at(data.lpData, data.cbData)
                    path = Path(
                        raw.decode("utf-8", "surrogatepass")
                    )
                except (OSError, UnicodeDecodeError, ValueError):
                    return 0
                if path.is_absolute():
                    try:
                        self._callback(path)
                    except Exception:
                        return 0
                    return 1
            return 0
        if message == WM_CLOSE:
            _user32.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(
            hwnd, message, wparam, lparam
        )


def send_share(
    path: Path,
    *,
    timeout: float = 3.0,
    window_class: str = WINDOW_CLASS,
) -> bool:
    """Ask the running instance to share ``path``."""
    payload = str(path).encode("utf-8", "surrogatepass")
    if not 0 < len(payload) <= MAX_PATH_BYTES:
        raise ValueError("folder path is empty or too long")

    buffer = ctypes.create_string_buffer(payload)
    data = COPYDATASTRUCT()
    data.cbData = len(payload)
    data.lpData = ctypes.cast(buffer, ctypes.c_void_p)
    pointer = ctypes.cast(ctypes.byref(data), ctypes.c_void_p).value

    deadline = time.monotonic() + timeout
    while True:
        hwnd = _user32.FindWindowW(window_class, None)
        if hwnd:
            result = ctypes.c_size_t(0)
            sent = _user32.SendMessageTimeoutW(
                hwnd,
                WM_COPYDATA,
                0,
                pointer,
                SMTO_ABORTIFHUNG,
                2000,
                ctypes.byref(result),
            )
            if sent and result.value == 1:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)