from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

PAIRING_TTL_SECONDS = 5 * 60
PAIRING_TOKEN_BYTES = 32


class Pairing:
    """Single-use QR pairing tokens, stored only as SHA-256 hashes."""

    def __init__(self, *, ttl: int = PAIRING_TTL_SECONDS) -> None:
        if isinstance(ttl, bool) or not isinstance(ttl, int):
            raise TypeError("ttl must be an integer")
        if ttl < 1:
            raise ValueError("ttl must be at least 1")

        self._ttl = ttl
        self._token_hash: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    @property
    def ttl(self) -> int:
        return self._ttl

    def issue(self) -> tuple[str, int]:
        """Create a new token, revoking any previous one."""
        token = secrets.token_urlsafe(PAIRING_TOKEN_BYTES)

        with self._lock:
            self._token_hash = self._hash(token)
            self._expires_at = time.monotonic() + self._ttl

        return token, self._ttl

    def redeem(self, token: str) -> bool:
        """Consume a token. A token can succeed only once."""
        if not isinstance(token, str) or not token:
            return False

        digest = self._hash(token)
        now = time.monotonic()

        with self._lock:
            if self._token_hash is None or self._expires_at <= now:
                self._token_hash = None
                self._expires_at = 0.0
                return False

            if not hmac.compare_digest(digest, self._token_hash):
                return False

            self._token_hash = None
            self._expires_at = 0.0
            return True

    def revoke_all(self) -> None:
        with self._lock:
            self._token_hash = None
            self._expires_at = 0.0

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()


def pairing_url(base_url: str, token: str) -> str:
    """Build the fragment URL that carries the pairing token."""
    return f"{base_url.rstrip('/')}/#pair={token}"