from __future__ import annotations

import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from .auth import Auth
from .config import Settings
from .handler import LanShelfHandler
from .pairing import Pairing
from .request_log import RequestLog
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
        self.request_log = RequestLog()
        self._connections: set[socket.socket] = set()
        self._connections_lock = threading.Lock()
        self._stopping = False
        super().__init__(address, LanShelfHandler)

    def finish_request(self, request: socket.socket, client_address: tuple) -> None:
        """Track each connection so stop() can close keep-alive sockets."""
        with self._connections_lock:
            closing = self._stopping
            if not closing:
                self._connections.add(request)
        if closing:
            self._close_connection(request)
            return
        try:
            super().finish_request(request, client_address)
        finally:
            with self._connections_lock:
                self._connections.discard(request)

    def stop(self) -> None:
        """Stop accepting requests and close active keep-alive connections."""
        with self._connections_lock:
            self._stopping = True
            connections = list(self._connections)
            self._connections.clear()

        self.shutdown()
        self.server_close()
        for connection in connections:
            self._close_connection(connection)

    @staticmethod
    def _close_connection(connection: socket.socket) -> None:
        try:
            connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            connection.close()
        except OSError:
            pass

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