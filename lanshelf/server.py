from __future__ import annotations

from http.server import ThreadingHTTPServer
from pathlib import Path

from .auth import Auth
from .config import Settings
from .handler import LanShelfHandler
from .mdns import MdnsPublisher, MdnsResult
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
        self.primary_url: str | None = None
        self.mdns_url: str | None = None
        self.mdns_error: str | None = None
        self._mdns: MdnsPublisher | None = None
        super().__init__(address, LanShelfHandler)

    def set_pin(self, pin: str) -> None:
        """Change the PIN and revoke sessions and outstanding QR tokens."""
        self.auth.set_pin(pin)
        self.pairing.revoke_all()

    def attach_mdns(self, result: MdnsResult) -> None:
        self._mdns = result.publisher
        self.mdns_url = result.url
        self.mdns_error = result.error

    def network_urls(self) -> dict[str, str | None]:
        return {
            "ip": self.primary_url,
            "mdns": self.mdns_url,
        }

    def server_close(self) -> None:
        mdns, self._mdns = self._mdns, None
        if mdns is not None:
            mdns.close()
        super().server_close()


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