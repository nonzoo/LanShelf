from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from lanshelf.auth import Auth
from lanshelf.config import Settings
from lanshelf.server import create_server
from lanshelf.transfers import TransferLimiter, TransferLimitExceeded


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "web"


class RunningServer:
    def __init__(self, max_transfers: int = 5) -> None:
        self._temp = tempfile.TemporaryDirectory()
        root = Path(self._temp.name)
        (root / "hello.txt").write_text("hello", encoding="utf-8")

        self.auth = Auth("1234")
        self.settings = Settings(max_transfers=max_transfers)
        self.server = create_server(
            "127.0.0.1",
            0,
            root,
            WEB_ROOT,
            self.auth,
            settings=self.settings,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self._temp.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        payload = None
        request_headers = {"Accept": "application/json", **(headers or {})}

        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
            request_headers["Content-Length"] = str(len(payload))

        connection = http.client.HTTPConnection(
            "127.0.0.1",
            self.port,
            timeout=5,
        )
        try:
            connection.request(
                method,
                path,
                body=payload,
                headers=request_headers,
            )
            response = connection.getresponse()
            return (
                response.status,
                dict(response.getheaders()),
                response.read(),
            )
        finally:
            connection.close()


class Step1HttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.running = RunningServer()

    def tearDown(self) -> None:
        self.running.close()

    def login(self) -> tuple[str, str]:
        status, headers, body = self.running.request(
            "POST",
            "/api/login",
            {"pin": "1234"},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        return (
            headers["Set-Cookie"].split(";", 1)[0],
            payload["csrf_token"],
        )

    def test_health_reports_transfer_limit(self) -> None:
        status, _, body = self.running.request("GET", "/health")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["service"], "lanshelf")
        self.assertEqual(payload["max_transfers"], 5)
        self.assertEqual(payload["active_transfers"], 0)

    def test_session_hides_csrf_before_login(self) -> None:
        status, _, body = self.running.request("GET", "/api/session")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertFalse(payload["authenticated"])
        self.assertNotIn("csrf_token", payload)
        self.assertEqual(payload["max_transfers"], 5)

    def test_login_and_session_expose_the_same_csrf_token(self) -> None:
        cookie, csrf = self.login()
        self.assertGreaterEqual(len(csrf), 32)

        status, _, body = self.running.request(
            "GET",
            "/api/session",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(payload["authenticated"])
        self.assertEqual(payload["csrf_token"], csrf)

    def test_logout_requires_csrf(self) -> None:
        cookie, csrf = self.login()

        status, _, _ = self.running.request(
            "POST",
            "/api/logout",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 403)

        status, _, _ = self.running.request(
            "POST",
            "/api/logout",
            headers={"Cookie": cookie, "X-CSRF-Token": "wrong"},
        )
        self.assertEqual(status, 403)

        status, _, _ = self.running.request(
            "POST",
            "/api/logout",
            headers={"Cookie": cookie, "X-CSRF-Token": csrf},
        )
        self.assertEqual(status, 200)

        status, _, body = self.running.request(
            "GET",
            "/api/session",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["authenticated"])

    def test_new_login_gets_a_new_csrf_token(self) -> None:
        _, first = self.login()
        _, second = self.login()
        self.assertNotEqual(first, second)

    def test_transfers_script_is_public(self) -> None:
        status, _, body = self.running.request(
            "GET",
            "/static/transfers.js",
            headers={"Accept": "text/javascript"},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"class TransferQueue", body)


class Step1UnitTests(unittest.TestCase):
    def test_settings_rejects_out_of_range_limits(self) -> None:
        with self.assertRaises(ValueError):
            Settings(max_transfers=0)
        with self.assertRaises(ValueError):
            Settings(max_transfers=21)

    def test_limiter_allows_limit_then_rejects_next(self) -> None:
        limiter = TransferLimiter(2)

        with limiter.slot():
            with limiter.slot():
                self.assertEqual(limiter.active, 2)
                with self.assertRaises(TransferLimitExceeded):
                    with limiter.slot():
                        pass

        self.assertEqual(limiter.active, 0)


if __name__ == "__main__":
    unittest.main()