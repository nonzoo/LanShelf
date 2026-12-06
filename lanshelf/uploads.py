from __future__ import annotations

import errno
import json
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO

from lanshelf.files import (
    InvalidPathError,
    is_hidden_name,
    is_windows_reserved_name,
    join_virtual,
    resolve_share_path,
)

STAGING_DIR_NAME = ".lanshelf-uploads"
CHUNK_SIZE = 1024 * 1024
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_UPLOAD_BYTES = 100 * 1024 * 1024 * 1024
FREE_SPACE_RESERVE = 64 * 1024 * 1024
MAX_UPLOAD_SESSIONS = 64
UPLOAD_TTL_SECONDS = 24 * 60 * 60
COMPLETED_TTL_SECONDS = 15 * 60
MAX_COMPLETED_UPLOADS = 64
MAX_FILENAME_LENGTH = 255

FORBIDDEN_NAME_CHARS = frozenset('<>:"/\\|?*')
UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
CONFLICT_POLICIES = frozenset({"keep", "replace"})


class UploadError(Exception):
    """A failed upload operation with an HTTP status and JSON payload."""

    def __init__(
        self,
        status: HTTPStatus,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        body_consumed: int = 0,
        **extra: object,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers
        self.body_consumed = max(0, body_consumed)
        self.extra = extra


@dataclass
class UploadSession:
    id: str
    name: str
    folder: str
    size: int
    staging: Path
    data_path: Path
    manifest_path: Path
    created_at: float
    updated_at: float
    policy: str = "keep"
    done: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def received(self) -> int:
        try:
            return self.data_path.stat().st_size
        except OSError:
            return 0


def validate_upload_name(raw: object) -> str:
    if not isinstance(raw, str):
        raise UploadError(HTTPStatus.BAD_REQUEST, "file name must be text")
    if not raw:
        raise UploadError(HTTPStatus.BAD_REQUEST, "file name is required")
    if raw in (".", ".."):
        raise UploadError(HTTPStatus.BAD_REQUEST, "invalid file name")
    if len(raw) > MAX_FILENAME_LENGTH:
        raise UploadError(HTTPStatus.BAD_REQUEST, "file name is too long")
    if raw != raw.strip():
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "file name cannot start or end with spaces",
        )
    if raw.endswith("."):
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "file name cannot end with a dot",
        )
    if any(ord(char) < 32 or char in FORBIDDEN_NAME_CHARS for char in raw):
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "file name contains a forbidden character",
        )
    if is_hidden_name(raw):
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "hidden file names are not allowed",
        )
    if is_windows_reserved_name(raw):
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "reserved Windows file names are not allowed",
        )
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise UploadError(
            HTTPStatus.BAD_REQUEST,
            "file name is not valid Unicode",
        ) from exc
    return raw


