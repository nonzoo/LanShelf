from __future__ import annotations

import json
import os
import stat
import sys
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from lanshelf import __version__
from lanshelf.archives import (
    ZipRequestError,
    resolve_zip_entries,
    safe_zip_name,
    write_zip,
)
from lanshelf.auth import SESSION_COOKIE
from lanshelf.files import (
    InvalidPathError,
    guess_mime,
    is_inline_type,
    list_directory,
    normalize_virtual_path,
    parent_of,
    resolve_file,
)
from lanshelf.transfers import TransferLimitExceeded
from lanshelf.uploads import UploadError


if TYPE_CHECKING:
    from .server import LanShelfServer

STATIC_ROUTES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/pairing.js": ("pairing.js", "text/javascript; charset=utf-8"),
    "/static/transfers.js": ("transfers.js", "text/javascript; charset=utf-8"),
    "/static/upload.js": ("upload.js", "text/javascript; charset=utf-8"),
    "/static/downloads.js": ("downloads.js", "text/javascript; charset=utf-8"),
    "/static/lanshelf-icon.png": ("lanshelf-icon.png", "image/png"),
    "/favicon.ico": ("lanshelf.ico", "image/x-icon"),
}

CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "form-action 'self'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)

CHUNK_SIZE = 256 * 1024
MAX_LOGIN_BODY = 4 * 1024
MAX_ZIP_BODY = 1024 * 1024


class RangeNotSatisfiable(ValueError):
    """The requested range falls outside the file."""


def parse_range_header(value: str, size: int) -> tuple[int, int] | None:
    """Return an inclusive (start, end) range, or None to send everything.

    None means "ignore this Range header" and answer with 200.
    RangeNotSatisfiable means the header was valid but impossible to serve.
    """
    unit, separator, spec = value.partition("=")
    if not separator or unit.strip().lower() != "bytes":
        return None

    spec = spec.strip()
    if not spec or "," in spec:
        return None

    first, dash, last = spec.partition("-")
    if not dash:
        return None

    first = first.strip()
    last = last.strip()

    if not first and not last:
        return None

    if not first:
        if len(last) > 20 or not last.isascii() or not last.isdigit():
            return None
        suffix = int(last)
        if suffix == 0 or size == 0:
            raise RangeNotSatisfiable
        return max(0, size - suffix), size - 1

    if len(first) > 20 or not first.isascii() or not first.isdigit():
        return None

    start = int(first)
    if start >= size:
        raise RangeNotSatisfiable

    if not last:
        return start, size - 1

    if len(last) > 20 or not last.isascii() or not last.isdigit():
        return None

    end = int(last)
    if end < start:
        raise RangeNotSatisfiable

    return start, min(end, size - 1)


def content_disposition(filename: str, *, inline: bool) -> str:
    """Build a Content-Disposition header that is safe for any filename."""
    fallback = "".join(
        char if 32 <= ord(char) < 127 and char not in '"\\' else "_"
        for char in filename
    )
    if not fallback or set(fallback) == {"_"}:
        fallback = "download"

    encoded = quote(filename, safe="")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


class LanShelfHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"LanShelf/{__version__}"
    sys_version = ""
    timeout = 120

    @property
    def app_server(self) -> "LanShelfServer":
        return cast("LanShelfServer", self.server)

    def log_message(self, format: str, *args: object) -> None:
        message = "%s - - [%s] %s" % (
            self.address_string(),
            self.log_date_time_string(),
            format % args,
        )
        log = getattr(self.server, "request_log", None)
        if log is not None:
            log.add(message)
        # pythonw has no stderr; logging must never break a request.
        if sys.stderr is not None:
            try:
                sys.stderr.write(message + "\n")
                sys.stderr.flush()
            except (OSError, ValueError):
                pass

    def handle(self) -> None:
        try:
            super().handle()
        except ConnectionError:
            # Clients abort in-flight downloads and upload chunks when a
            # transfer is paused, cancelled, or the tab closes. The socket
            # is already gone, so there is nothing left to send.
            self.close_connection = True

    def do_GET(self) -> None:
        self._handle(head_only=False)

    def do_HEAD(self) -> None:
        self._handle(head_only=True)

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)

        if parsed.path == "/api/login":
            self._handle_login()
            return

        if parsed.path == "/api/pair":
            self._handle_pair()
            return

        if parsed.path == "/api/logout":
            self._handle_logout()
            return

        if parsed.path == "/api/zip":
            self._handle_zip()
            return

        if parsed.path.startswith("/api/uploads/"):
            self._handle_upload_post(parsed)
            return

        # The request body, if any, is never read here.
        self.close_connection = True
        self._send_json(
            HTTPStatus.NOT_FOUND,
            {"error": "unknown API route"},
            False,
        )

    def _handle(self, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        # Public endpoints: the app shell, its assets, and the session probe.
        if path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "lanshelf",
                    "version": __version__,
                    "max_transfers": self.app_server.settings.max_transfers,
                    "active_transfers": self.app_server.transfers.active,
                    "uploads_enabled": (
                        self.app_server.settings.uploads_enabled
                    ),
                },
                head_only,
            )
            return

        static = STATIC_ROUTES.get(path)
        if static is not None:
            filename, content_type = static
            self._send_static(filename, content_type, head_only)
            return

        if path == "/":
            self._send_index(head_only)
            return

        if path == "/api/session":
            self._handle_session(head_only)
            return

        if path in ("/api/login", "/api/logout", "/api/pair"):
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"error": "method not allowed"},
                head_only,
                extra_headers={"Allow": "POST"},
            )
            return

        # Unknown browser pages are public 404s. Data routes keep the auth
        # gate; APIs answer with JSON instead of an HTML page.
        if not path.startswith("/api/") and not (
            path == "/files" or path.startswith("/files/")
        ):
            self._send_error_page(
                HTTPStatus.NOT_FOUND,
                "Page not found",
                "That page does not exist.",
                "/",
                head_only,
            )
            return

        if not self._request_is_allowed():
            if (
                (path == "/files" or path.startswith("/files/"))
                and "text/html" in self.headers.get("Accept", "").casefold()
            ):
                self._redirect_to_folder(path)
                return
            self._send_login_required(head_only)
            return

        if path == "/api/list":
            self._handle_list(parsed.query, head_only)
            return

        if path == "/api/zip":
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"error": "method not allowed"},
                head_only,
                extra_headers={"Allow": "POST"},
            )
            return

        if path.startswith("/api/uploads/"):
            self._handle_upload_status(path, head_only)
            return

        if path == "/files" or path.startswith("/files/"):
            self._handle_file(path, parsed.query, head_only)
            return

        if path.startswith("/api/"):
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "unknown API route"},
                head_only,
            )
            return

        self._send_error_page(
            HTTPStatus.NOT_FOUND,
            "Page not found",
            "That page does not exist.",
            "/",
            head_only,
        )

    def _request_is_allowed(self) -> bool:
        """Central authentication choke point for every data route."""
        return self.app_server.auth.is_valid(self._session_token())
    
    
    def _csrf_is_valid(self) -> bool:
        """Check the write-request token against the current session."""
        return self.app_server.auth.csrf_is_valid(
            self._session_token(),
            self.headers.get("X-CSRF-Token"),
        )

    
    def _session_token(self) -> str | None:
        header = self.headers.get("Cookie")
        if not header:
            return None

        try:
            cookies = SimpleCookie(header)
        except CookieError:
            return None

        morsel = cookies.get(SESSION_COOKIE)
        return morsel.value if morsel is not None else None

    def _session_cookie(self, token: str, ttl: int) -> str:
        return (
            f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; "
            f"SameSite=Strict; Max-Age={ttl}"
        )

    def _handle_login(self) -> None:
        address = self.client_address[0]
        retry_after = self.app_server.auth.begin_attempt(address)

        if retry_after:
            # The body is deliberately not read; close so it cannot be
            # mistaken for the next request on this connection.
            self.close_connection = True
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {
                    "error": "too many attempts",
                    "retry_after": retry_after,
                },
                False,
                extra_headers={"Retry-After": str(retry_after)},
            )
            return

        payload = self._read_json_body()
        if payload is None:
            return

        pin = payload.get("pin")
        if not isinstance(pin, str) or not self.app_server.auth.verify_pin(pin):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "incorrect PIN"},
                False,
            )
            return

        self.app_server.auth.clear_attempts(address)
        token, ttl, csrf_token = self.app_server.auth.create_session()
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "expires_in": ttl,
                "csrf_token": csrf_token,
                "max_transfers": self.app_server.settings.max_transfers,
                "uploads_enabled": self.app_server.settings.uploads_enabled,
            },
            False,
            extra_headers={
                "Set-Cookie": self._session_cookie(token, ttl),
            },
        )

    def _handle_pair(self) -> None:
        payload = self._read_json_body()
        if payload is None:
            return

        token = payload.get("token")
        if not isinstance(token, str):
            token = ""

        if not self.app_server.pairing.redeem(token):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "invalid or expired pairing link"},
                False,
            )
            return

        session_token, ttl, csrf_token = self.app_server.auth.create_session()
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "expires_in": ttl,
                "csrf_token": csrf_token,
                "max_transfers": self.app_server.settings.max_transfers,
                "uploads_enabled": self.app_server.settings.uploads_enabled,
            },
            False,
            extra_headers={
                "Set-Cookie": self._session_cookie(session_token, ttl),
            },
        )

    def _handle_logout(self) -> None:
        self.close_connection = True

        if not self._request_is_allowed():
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "authentication required"},
                False,
            )
            return

        if not self._csrf_is_valid():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "invalid CSRF token"},
                False,
            )
            return

        self.app_server.auth.revoke(self._session_token())
        self._send_json(
            HTTPStatus.OK,
            {"ok": True},
            False,
            extra_headers={
                "Set-Cookie": self._session_cookie("", 0),
            },
        )
    def _handle_session(self, head_only: bool) -> None:
        session = self._session_token()
        authenticated = self.app_server.auth.is_valid(session)
        payload = {
            "authenticated": authenticated,
            "max_transfers": self.app_server.settings.max_transfers,
            "uploads_enabled": self.app_server.settings.uploads_enabled,
        }

        if authenticated:
            csrf_token = self.app_server.auth.csrf_token(session)
            if csrf_token is not None:
                payload["csrf_token"] = csrf_token

        self._send_json(HTTPStatus.OK, payload, head_only)


    def _read_json_body(self, *, max_bytes: int = MAX_LOGIN_BODY) -> dict | None:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "unsupported transfer encoding"},
                False,
            )
            return None

        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1

        if length < 0:
            self.close_connection = True
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid request size"},
                False,
            )
            return None

        if length > max_bytes:
            self.close_connection = True
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "request body too large"},
                False,
            )
            return None

        content_type = (
            self.headers.get("Content-Type", "")
            .split(";", 1)[0]
            .strip()
            .lower()
        )
        if content_type != "application/json":
            self.close_connection = True
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "expected application/json"},
                False,
            )
            return None

        if length == 0:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "missing request body"},
                False,
            )
            return None

        body = self.rfile.read(length)
        if len(body) != length:
            self.close_connection = True
            return None

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid JSON body"},
                False,
            )
            return None

        if not isinstance(payload, dict):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "expected a JSON object"},
                False,
            )
            return None

        return payload

    def _handle_zip(self) -> None:
        if not self._request_is_allowed():
            self.close_connection = True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "authentication required"},
                False,
            )
            return

        if not self._csrf_is_valid():
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "invalid CSRF token"},
                False,
            )
            return

        payload = self._read_json_body(max_bytes=MAX_ZIP_BODY)
        if payload is None:
            return

        try:
            entries, total = resolve_zip_entries(
                self.app_server.root,
                payload.get("paths"),
            )
        except ZipRequestError as exc:
            self._send_json(exc.status, {"error": exc.message}, False)
            return

        archive_name = safe_zip_name(payload.get("folder"))

        try:
            with self.app_server.transfers.slot():
                self._send_zip(entries, total, archive_name)
        except TransferLimitExceeded:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "too many transfers"},
                False,
                extra_headers={"Retry-After": "2"},
            )

    def _send_zip(
        self,
        entries: list[tuple[Path, str]],
        total: int,
        archive_name: str,
    ) -> None:
        # The archive has no known length, so the response ends when the
        # connection closes. This also keeps the whole zip out of memory.
        self.close_connection = True

        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header(
                "Content-Disposition",
                content_disposition(archive_name, inline=False),
            )
            self.send_header("X-LanShelf-Total", str(total))
            self.send_header("X-LanShelf-Entries", str(len(entries)))
            self.send_header("Connection", "close")
            self._send_common_headers()
            self.end_headers()
            write_zip(entries, self.wfile)
        except ConnectionError:
            pass
        except OSError:
            self.log_error("zip download failed")

    def _handle_upload_post(self, parsed) -> None:
        if not self._request_is_allowed():
            self.close_connection = True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "authentication required"},
                False,
            )
            return

        if not self._csrf_is_valid():
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "invalid CSRF token"},
                False,
            )
            return

        if not self.app_server.settings.uploads_enabled:
            self.close_connection = True
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "uploads are disabled"},
                False,
            )
            return

        try:
            if parsed.path == "/api/uploads/start":
                self._handle_upload_start()
                return

            suffix = parsed.path[len("/api/uploads/"):]
            parts = suffix.split("/")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                self.close_connection = True
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "unknown upload route"},
                    False,
                )
                return

            upload_id, action = parts
            if action == "chunk":
                self._handle_upload_chunk(upload_id, parsed.query)
            elif action == "finish":
                self._handle_upload_finish(upload_id)
            elif action == "cancel":
                self._handle_upload_cancel(upload_id)
            else:
                self.close_connection = True
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": "unknown upload route"},
                    False,
                )
        except UploadError as exc:
            self._send_json(
                exc.status,
                {"error": exc.message, **exc.extra},
                False,
                extra_headers=self._upload_error_headers(exc),
            )

    def _handle_upload_start(self) -> None:
        payload = self._read_json_body()
        if payload is None:
            return

        result = self.app_server.uploads.start(
            name=payload.get("name"),
            size=payload.get("size"),
            folder=payload.get("folder", "/"),
            policy=payload.get("policy", "keep"),
        )
        self._send_json(HTTPStatus.CREATED, result, False)

    def _discard_request_body(self, length: int, consumed: int = 0) -> bool:
        """Drain an unread upload chunk so its response can be delivered.

        If the handler replies and closes while the phone is still sending
        a large chunk, the connection resets and the client never sees the
        corrected offset. Reading the remaining bytes keeps the response
        readable and the connection reusable.
        """
        remaining = length - consumed
        if remaining <= 0:
            return True

        previous_timeout = None
        try:
            if self.connection is not None:
                previous_timeout = self.connection.gettimeout()
                self.connection.settimeout(30)
            while remaining > 0:
                chunk = self.rfile.read(min(64 * 1024, remaining))
                if not chunk:
                    return False
                remaining -= len(chunk)
        except OSError:
            return False
        finally:
            if self.connection is not None and previous_timeout is not None:
                try:
                    self.connection.settimeout(previous_timeout)
                except OSError:
                    pass
        return True

    @staticmethod
    def _upload_error_headers(exc: UploadError) -> dict[str, str] | None:
        headers = dict(exc.headers or {})
        offset = exc.extra.get("offset")
        if isinstance(offset, int) and not isinstance(offset, bool):
            headers.setdefault("X-Upload-Offset", str(offset))
        return headers or None

    def _handle_upload_chunk(self, upload_id: str, query: str) -> None:
        length = -1
        try:
            params = parse_qs(query, keep_blank_values=True)
            raw_offset = params.get("offset", [""])[0]
            try:
                offset = int(raw_offset)
            except (TypeError, ValueError) as exc:
                raise UploadError(
                    HTTPStatus.BAD_REQUEST,
                    "invalid offset",
                ) from exc

            if self.headers.get("Transfer-Encoding"):
                raise UploadError(
                    HTTPStatus.BAD_REQUEST,
                    "unsupported transfer encoding",
                )

            raw_length = self.headers.get("Content-Length")
            try:
                length = int(raw_length) if raw_length is not None else -1
            except ValueError as exc:
                raise UploadError(
                    HTTPStatus.BAD_REQUEST,
                    "invalid request size",
                ) from exc

            if length < 0:
                raise UploadError(
                    HTTPStatus.BAD_REQUEST,
                    "invalid request size",
                )

            content_type = (
                self.headers.get("Content-Type", "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if content_type != "application/octet-stream":
                raise UploadError(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    "expected application/octet-stream",
                )

            try:
                with self.app_server.transfers.slot():
                    payload = self.app_server.uploads.append_chunk(
                        upload_id,
                        offset,
                        self.rfile,
                        length,
                    )
            except TransferLimitExceeded as exc:
                raise UploadError(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "too many transfers",
                    headers={"Retry-After": "1"},
                ) from exc
        except UploadError as exc:
            # Reply before draining so a slow phone learns the corrected
            # offset immediately, even while it is still sending the chunk.
            self._send_json(
                exc.status,
                {"error": exc.message, **exc.extra},
                False,
                extra_headers=self._upload_error_headers(exc),
            )
            if length < 0 or not self._discard_request_body(
                length,
                exc.body_consumed,
            ):
                self.close_connection = True
            return

        self._send_json(
            HTTPStatus.OK,
            payload,
            False,
            extra_headers={"X-Upload-Offset": str(payload["offset"])},
        )

    def _handle_upload_finish(self, upload_id: str) -> None:
        payload = self._read_json_body()
        if payload is None:
            return

        try:
            with self.app_server.transfers.slot():
                result = self.app_server.uploads.finish(upload_id)
        except TransferLimitExceeded as exc:
            raise UploadError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "too many transfers",
                headers={"Retry-After": "1"},
            ) from exc

        self._send_json(HTTPStatus.OK, result, False)

    def _handle_upload_cancel(self, upload_id: str) -> None:
        # Cancel carries no body; close so leftover bytes cannot be
        # mistaken for the next request.
        self.close_connection = True
        result = self.app_server.uploads.cancel(upload_id)
        self._send_json(HTTPStatus.OK, result, False)

    def _handle_upload_status(self, path: str, head_only: bool) -> None:
        upload_id = path[len("/api/uploads/"):]
        if not upload_id or "/" in upload_id:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "upload not found"},
                head_only,
            )
            return

        try:
            payload = self.app_server.uploads.status(upload_id)
        except UploadError as exc:
            self._send_json(
                exc.status,
                {"error": exc.message, **exc.extra},
                head_only,
                extra_headers=exc.headers,
            )
            return

        self._send_json(
            HTTPStatus.OK,
            payload,
            head_only,
            extra_headers={"X-Upload-Offset": str(payload["offset"])},
        )

    def _send_login_required(self, head_only: bool) -> None:
        self._send_json(
            HTTPStatus.UNAUTHORIZED,
            {"error": "authentication required"},
            head_only,
        )

    def _redirect_to_folder(self, path: str) -> None:
        parent = "/"
        try:
            raw_path = unquote(path[len("/files"):], errors="strict")
            parent = self._parent_path(raw_path)
        except UnicodeDecodeError:
            pass

        location = "/?" + urlencode({"path": parent, "expired": "1"})
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self._send_common_headers()
        self.end_headers()

    def _parent_path(self, raw_path: str) -> str:
        try:
            virtual_path = normalize_virtual_path(raw_path)
        except InvalidPathError:
            return "/"
        return parent_of(virtual_path) or "/"

    def _send_error_page(
        self,
        status: HTTPStatus,
        title: str,
        message: str,
        back_path: str,
        head_only: bool,
    ) -> None:
        back_url = "/" if back_path == "/" else "/?" + urlencode(
            {"path": back_path}
        )
        back_link = ""
        if back_path != "/":
            back_link = (
                '<a class="button-link" '
                f'href="{escape(back_url, quote=True)}">Back to folder</a>'
            )

        body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="color-scheme" content="light dark">
  <title>{status.value} · LanShelf</title>
  <link rel="icon" href="/favicon.ico" sizes="any">
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <main class="error-page">
    <div class="brand error-brand">
      <img class="brand-logo" src="/static/lanshelf-icon.png" alt=""
           width="28" height="28" decoding="async">
      <span>LanShelf</span>
    </div>
    <div class="error-mark" aria-hidden="true">!</div>
    <h1>{status.value} {escape(title)}</h1>
    <p>{escape(message)}</p>
    <div class="error-actions">
      {back_link}
      <a class="button-link secondary" href="/">Home</a>
    </div>
  </main>
