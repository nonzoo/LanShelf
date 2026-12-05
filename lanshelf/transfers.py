from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager


class TransferLimitExceeded(RuntimeError):
    """Raised when every transfer slot is already in use."""


class TransferLimiter:
    """Non-blocking cap on simultaneous file transfers."""

    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")
        if limit < 1:
            raise ValueError("limit must be at least 1")

        self._limit = limit
        self._slots = threading.BoundedSemaphore(limit)
        self._lock = threading.Lock()
        self._active = 0

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    @contextmanager
    def slot(self) -> Iterator[None]:
        if not self._slots.acquire(blocking=False):
            raise TransferLimitExceeded("transfer limit reached")

        try:
            with self._lock:
                self._active += 1
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._slots.release()