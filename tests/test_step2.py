from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from lanshelf.auth import Auth
from lanshelf.config import Settings
from lanshelf.pairing import Pairing, pairing_url
from lanshelf.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "web"


class RunningServer:
    def __init__(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        root = Path(self._temp.name)
        (root / "hello.txt").write_text("hello", encoding="utf-8")

        self.auth = Auth("1234")
        self.settings = Settings()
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


class PairingUnitTests(unittest.TestCase):
    def test_token_is_single_use(self) -> None:
        pairing = Pairing()
        token, ttl = pairing.issue()
        self.assertEqual(ttl, 300)
        self.assertTrue(pairing.redeem(token))
        self.assertFalse(pairing.redeem(token))

    def test_new_token_revokes_previous(self) -> None:
        pairing = Pairing()
        first, _ = pairing.issue()
        second, _ = pairing.issue()
        self.assertFalse(pairing.redeem(first))
        self.assertTrue(pairing.redeem(second))

    def test_expired_token_is_rejected(self) -> None:
        pairing = Pairing(ttl=300)
        with mock.patch(
            "lanshelf.pairing.time.monotonic",
            return_value=1000.0,
        ):
            token, _ = pairing.issue()

        with mock.patch(
            "lanshelf.pairing.time.monotonic",
            return_value=1300.1,
        ):
            self.assertFalse(pairing.redeem(token))

    def test_revoke_all_clears_the_token(self) -> None:
        pairing = Pairing()
        token, _ = pairing.issue()
        pairing.revoke_all()
        self.assertFalse(pairing.redeem(token))

    def test_pairing_url_uses_a_fragment(self) -> None:
        self.assertEqual(
            pairing_url("http://192.168.1.10:8000/", "abc"),
            "http://192.168.1.10:8000/#pair=abc",
        )


class Step2HttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.running = RunningServer()

    def tearDown(self) -> None:
        self.running.close()

    def pair(self, token: str) -> tuple[int, dict[str, str], bytes]:
        return self.running.request("POST", "/api/pair", {"token": token})

    def test_pairing_token_creates_a_session(self) -> None:
        token, _ = self.running.server.pairing.issue()
        status, headers, body = self.pair(token)
        self.assertEqual(status, 200)

        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(len(payload["csrf_token"]), 32)

        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(cookie.startswith("lanshelf_session="))

        status, _, body = self.running.request(
            "GET",
            "/api/session",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        session = json.loads(body)
        self.assertTrue(session["authenticated"])
        self.assertEqual(session["csrf_token"], payload["csrf_token"])

    def test_pairing_token_cannot_be_reused(self) -> None:
        token, _ = self.running.server.pairing.issue()
        status, _, _ = self.pair(token)
        self.assertEqual(status, 200)

        status, _, _ = self.pair(token)
        self.assertEqual(status, 401)

    def test_invalid_pairing_token_is_rejected(self) -> None:
        status, _, _ = self.pair("not-a-real-token")
        self.assertEqual(status, 401)

    def test_get_pair_is_method_not_allowed(self) -> None:
        status, headers, _ = self.running.request("GET", "/api/pair")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "POST")

    def test_pin_login_still_works(self) -> None:
        status, headers, body = self.running.request(
            "POST",
            "/api/login",
            {"pin": "1234"},
        )
        self.assertEqual(status, 200)
        self.assertIn("lanshelf_session=", headers["Set-Cookie"])
        self.assertIn("csrf_token", json.loads(body))

    def test_new_pin_revokes_sessions_and_pairing_tokens(self) -> None:
        _, headers, _ = self.running.request(
            "POST",
            "/api/login",
            {"pin": "1234"},
        )
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        token, _ = self.running.server.pairing.issue()

        self.running.server.set_pin("5678")

        status, _, body = self.running.request(
            "GET",
            "/api/session",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["authenticated"])

        status, _, _ = self.pair(token)
        self.assertEqual(status, 401)

        status, _, _ = self.running.request(
            "POST",
            "/api/login",
            {"pin": "1234"},
        )
        self.assertEqual(status, 401)

        status, _, _ = self.running.request(
            "POST",
            "/api/login",
            {"pin": "5678"},
        )
        self.assertEqual(status, 200)

    def test_pairing_script_is_public(self) -> None:
        status, _, body = self.running.request(
            "GET",
            "/static/pairing.js",
            headers={"Accept": "text/javascript"},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LanShelfPairing", body)


if __name__ == "__main__":
    unittest.main()