from __future__ import annotations

from http.server import ThreadingHTTPServer
from pathlib import Path

from .auth import Auth
from .config import Settings
from .handler import LanShelfHandler
from .pairing import Pairing
from .transfers import TransferLimiter
from .uploads import UploadManager


class LanShelfServer(ThreadingHTTPServer):
    """HTTP server that carries configuration into every request handler."""

    daemon_threads = True
    request_queue_size = 16

    def __init__(
        self,
        address: tuple[str, int],
        root: Path,
        web_root: Path,
        auth: Auth,
        settings: Settings | None = None,
    ) -> None:
        self.root = root
        self.web_root = web_root
        self.auth = auth
        self.settings = settings or Settings()
        self.transfers = TransferLimiter(self.settings.max_transfers)
        self.pairing = Pairing()
        self.uploads = UploadManager(root)
        super().__init__(address, LanShelfHandler)

    def set_pin(self, pin: str) -> None:
        """Change the PIN and revoke sessions and outstanding QR tokens."""
        self.auth.set_pin(pin)
        self.pairing.revoke_all()


def create_server(
    host: str,
    port: int,
    root: Path,
    web_root: Path,
    auth: Auth,
    *,
    settings: Settings | None = None,
) -> LanShelfServer:
    return LanShelfServer((host, port), root, web_root, auth, settings)