class UploadManager:
    """Resumable uploads stored under a hidden staging directory."""

    def __init__(
        self,
        root: Path,
        *,
        max_sessions: int = MAX_UPLOAD_SESSIONS,
        ttl: int = UPLOAD_TTL_SECONDS,
        chunk_size: int = CHUNK_SIZE,
        max_chunk: int = MAX_CHUNK_BYTES,
        max_upload: int = MAX_UPLOAD_BYTES,
        reserve: int = FREE_SPACE_RESERVE,
    ) -> None:
        for label, value in (
            ("max_sessions", max_sessions),
            ("ttl", ttl),
            ("chunk_size", chunk_size),
            ("max_chunk", max_chunk),
            ("max_upload", max_upload),
            ("reserve", reserve),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{label} must be an integer")
            if value < 0:
                raise ValueError(f"{label} must not be negative")
        if max_sessions < 1 or ttl < 1 or chunk_size < 1 or max_chunk < 1:
            raise ValueError("limits must be positive")
        if max_chunk < chunk_size:
            raise ValueError("max_chunk must be at least chunk_size")
        if max_upload < 1:
            raise ValueError("max_upload must be positive")

        self.root = root.resolve()
        self.staging_root = self.root / STAGING_DIR_NAME
        self.max_sessions = max_sessions
        self.ttl = ttl
        self.chunk_size = chunk_size
        self.max_chunk = max_chunk
        self.max_upload = max_upload
        self.reserve = reserve
        self._sessions: dict[str, UploadSession] = {}
        self._completed: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

        self.cleanup()

    def start(
        self,
        *,
        name: object,
        size: object,
        folder: object = "/",
        policy: object = "keep",
    ) -> dict:
        clean_name = validate_upload_name(name)

        if not isinstance(policy, str) or policy not in CONFLICT_POLICIES:
            raise UploadError(
                HTTPStatus.BAD_REQUEST,
                "invalid conflict policy",
            )

        if isinstance(size, bool) or not isinstance(size, int):
            raise UploadError(
                HTTPStatus.BAD_REQUEST,
                "file size must be an integer",
            )
        if size < 0:
            raise UploadError(
                HTTPStatus.BAD_REQUEST,
                "file size cannot be negative",
            )
        if size > self.max_upload:
            raise UploadError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "file is too large",
                max_size=self.max_upload,
            )

        try:
            virtual_folder, folder_path = resolve_share_path(self.root, folder)
        except InvalidPathError as exc:
            raise UploadError(HTTPStatus.FORBIDDEN, "invalid folder") from exc
        except FileNotFoundError as exc:
            raise UploadError(HTTPStatus.NOT_FOUND, "folder not found") from exc

        if not folder_path.exists():
            raise UploadError(HTTPStatus.NOT_FOUND, "folder not found")
        if not folder_path.is_dir():
            raise UploadError(HTTPStatus.BAD_REQUEST, "not a folder")

        self.cleanup()

        try:
            usage = shutil.disk_usage(self.root)
        except OSError as exc:
            raise UploadError(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not check free space",
            ) from exc

        if usage.free < size + self.reserve:
            raise UploadError(
                HTTPStatus.INSUFFICIENT_STORAGE,
                "not enough free space",
            )

        upload_id = secrets.token_urlsafe(24)
        staging = self.staging_root / upload_id
        data_path = staging / "data.part"
        manifest_path = staging / "manifest.json"
        now = time.time()

        try:
            staging.mkdir(parents=True, exist_ok=False)
            data_path.touch(exist_ok=False)
            self._write_manifest(
                manifest_path,
                {
                    "version": 1,
                    "id": upload_id,
                    "name": clean_name,
                    "folder": virtual_folder,
                    "size": size,
                    "policy": policy,
                    "created_at": now,
                },
            )
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise UploadError(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not create upload storage",
            ) from exc

        session = UploadSession(
            id=upload_id,
            name=clean_name,
            folder=virtual_folder,
            size=size,
            staging=staging,
            data_path=data_path,
            manifest_path=manifest_path,
            created_at=now,
            updated_at=now,
            policy=policy,
        )

        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                shutil.rmtree(staging, ignore_errors=True)
                raise UploadError(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    "too many uploads in progress",
                    headers={"Retry-After": "5"},
                )
            self._sessions[upload_id] = session

        return self._status_payload(session)

    def status(self, upload_id: str) -> dict:
        completed = self._completed_entry(upload_id)
        if completed is not None:
            return self._completed_payload(completed)

        session = self._get(upload_id)
        with session.lock:
            if session.done:
                raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")
            return self._status_payload(session)

    def append_chunk(
        self,
        upload_id: str,
        offset: int,
        reader: BinaryIO,
        length: int,
    ) -> dict:
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise UploadError(HTTPStatus.BAD_REQUEST, "invalid offset")
        if isinstance(length, bool) or not isinstance(length, int) or length < 0:
            raise UploadError(HTTPStatus.BAD_REQUEST, "invalid request size")
        if length > self.max_chunk:
            raise UploadError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                "chunk is too large",
                max_chunk=self.max_chunk,
            )

        completed = self._completed_entry(upload_id)
        if completed is not None:
            # A retry can arrive after the file was published. Consume the
            # body so the connection stays usable, then report completion.
            consumed, drained = self._consume_body(reader, length)
            if not drained:
                raise UploadError(
                    HTTPStatus.CONFLICT,
                    "upload is already complete",
                    offset=completed["size"],
                    body_consumed=consumed,
                )
            return self._completed_payload(completed)

        session = self._get(upload_id)

        with session.lock:
            if session.done:
                raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")

            received = session.received()
            if offset > received:
                raise UploadError(
                    HTTPStatus.CONFLICT,
                    "offset does not match the uploaded bytes",
                    offset=received,
                )
            if offset + length > session.size:
                raise UploadError(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    "chunk exceeds the declared file size",
                    offset=received,
                )
            if length == 0:
                return self._status_payload(session)

            # A lost response makes the phone replay a chunk the server
            # already stored. Verify the overlapping bytes and append only
            # the tail, so a retry succeeds instead of returning 409.
            overlap = min(max(0, received - offset), length)
            tail = length - overlap
            consumed = 0
            appended = 0

            if tail > 0:
                try:
                    usage = shutil.disk_usage(self.root)
                except OSError:
                    usage = None
                if usage is not None and usage.free < tail + self.reserve:
                    raise UploadError(
                        HTTPStatus.INSUFFICIENT_STORAGE,
                        "not enough free space",
                    )

            if overlap > 0:
                try:
                    with session.data_path.open("rb") as existing:
                        existing.seek(offset)
                        remaining = overlap
                        while remaining > 0:
                            try:
                                chunk = reader.read(
                                    min(self.chunk_size, remaining)
                                )
                            except (TimeoutError, OSError) as exc:
                                raise UploadError(
                                    HTTPStatus.REQUEST_TIMEOUT,
                                    "upload was interrupted",
                                    offset=received,
                                    body_consumed=consumed,
                                ) from exc
                            if not chunk:
                                break
                            consumed += len(chunk)
                            remaining -= len(chunk)
                            if existing.read(len(chunk)) != chunk:
                                raise UploadError(
                                    HTTPStatus.CONFLICT,
                                    "offset does not match the uploaded bytes",
                                    offset=received,
                                    body_consumed=consumed,
                                )
                except UploadError:
                    raise
                except OSError as exc:
                    raise UploadError(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        "could not verify the upload",
                        offset=received,
                        body_consumed=consumed,
                    ) from exc

                if remaining > 0:
                    session.updated_at = time.time()
                    payload = self._status_payload(session)
                    payload["complete"] = consumed == length
                    return payload

            if tail > 0:
                try:
                    with session.data_path.open("ab") as handle:
                        remaining = tail
                        while remaining > 0:
                            try:
                                chunk = reader.read(
                                    min(self.chunk_size, remaining)
                                )
                            except (TimeoutError, OSError) as exc:
                                raise UploadError(
                                    HTTPStatus.REQUEST_TIMEOUT,
                                    "upload was interrupted",
                                    offset=received + appended,
                                    body_consumed=consumed,
                                ) from exc
                            if not chunk:
                                break
                            handle.write(chunk)
                            appended += len(chunk)
                            consumed += len(chunk)
                            remaining -= len(chunk)
                        handle.flush()
                except UploadError:
                    raise
                except OSError as exc:
                    status = (
                        HTTPStatus.INSUFFICIENT_STORAGE
                        if exc.errno == errno.ENOSPC
                        else HTTPStatus.INTERNAL_SERVER_ERROR
                    )
                    raise UploadError(
                        status,
                        "could not write the upload",
                        offset=received + appended,
                        body_consumed=consumed,
                    ) from exc

            session.updated_at = time.time()
            payload = self._status_payload(session)
            payload["complete"] = consumed == length
            return payload

    def finish(self, upload_id: str) -> dict:
        completed = self._completed_entry(upload_id)
        if completed is not None:
            return dict(completed["result"])

        session = self._get(upload_id)

        with session.lock:
            if session.done:
                raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")

            received = session.received()
            if received != session.size:
                raise UploadError(
                    HTTPStatus.CONFLICT,
                    "upload is incomplete",
                    offset=received,
                )

            try:
                virtual_folder, folder_path = resolve_share_path(
                    self.root,
                    session.folder,
                )
            except InvalidPathError as exc:
                raise UploadError(
                    HTTPStatus.FORBIDDEN,
                    "invalid folder",
                ) from exc
            except FileNotFoundError as exc:
                raise UploadError(
                    HTTPStatus.NOT_FOUND,
                    "folder not found",
                ) from exc

            if not folder_path.exists():
                raise UploadError(HTTPStatus.NOT_FOUND, "folder not found")
            if not folder_path.is_dir():
                raise UploadError(HTTPStatus.BAD_REQUEST, "not a folder")

            try:
                descriptor = os.open(session.data_path, os.O_RDWR)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            except OSError as exc:
                raise UploadError(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    "could not finalize the upload",
                ) from exc

            target = self._publish(session, folder_path)
            session.done = True

        result = {
            "ok": True,
            "name": target.name,
            "folder": virtual_folder,
            "path": join_virtual(virtual_folder, target.name),
            "size": session.size,
        }
        self._remember_completed(session, result)
        self._forget(session)
        return result

    def cancel(self, upload_id: str) -> dict:
        session = self._get(upload_id)

        with session.lock:
            if session.done:
                raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")
            session.done = True

        self._forget(session)
        return {"ok": True}

    def cleanup(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        stale: list[UploadSession] = []

        with self._lock:
            for upload_id, session in list(self._sessions.items()):
                if now - session.updated_at > self.ttl:
                    self._sessions.pop(upload_id, None)
                    stale.append(session)
            for upload_id, (stamp, _) in list(self._completed.items()):
                if now - stamp > COMPLETED_TTL_SECONDS:
                    self._completed.pop(upload_id, None)
            active_ids = set(self._sessions)

        for session in stale:
            with session.lock:
                session.done = True
                shutil.rmtree(session.staging, ignore_errors=True)

        if not self.staging_root.is_dir():
            return len(stale)

        try:
            children = list(self.staging_root.iterdir())
        except OSError:
            return len(stale)

        for child in children:
            if child.name in active_ids or not child.is_dir():
                continue
            try:
                if now - child.stat().st_mtime <= self.ttl:
                    continue
            except OSError:
                continue
            shutil.rmtree(child, ignore_errors=True)

        return len(stale)

    def _get(self, upload_id: str) -> UploadSession:
        if not isinstance(upload_id, str) or not UPLOAD_ID_RE.fullmatch(
            upload_id
        ):
            raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")

        with self._lock:
            session = self._sessions.get(upload_id)

        if session is None:
            raise UploadError(HTTPStatus.NOT_FOUND, "upload not found")
        return session

    def _forget(self, session: UploadSession) -> None:
        with self._lock:
            self._sessions.pop(session.id, None)
        shutil.rmtree(session.staging, ignore_errors=True)

    def _consume_body(
        self,
        reader: BinaryIO,
        length: int,
    ) -> tuple[int, bool]:
        """Read and discard a chunk body that is no longer needed."""
        remaining = length
        while remaining > 0:
            try:
                chunk = reader.read(min(self.chunk_size, remaining))
            except (TimeoutError, OSError):
                break
            if not chunk:
                break
            remaining -= len(chunk)
        return length - remaining, remaining == 0

    def _remember_completed(
        self,
        session: UploadSession,
        result: dict,
    ) -> None:
        entry = {
            "id": session.id,
            "name": result.get("name", session.name),
            "folder": result.get("folder", session.folder),
            "size": session.size,
            "chunk_size": self.chunk_size,
            "max_chunk": self.max_chunk,
            "result": dict(result),
        }
        now = time.time()

        with self._lock:
            self._completed[session.id] = (now, entry)
            overflow = len(self._completed) - MAX_COMPLETED_UPLOADS
            if overflow > 0:
                oldest = sorted(
                    self._completed.items(),
                    key=lambda item: item[1][0],
                )
                for upload_id, _ in oldest[:overflow]:
                    self._completed.pop(upload_id, None)

    def _completed_entry(self, upload_id: str) -> dict | None:
        if not isinstance(upload_id, str) or not UPLOAD_ID_RE.fullmatch(
            upload_id
        ):
            return None

        now = time.time()
        with self._lock:
            item = self._completed.get(upload_id)
            if item is None:
                return None
            stamp, entry = item
            if now - stamp > COMPLETED_TTL_SECONDS:
                self._completed.pop(upload_id, None)
                return None
            return entry

    @staticmethod
    def _completed_payload(entry: dict) -> dict:
        size = entry["size"]
        return {
            "id": entry["id"],
            "name": entry["name"],
            "folder": entry["folder"],
            "size": size,
            "offset": size,
            "received": size,
            "chunk_size": entry["chunk_size"],
            "max_chunk": entry["max_chunk"],
            "complete": True,
            "done": True,
        }

    def _status_payload(self, session: UploadSession) -> dict:
        received = session.received()
        return {
            "id": session.id,
            "name": session.name,
            "folder": session.folder,
            "size": session.size,
            "offset": received,
            "received": received,
            "chunk_size": self.chunk_size,
            "max_chunk": self.max_chunk,
        }

    def _publish(self, session: UploadSession, folder_path: Path) -> Path:
        if session.policy == "replace":
            return self._publish_replace(session, folder_path)

        stem, suffix = os.path.splitext(session.name)

        for index in range(10000):
            candidate = self._candidate_name(stem, suffix, index)
            target = folder_path / candidate

            if target.exists():
                continue

            try:
                os.link(session.data_path, target)
            except FileExistsError:
                continue
            except OSError:
                try:
                    descriptor = os.open(
                        target,
                        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    )
                except FileExistsError:
                    continue
                except OSError as exc:
                    raise UploadError(
                        HTTPStatus.INTERNAL_SERVER_ERROR,
                        "could not create the destination file",
                    ) from exc
                os.close(descriptor)

                try:
                    os.replace(session.data_path, target)
                except OSError:
                    try:
                        with session.data_path.open("rb") as source:
                            with target.open("wb") as destination:
                                shutil.copyfileobj(
                                    source,
                                    destination,
                                    self.chunk_size,
                                )
                                destination.flush()
                                os.fsync(destination.fileno())
                        session.data_path.unlink()
                    except OSError as exc:
                        try:
                            target.unlink()
                        except OSError:
                            pass
                        raise UploadError(
                            HTTPStatus.INTERNAL_SERVER_ERROR,
                            "could not finalize the upload",
                        ) from exc
            else:
                try:
                    session.data_path.unlink()
                except OSError:
                    pass

            return target

        raise UploadError(
            HTTPStatus.CONFLICT,
            "too many files with that name",
        )

    @staticmethod
    def _publish_replace(session: UploadSession, folder_path: Path) -> Path:
        target = folder_path / session.name

        if target.exists() and target.is_dir():
            raise UploadError(
                HTTPStatus.CONFLICT,
                "a folder with that name already exists",
            )

        try:
            os.replace(session.data_path, target)
        except OSError as exc:
            raise UploadError(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not replace the existing file",
            ) from exc

        return target

    @staticmethod
    def _candidate_name(stem: str, suffix: str, index: int) -> str:
        if index == 0:
            return stem + suffix

        marker = f" ({index})"
        max_stem = MAX_FILENAME_LENGTH - len(marker) - len(suffix)
        if max_stem < 1:
            max_stem = 1
        return f"{stem[:max_stem]}{marker}{suffix}"

    @staticmethod
    def _write_manifest(path: Path, payload: dict) -> None:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)