</body>
</html>
"""
        self._send_bytes(
            status,
            body.encode("utf-8"),
            "text/html; charset=utf-8",
            head_only,
        )

    def _handle_list(self, query: str, head_only: bool) -> None:
        params = parse_qs(query, keep_blank_values=True)
        raw_path = params.get("path", ["/"])[0] or "/"

        try:
            payload = list_directory(self.app_server.root, raw_path)
        except InvalidPathError:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "invalid path"},
                head_only,
            )
        except FileNotFoundError:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "folder not found"},
                head_only,
            )
        except NotADirectoryError:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "not a folder"},
                head_only,
            )
        except PermissionError:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "permission denied"},
                head_only,
            )
        except OSError:
            self.log_error("could not list directory: %s", raw_path)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "could not read folder"},
                head_only,
            )
        else:
            self._send_json(HTTPStatus.OK, payload, head_only)

    def _handle_file(self, path: str, query: str, head_only: bool) -> None:
        encoded_path = path[len("/files"):]
        try:
            raw_path = unquote(encoded_path, errors="strict")
        except UnicodeDecodeError:
            self._send_error_page(
                HTTPStatus.BAD_REQUEST,
                "Invalid path",
                "That file address could not be understood.",
                "/",
                head_only,
            )
            return

        back_path = self._parent_path(raw_path)
        force_download = "download" in parse_qs(query, keep_blank_values=True)

        try:
            _, target = resolve_file(self.app_server.root, raw_path)
        except InvalidPathError:
            self._send_error_page(
                HTTPStatus.FORBIDDEN,
                "Invalid path",
                "That path is not allowed.",
                "/",
                head_only,
            )
            return
        except FileNotFoundError:
            self._send_error_page(
                HTTPStatus.NOT_FOUND,
                "File not found",
                "This file is no longer available.",
                back_path,
                head_only,
            )
            return
        except IsADirectoryError:
            self._send_error_page(
                HTTPStatus.BAD_REQUEST,
                "Not a file",
                "That path is a folder, not a file.",
                back_path,
                head_only,
            )
            return
        except PermissionError:
            self._send_error_page(
                HTTPStatus.FORBIDDEN,
                "Permission denied",
                "LanShelf cannot read this file.",
                back_path,
                head_only,
            )
            return
        except OSError:
            self.log_error("could not resolve file: %s", raw_path)
            self._send_error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Could not open file",
                "The server could not read this file.",
                back_path,
                head_only,
            )
            return

        self._send_file(
            target,
            force_download=force_download,
            back_path=back_path,
            head_only=head_only,
        )

    def _send_file(
        self,
        target: Path,
        *,
        force_download: bool,
        back_path: str,
        head_only: bool,
    ) -> None:
        # Inline media stays unrestricted. Explicit downloads use the
        # shared limiter that uploads and zip downloads also use.
        if head_only or not force_download:
            self._send_file_body(
                target,
                force_download=force_download,
                back_path=back_path,
                head_only=head_only,
            )
            return

        try:
            with self.app_server.transfers.slot():
                self._send_file_body(
                    target,
                    force_download=force_download,
                    back_path=back_path,
                    head_only=head_only,
                )
        except TransferLimitExceeded:
            self._send_error_page(
                HTTPStatus.TOO_MANY_REQUESTS,
                "Too many transfers",
                (
                    f"{self.app_server.settings.max_transfers} transfers "
                    "are already running. Try again in a moment."
                ),
                back_path,
                head_only,
            )

    def _send_file_body(
        self,
        target: Path,
        *,
        force_download: bool,
        back_path: str,
        head_only: bool,
    ) -> None:
        try:
            handle = target.open("rb")
        except FileNotFoundError:
            self._send_error_page(
                HTTPStatus.NOT_FOUND,
                "File not found",
                "This file is no longer available.",
                back_path,
                head_only,
            )
            return
        except PermissionError:
            self._send_error_page(
                HTTPStatus.FORBIDDEN,
                "Permission denied",
                "LanShelf cannot read this file.",
                back_path,
                head_only,
            )
            return
        except OSError:
            self.log_error("could not open file: %s", target)
            self._send_error_page(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "Could not open file",
                "The server could not read this file.",
                back_path,
                head_only,
            )
            return

        with handle:
            try:
                file_stat = os.fstat(handle.fileno())
            except OSError:
                self.log_error("could not stat file: %s", target)
                self._send_error_page(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "Could not read file",
                    "The server could not read this file.",
                    back_path,
                    head_only,
                )
                return

            if not stat.S_ISREG(file_stat.st_mode):
                self._send_error_page(
                    HTTPStatus.NOT_FOUND,
                    "File not found",
                    "This file is no longer available.",
                    back_path,
                    head_only,
                )
                return

            size = file_stat.st_size
            mime = guess_mime(target.name)
            inline = not force_download and is_inline_type(mime)

            range_header = self.headers.get("Range")
            try:
                requested = (
                    parse_range_header(range_header, size)
                    if range_header
                    else None
                )
            except RangeNotSatisfiable:
                self._send_range_not_satisfiable(size)
                return

            if requested is None:
                status = HTTPStatus.OK
                start = 0
                end = size - 1
                content_length = size
            else:
                status = HTTPStatus.PARTIAL_CONTENT
                start, end = requested
                content_length = end - start + 1

            try:
                handle.seek(start)
            except OSError:
                self.log_error("could not seek file: %s", target)
                self._send_error_page(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "Could not read file",
                    "The server could not read this file.",
                    back_path,
                    head_only,
                )
                return

            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(content_length))
            self.send_header(
                "Content-Disposition",
                content_disposition(target.name, inline=inline),
            )
            self.send_header("Accept-Ranges", "bytes")
            if requested is not None:
                self.send_header(
                    "Content-Range",
                    f"bytes {start}-{end}/{size}",
                )
            self._send_file_common_headers()
            self.end_headers()

            if head_only or content_length == 0:
                return

            remaining = content_length
            try:
                while remaining > 0:
                    chunk = handle.read(min(CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
            ):
                return
            except OSError:
                self.log_error("download failed: %s", target)
                return

            if remaining:
                # The file shrank while we were sending it. Close the
                # connection so the next response is not read as this
                # response's missing tail.
                self.log_error("file changed during download: %s", target)
                self.close_connection = True

    def _send_range_not_satisfiable(self, size: int) -> None:
        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.send_header("Accept-Ranges", "bytes")
        self._send_file_common_headers()
        self.end_headers()

    def _send_index(self, head_only: bool) -> None:
        index_path = self.app_server.web_root / "index.html"
        try:
            body = index_path.read_bytes()
        except OSError:
            self.log_error("UI file is missing: %s", index_path)
            self.send_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "UI files are missing",
            )
            return

        self._send_bytes(
            HTTPStatus.OK,
            body,
            "text/html; charset=utf-8",
            head_only,
        )

    def _send_static(
        self,
        filename: str,
        content_type: str,
        head_only: bool,
    ) -> None:
        static_path = self.app_server.web_root / filename
        try:
            body = static_path.read_bytes()
        except OSError:
            self.log_error("static file is missing: %s", static_path)
            self.send_error(HTTPStatus.NOT_FOUND, "Static file not found")
            return

        self._send_bytes(HTTPStatus.OK, body, content_type, head_only)

    def _send_json(
        self,
        status: HTTPStatus,
        payload: dict,
        head_only: bool,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            head_only,
            extra_headers=extra_headers,
        )

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        head_only: bool,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self._send_common_headers()
            self.end_headers()

            if not head_only and body:
                self.wfile.write(body)
        except ConnectionError:
            # The client disconnected while the response was being sent.
            self.close_connection = True

    def _send_common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _send_file_common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")