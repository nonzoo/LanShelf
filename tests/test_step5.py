from __future__ import annotations

import http.client
import io
import json
import tempfile
import threading
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path

from lanshelf.auth import Auth
from lanshelf.config import Settings
from lanshelf.server import create_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "web"


class RunningServer:
    def __init__(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        (self.root / "hello.txt").write_text("hello", encoding="utf-8")
        (self.root / "empty.txt").write_bytes(b"")
        (self.root / "a.txt").write_text("root a", encoding="utf-8")

        docs = self.root / "docs"
        docs.mkdir()
        (docs / "notes.txt").write_text("notes", encoding="utf-8")
        (docs / "a.txt").write_text("docs a", encoding="utf-8")
        (docs / "photo.bin").write_bytes(bytes(range(256)))

        hidden = self.root / ".hidden"
        hidden.mkdir()
        (hidden / "secret.txt").write_text("secret", encoding="utf-8")

        self.auth = Auth("1234")
        self.settings = Settings()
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
        body: object | None = None,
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
            timeout=15,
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


class Step5ZipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.running = RunningServer()
        self.cookie, self.csrf = self.running.login()

    def tearDown(self) -> None:
        self.running.close()

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Cookie": self.cookie, "X-CSRF-Token": self.csrf}

    def zip(
        self,
        paths: object,
        *,
        folder: object = "/",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        return self.running.request(
            "POST",
            "/api/zip",
            {"paths": paths, "folder": folder},
            headers=self.auth_headers if headers is None else headers,
        )

    def test_zip_requires_authentication(self) -> None:
        status, _, body = self.zip(["/hello.txt"], headers={})
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "authentication required")

    def test_zip_requires_csrf(self) -> None:
        status, _, body = self.zip(
            ["/hello.txt"],
            headers={"Cookie": self.cookie},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"], "invalid CSRF token")

    def test_zip_streams_the_selected_files(self) -> None:
        status, headers, body = self.zip(
            ["/hello.txt", "/docs/notes.txt"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertEqual(headers["X-LanShelf-Total"], "10")
        self.assertEqual(headers["X-LanShelf-Entries"], "2")
        self.assertIn("attachment;", headers["Content-Disposition"])
        self.assertIn('filename="lanshelf.zip"', headers["Content-Disposition"])
        self.assertEqual(headers["Connection"], "close")
        self.assertTrue(body.startswith(b"PK"))

        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(
                sorted(archive.namelist()),
                ["hello.txt", "notes.txt"],
            )
            self.assertEqual(archive.read("hello.txt"), b"hello")
            self.assertEqual(archive.read("notes.txt"), b"notes")

    def test_zip_reports_empty_files(self) -> None:
        status, headers, body = self.zip(["/empty.txt"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-LanShelf-Total"], "0")

        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(archive.namelist(), ["empty.txt"])
            self.assertEqual(archive.read("empty.txt"), b"")

    def test_zip_uses_the_folder_for_the_download_name(self) -> None:
        status, headers, _ = self.zip(["/docs/notes.txt"], folder="/docs/")
        self.assertEqual(status, 200)
        self.assertIn('filename="docs.zip"', headers["Content-Disposition"])

    def test_zip_renames_duplicate_entry_names(self) -> None:
        status, _, body = self.zip(["/a.txt", "/docs/a.txt"])
        self.assertEqual(status, 200)

        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(
                sorted(archive.namelist()),
                ["a (1).txt", "a.txt"],
            )
            contents = {
                name: archive.read(name) for name in archive.namelist()
            }

        self.assertEqual(
            sorted(contents.values()),
            [b"docs a", b"root a"],
        )

    def test_zip_rejects_folders_and_missing_files(self) -> None:
        status, _, body = self.zip(["/docs"])
        self.assertEqual(status, 400)
        self.assertIn("folder", json.loads(body)["error"])

        status, _, _ = self.zip(["/missing.txt"])
        self.assertEqual(status, 404)

        status, _, _ = self.zip(["/.hidden/secret.txt"])
        self.assertEqual(status, 404)

    def test_zip_rejects_escaping_paths(self) -> None:
        for path in ("/../secret.txt", "/docs/../../secret.txt", "C:/x"):
            status, _, body = self.zip([path])
            self.assertEqual(status, 403, path)
            self.assertEqual(json.loads(body)["error"], "invalid path")

    def test_zip_requires_a_non_empty_path_list(self) -> None:
        for paths in ([], None, "hello.txt", [42]):
            status, _, body = self.zip(paths)
            self.assertEqual(status, 400, repr(paths))
            self.assertTrue(json.loads(body)["error"])

    def test_zip_limits_the_number_of_entries(self) -> None:
        status, _, body = self.zip([f"/file-{index}.txt" for index in range(1001)])
        self.assertEqual(status, 413)
        self.assertIn("1000", json.loads(body)["error"])

    def test_zip_uses_the_shared_transfer_limit(self) -> None:
        with ExitStack() as stack:
            for _ in range(self.running.settings.max_transfers):
                stack.enter_context(self.running.server.transfers.slot())

            status, headers, body = self.zip(["/hello.txt"])

        self.assertEqual(status, 429)
        self.assertEqual(headers["Retry-After"], "2")
        self.assertEqual(json.loads(body)["error"], "too many transfers")

    def test_zip_is_post_only(self) -> None:
        status, headers, body = self.running.request(
            "GET",
            "/api/zip",
            headers={"Cookie": self.cookie},
        )
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "POST")


if __name__ == "__main__":
    unittest.main()
