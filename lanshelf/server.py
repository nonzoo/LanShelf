from __future__ import annotations

from http.server import ThreadingHTTPServer
from pathlib import Path

from .auth import Auth
from .handler import LanShelfHandler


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
    ) -> None:
        self.root = root
        self.web_root = web_root
        self.auth = auth
        super().__init__(address, LanShelfHandler)


def create_server(
    host: str,
    port: int,
    root: Path,
    web_root: Path,
    auth: Auth,
) -> LanShelfServer:
    return LanShelfServer((host, port), root, web_root, auth)
