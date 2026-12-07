from __future__ import annotations

import threading
from pathlib import Path

from app import lan_ipv4_addresses
from lanshelf.auth import Auth, generate_pin
from lanshelf.config import Settings
from lanshelf.pairing import pairing_url
from lanshelf.server import LanShelfServer, create_server

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WEB_ROOT = PROJECT_ROOT / "web"
PORT_ATTEMPTS = 10


class ServerError(RuntimeError):
    pass


class ServerController:
    """Owns one LanShelfServer and its background serve_forever thread."""

    def __init__(
        self,
        root: Path,
        *,
        port: int = 8000,
        max_transfers: int = 5,
        uploads_enabled: bool = True,
        host: str = "0.0.0.0",
    ) -> None:
        self.root = root
        self.host = host
        self.requested_port = port
        self.max_transfers = max_transfers
        self.uploads_enabled = uploads_enabled
        self.pin = generate_pin()
        self._server: LanShelfServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        if self._server is None:
            return self.requested_port
        return int(self._server.server_address[1])

    def start(self) -> str:
        if self._server is not None:
            return self.url()
        if not self.root.is_dir():
            raise ServerError(f"folder not found: {self.root}")

        settings = Settings(
            max_transfers=self.max_transfers,
            uploads_enabled=self.uploads_enabled,
        )
        auth = Auth(self.pin)
        last_error: OSError | None = None

        for port in range(self.requested_port, self.requested_port + PORT_ATTEMPTS):
            try:
                server = create_server(
                    self.host, port, self.root, WEB_ROOT, auth, settings=settings
                )
            except OSError as exc:
                last_error = exc
                continue

            self._server = server
            self._thread = threading.Thread(
                target=server.serve_forever,
                name="lanshelf-http",
                daemon=True,
            )
            self._thread.start()
            return self.url()

        raise ServerError(
            f"no free port in {self.requested_port}-"
            f"{self.requested_port + PORT_ATTEMPTS - 1}"
        ) from last_error

    def stop(self) -> None:
        server, thread = self._server, self._thread
        self._server = None
        self._thread = None
        if server is not None:
            server.stop()
        if thread is not None:
            thread.join(timeout=5)

    def set_pin(self, pin: str) -> None:
        if self._server is None:
            raise ServerError("server is not running")
        self._server.set_pin(pin)
        self.pin = pin

    def logs(self) -> list[str]:
        if self._server is None:
            return []
        return self._server.request_log.entries()

    def clear_logs(self) -> None:
        if self._server is not None:
            self._server.request_log.clear()

    def url(self) -> str:
        return f"http://{self._lan_address()}:{self.port}"

    def pair_url(self) -> str:
        if self._server is None:
            raise ServerError("server is not running")
        token, _ttl = self._server.pairing.issue()
        return pairing_url(self.url(), token)

    @staticmethod
    def _lan_address() -> str:
        try:
            addresses = lan_ipv4_addresses()
        except Exception:
            addresses = []
        return addresses[0].address if addresses else "127.0.0.1"