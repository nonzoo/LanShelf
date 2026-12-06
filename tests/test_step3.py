from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lanshelf.auth import Auth
from lanshelf.config import Settings
from lanshelf.server import create_server
from lanshelf.uploads import CHUNK_SIZE, UploadError, UploadManager


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "web"


def read_http_response(reader) -> tuple[bytes, dict[bytes, bytes], bytes]:
    status_line = reader.readline()
    headers: dict[bytes, bytes] = {}
    while True:
        line = reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        name, value = line.split(b":", 1)
        headers[name.strip().lower()] = value.strip()

    length = int(headers.get(b"content-length", b"0"))
    return status_line, headers, reader.read(length)


class RunningServer:
    def __init__(self, *, uploads_enabled: bool = True) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        (self.root / "hello.txt").write_text("hello", encoding="utf-8")
        (self.root / ".hidden").mkdir()
        (self.root / ".hidden" / "secret.txt").write_text(
            "secret",
            encoding="utf-8",
        )

        self.auth = Auth("1234")
        self.settings = Settings(uploads_enabled=uploads_enabled)
        self.server = create_server(
            "127.0.0.1",
            0,
            self.root,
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

    def request_raw(
        self,
        method: str,
        path: str,
        payload: bytes,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        request_headers = {
            "Accept": "application/json",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(payload)),
            **(headers or {}),
        }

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

    def login(self) -> tuple[str, str]:
        status, headers, body = self.request(
            "POST",
            "/api/login",
            {"pin": "1234"},
        )
        if status != 200:
            raise AssertionError(f"login failed: {status}")
        return (
            headers["Set-Cookie"].split(";", 1)[0],
            json.loads(body)["csrf_token"],
        )


class Step3HttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.running = RunningServer()
        self.cookie, self.csrf = self.running.login()

    def tearDown(self) -> None:
        self.running.close()

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Cookie": self.cookie, "X-CSRF-Token": self.csrf}

    def start_upload(
        self,
        name: object,
        size: object,
        folder: object = "/",
        policy: object = "keep",
    ) -> tuple[int, dict]:
        status, _, body = self.running.request(
            "POST",
            "/api/uploads/start",
            {
                "name": name,
                "size": size,
                "folder": folder,
                "policy": policy,
            },
            headers=self.auth_headers,
        )
        return status, json.loads(body) if body else {}

    def chunk(
        self,
        upload_id: str,
        offset: int,
        data: bytes,
    ) -> tuple[int, dict[str, str], bytes]:
        return self.running.request_raw(
            "POST",
            f"/api/uploads/{upload_id}/chunk?offset={offset}",
            data,
            headers=self.auth_headers,
        )

    def finish(self, upload_id: str) -> tuple[int, dict[str, str], bytes]:
        return self.running.request(
            "POST",
            f"/api/uploads/{upload_id}/finish",
            {},
            headers=self.auth_headers,
        )

    def status(self, upload_id: str) -> tuple[int, dict[str, str], bytes]:
        return self.running.request(
            "GET",
            f"/api/uploads/{upload_id}",
            headers={"Cookie": self.cookie},
        )

    def test_upload_round_trip(self) -> None:
        data = b"hello resumable upload"
        status, payload = self.start_upload("note.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.assertEqual(payload["offset"], 0)
        self.assertEqual(payload["chunk_size"], CHUNK_SIZE)

        status, _, body = self.chunk(upload_id, 0, data[:5])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], 5)

        status, _, body = self.status(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], 5)

        status, _, body = self.chunk(upload_id, 5, data[5:])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], len(data))

        status, _, body = self.finish(upload_id)
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["name"], "note.txt")
        self.assertEqual(result["path"], "/note.txt")
        self.assertEqual(
            (self.running.root / "note.txt").read_bytes(),
            data,
        )

        status, _, body = self.running.request(
            "GET",
            "/api/list",
            headers={"Cookie": self.cookie},
        )
        names = [entry["name"] for entry in json.loads(body)["entries"]]
        self.assertIn("note.txt", names)

    def test_replayed_chunk_is_accepted(self) -> None:
        data = b"0123456789"
        status, payload = self.start_upload("replay.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        status, _, body = self.chunk(upload_id, 0, data[:5])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], 5)

        # A lost response makes the phone send the same bytes again.
        status, _, body = self.chunk(upload_id, 0, data[:5])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], 5)

        status, _, _ = self.chunk(upload_id, 5, data[5:])
        self.assertEqual(status, 200)
        status, _, _ = self.finish(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.running.root / "replay.txt").read_bytes(),
            data,
        )

    def test_overlapping_chunk_appends_only_new_bytes(self) -> None:
        data = b"abcdefghij"
        status, payload = self.start_upload("overlap.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        status, _, _ = self.chunk(upload_id, 0, data[:6])
        self.assertEqual(status, 200)

        # The retry starts two bytes back and carries four new bytes.
        status, _, body = self.chunk(upload_id, 4, data[4:8])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], 8)

        status, _, _ = self.chunk(upload_id, 8, data[8:])
        self.assertEqual(status, 200)
        status, _, _ = self.finish(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.running.root / "overlap.txt").read_bytes(),
            data,
        )

    def test_completed_upload_answers_retries(self) -> None:
        data = b"complete me"
        status, payload = self.start_upload("completed.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        status, _, _ = self.chunk(upload_id, 0, data)
        self.assertEqual(status, 200)
        status, _, body = self.finish(upload_id)
        self.assertEqual(status, 200)
        first = json.loads(body)

        # The phone may retry status or finish after losing the reply.
        status, _, body = self.status(upload_id)
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual(state["offset"], len(data))
        self.assertTrue(state["complete"])

        status, _, body = self.finish(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), first)

        # A replayed chunk after completion is a harmless no-op.
        status, _, body = self.chunk(upload_id, 0, data)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offset"], len(data))
        self.assertEqual(
            (self.running.root / "completed.txt").read_bytes(),
            data,
        )

    def test_wrong_offset_drains_the_chunk_before_replying(self) -> None:
        data = b"y" * (256 * 1024)
        status, payload = self.start_upload("drain.bin", len(data) + 1)
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        status, _, _ = self.chunk(upload_id, 0, b"x")
        self.assertEqual(status, 200)

        request = (
            f"POST /api/uploads/{upload_id}/chunk?offset=0 HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.running.port}\r\n"
            f"Cookie: {self.cookie}\r\n"
            f"X-CSRF-Token: {self.csrf}\r\n"
            "Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(data)}\r\n"
            "Connection: keep-alive\r\n"
            "\r\n"
        ).encode("ascii") + data

        with socket.create_connection(
            ("127.0.0.1", self.running.port),
            timeout=5,
        ) as connection:
            reader = connection.makefile("rb")
            connection.sendall(request)
            status_line, _, body = read_http_response(reader)
            self.assertIn(b"409", status_line)
            self.assertEqual(json.loads(body)["offset"], 1)

            # The rejected chunk was drained, so the same connection can
            # carry another request and the corrected offset stays readable.
            connection.sendall(
                b"GET /health HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Connection: close\r\n"
                b"\r\n"
            )
            status_line, _, body = read_http_response(reader)
            self.assertIn(b"200", status_line)
            self.assertEqual(json.loads(body)["status"], "ok")

    def test_resume_rejects_wrong_offset(self) -> None:
        data = b"0123456789"
        status, payload = self.start_upload("resume.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        status, _, _ = self.chunk(upload_id, 0, data[:4])
        self.assertEqual(status, 200)

        status, _, body = self.chunk(upload_id, 3, data[4:])
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["offset"], 4)

        status, _, _ = self.chunk(upload_id, 4, data[4:])
        self.assertEqual(status, 200)
        status, _, _ = self.finish(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.running.root / "resume.txt").read_bytes(),
            data,
        )

    def test_duplicate_names_are_kept(self) -> None:
        first = b"first contents"
        second = b"second contents"

        for data, expected_name in (
            (first, "same.txt"),
            (second, "same (1).txt"),
        ):
            status, payload = self.start_upload("same.txt", len(data))
            self.assertEqual(status, 201)
            upload_id = payload["id"]
            self.chunk(upload_id, 0, data)
            status, _, body = self.finish(upload_id)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["name"], expected_name)

        self.assertEqual(
            (self.running.root / "same.txt").read_bytes(),
            first,
        )
        self.assertEqual(
            (self.running.root / "same (1).txt").read_bytes(),
            second,
        )

    def test_replace_policy_overwrites_the_existing_file(self) -> None:
        (self.running.root / "replace.txt").write_text(
            "old contents",
            encoding="utf-8",
        )
        data = b"new contents"

        status, payload = self.start_upload(
            "replace.txt",
            len(data),
            policy="replace",
        )
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.chunk(upload_id, 0, data)
        status, _, body = self.finish(upload_id)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["name"], "replace.txt")
        self.assertEqual(
            (self.running.root / "replace.txt").read_bytes(),
            data,
        )
        self.assertFalse((self.running.root / "replace (1).txt").exists())

    def test_replace_policy_rejects_a_folder_with_the_same_name(self) -> None:
        (self.running.root / "blocked").mkdir()

        status, payload = self.start_upload(
            "blocked",
            1,
            policy="replace",
        )
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.chunk(upload_id, 0, b"x")
        status, _, _ = self.finish(upload_id)
        self.assertEqual(status, 409)
        self.assertTrue((self.running.root / "blocked").is_dir())

    def test_rejects_unknown_conflict_policy(self) -> None:
        status, payload = self.start_upload(
            "policy.txt",
            1,
            policy="overwrite",
        )
        self.assertEqual(status, 400)
        self.assertIn("policy", payload.get("error", ""))

    def test_rejects_unsafe_names_and_folders(self) -> None:
        cases = (
            ("../evil.txt", 10, "/", 400),
            ("CON.txt", 10, "/", 400),
            (".hidden", 10, "/", 400),
            ("bad:name.txt", 10, "/", 400),
            ("ok.txt", 10, "/.hidden", 404),
            ("ok.txt", 10, "/missing", 404),
            ("ok.txt", 10, "/../", 403),
        )

        for name, size, folder, expected in cases:
            status, _ = self.start_upload(name, size, folder)
            self.assertEqual(status, expected, f"{name} in {folder}")

    def test_partial_files_are_not_visible(self) -> None:
        data = b"partial"
        status, payload = self.start_upload("visible-later.txt", len(data))
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.chunk(upload_id, 0, data[:3])

        status, _, body = self.running.request(
            "GET",
            "/api/list",
            headers={"Cookie": self.cookie},
        )
        names = [entry["name"] for entry in json.loads(body)["entries"]]
        self.assertNotIn("visible-later.txt", names)
        self.assertNotIn(".lanshelf-uploads", names)

        status, _, _ = self.running.request(
            "GET",
            "/files/visible-later.txt",
            headers={"Cookie": self.cookie},
        )
        self.assertEqual(status, 404)

        status, _, _ = self.running.request(
            "GET",
            f"/files/.lanshelf-uploads/{upload_id}/data.part",
            headers={"Cookie": self.cookie},
        )
        self.assertEqual(status, 404)

    def test_cancel_removes_partial_upload(self) -> None:
        status, payload = self.start_upload("cancel-me.txt", 100)
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.chunk(upload_id, 0, b"x" * 10)

        status, _, body = self.running.request(
            "POST",
            f"/api/uploads/{upload_id}/cancel",
            {},
            headers=self.auth_headers,
        )
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

        status, _, _ = self.status(upload_id)
        self.assertEqual(status, 404)
        self.assertFalse(
            (self.running.root / ".lanshelf-uploads" / upload_id).exists()
        )

    def test_finish_requires_all_bytes(self) -> None:
        status, payload = self.start_upload("incomplete.txt", 10)
        self.assertEqual(status, 201)
        upload_id = payload["id"]
        self.chunk(upload_id, 0, b"12345")

        status, _, body = self.finish(upload_id)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["offset"], 5)

    def test_upload_script_is_public(self) -> None:
        status, _, body = self.running.request(
            "GET",
            "/static/upload.js",
            headers={"Accept": "text/javascript"},
        )
        self.assertEqual(status, 200)
        self.assertIn(b"class UploadManager", body)

    def test_upload_requires_csrf(self) -> None:
        status, _, _ = self.running.request(
            "POST",
            "/api/uploads/start",
            {"name": "x.txt", "size": 1, "folder": "/"},
            headers={"Cookie": self.cookie},
        )
        self.assertEqual(status, 403)

    def test_status_requires_authentication(self) -> None:
        status, payload = self.start_upload("auth.txt", 1)
        self.assertEqual(status, 201)
        status, _, _ = self.running.request(
            "GET",
            f"/api/uploads/{payload['id']}",
        )
        self.assertEqual(status, 401)

    def test_uploads_can_be_disabled(self) -> None:
        disabled = RunningServer(uploads_enabled=False)
        try:
            cookie, csrf = disabled.login()
            status, _, _ = disabled.request(
                "POST",
                "/api/uploads/start",
                {"name": "x.txt", "size": 1, "folder": "/"},
                headers={"Cookie": cookie, "X-CSRF-Token": csrf},
            )
            self.assertEqual(status, 403)
        finally:
            disabled.close()

    def test_chunk_reports_busy_when_all_slots_are_used(self) -> None:
        status, payload = self.start_upload("busy.txt", 10)
        self.assertEqual(status, 201)
        upload_id = payload["id"]

        with ExitStack() as stack:
            for _ in range(self.running.settings.max_transfers):
                stack.enter_context(self.running.server.transfers.slot())
            status, headers, _ = self.chunk(upload_id, 0, b"12345")
            self.assertEqual(status, 503)
            self.assertEqual(headers.get("Retry-After"), "1")

        status, _, _ = self.chunk(upload_id, 0, b"12345")
        self.assertEqual(status, 200)


class Step3UnitTests(unittest.TestCase):
    def test_rejects_file_over_max_upload(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            manager = UploadManager(Path(temp), max_upload=10)
            with self.assertRaises(UploadError) as caught:
                manager.start(name="big.bin", size=11, folder="/")
            self.assertEqual(caught.exception.status, 413)

    def test_rejects_when_disk_is_full(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            manager = UploadManager(Path(temp))
            with mock.patch("lanshelf.uploads.shutil.disk_usage") as usage:
                usage.return_value = SimpleNamespace(free=0)
                with self.assertRaises(UploadError) as caught:
                    manager.start(name="x.bin", size=1, folder="/")
            self.assertEqual(caught.exception.status, 507)

    def test_stale_sessions_are_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manager = UploadManager(root, ttl=1)
            payload = manager.start(name="stale.bin", size=4, folder="/")
            upload_id = payload["id"]

            self.assertEqual(
                manager.cleanup(now=time.time() + 10),
                1,
            )
            with self.assertRaises(UploadError) as caught:
                manager.status(upload_id)
            self.assertEqual(caught.exception.status, 404)
            self.assertFalse(
                (root / ".lanshelf-uploads" / upload_id).exists()
            )


if __name__ == "__main__":
    unittest.main()