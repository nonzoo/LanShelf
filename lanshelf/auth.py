from __future__ import annotations

import hmac
import secrets
import threading
import time


SESSION_COOKIE = "lanshelf_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
MAX_ATTEMPTS = 10
ATTEMPT_WINDOW_SECONDS = 5 * 60
MAX_TRACKED_ADDRESSES = 1024


def generate_pin() -> str:
    return "".join(secrets.choice("0123456789") for _ in range(6))


class Auth:
    """PIN check, in-memory sessions, and per-address login throttling."""

    def __init__(
        self,
        pin: str,
        *,
        session_ttl: int = SESSION_TTL_SECONDS,
        max_attempts: int = MAX_ATTEMPTS,
        attempt_window: int = ATTEMPT_WINDOW_SECONDS,
    ) -> None:
        self._pin = pin.encode("utf-8")
        self._session_ttl = session_ttl
        self._max_attempts = max_attempts
        self._attempt_window = attempt_window
        self._sessions: dict[str, float] = {}
        self._csrf_tokens: dict[str, str] = {}
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def verify_pin(self, pin: str) -> bool:
        if not isinstance(pin, str):
            return False
        return hmac.compare_digest(pin.encode("utf-8"), self._pin)

    def set_pin(self, pin: str) -> None:
        """Replace the PIN and revoke every existing session."""
        if not isinstance(pin, str) or not pin:
            raise ValueError("pin must be a non-empty string")

        with self._lock:
            self._pin = pin.encode("utf-8")
            self._sessions.clear()
            self._csrf_tokens.clear()
            self._attempts.clear()

    def begin_attempt(self, address: str) -> int:
        """Reserve a login attempt; return retry-after seconds when blocked."""
        now = time.monotonic()
        cutoff = now - self._attempt_window

        with self._lock:
            self._prune_attempts(cutoff)
            recent = [
                stamp
                for stamp in self._attempts.get(address, ())
                if stamp > cutoff
            ]

            if len(recent) >= self._max_attempts:
                self._attempts[address] = recent
                return max(
                    1,
                    int(recent[0] + self._attempt_window - now) + 1,
                )

            recent.append(now)
            self._attempts[address] = recent
            self._enforce_attempt_cap()
            return 0

    def clear_attempts(self, address: str) -> None:
        with self._lock:
            self._attempts.pop(address, None)

    def create_session(self) -> tuple[str, int, str]:
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = time.monotonic()

        with self._lock:
            self._prune_sessions(now)
            self._sessions[token] = now + self._session_ttl
            self._csrf_tokens[token] = csrf_token

        return token, self._session_ttl, csrf_token

    def is_valid(self, token: str | None) -> bool:
        if not token:
            return False

        now = time.monotonic()
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None:
                return False
            if expiry <= now:
                self._sessions.pop(token, None)
                self._csrf_tokens.pop(token, None)
                return False
            return True

    def csrf_token(self, token: str | None) -> str | None:
        if not token:
            return None

        now = time.monotonic()
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None or expiry <= now:
                self._sessions.pop(token, None)
                self._csrf_tokens.pop(token, None)
                return None
            return self._csrf_tokens.get(token)

    def csrf_is_valid(
        self, session_token: str | None, csrf_token: str | None
    ) -> bool:
        expected = self.csrf_token(session_token)
        if expected is None or not csrf_token:
            return False
        return hmac.compare_digest(expected, csrf_token)



    def revoke(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(token, None)
            self._csrf_tokens.pop(token, None)

    def _prune_sessions(self, now: float) -> None:
        expired = [
            token
            for token, expiry in self._sessions.items()
            if expiry <= now
        ]
        for token in expired:
            self._sessions.pop(token, None)
            self._csrf_tokens.pop(token, None)
            

    def _prune_attempts(self, cutoff: float) -> None:
        stale = [
            address
            for address, stamps in self._attempts.items()
            if not stamps or stamps[-1] <= cutoff
        ]
        for address in stale:
            self._attempts.pop(address, None)

    def _enforce_attempt_cap(self) -> None:
        if len(self._attempts) <= MAX_TRACKED_ADDRESSES:
            return

        # Keep memory bounded if many addresses hit the login endpoint.
        ordered = sorted(
            self._attempts,
            key=lambda address: self._attempts[address][-1],
        )
        excess = len(ordered) - MAX_TRACKED_ADDRESSES
        for address in ordered[:excess]:
            self._attempts.pop(address, None)
