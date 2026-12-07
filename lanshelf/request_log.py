from __future__ import annotations

import threading
from collections import deque

MAX_ENTRIES = 500


class RequestLog:
    """Thread-safe, in-memory ring buffer of recent server log lines."""

    def __init__(self, limit: int = MAX_ENTRIES) -> None:
        self._entries: deque[str] = deque(maxlen=limit)
        self._lock = threading.Lock()

    def add(self, line: str) -> None:
        with self._lock:
            self._entries.append(line)

    def entries(self) -> list[str]:
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
