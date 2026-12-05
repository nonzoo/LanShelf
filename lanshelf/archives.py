from __future__ import annotations

import os
import re
import time
import zipfile
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO

from .files import InvalidPathError, resolve_file

MAX_ZIP_ENTRIES = 1000
COPY_CHUNK = 1024 * 1024
ZIP_NAME_LIMIT = 80
ZIP64_THRESHOLD = 0x7FFFFFFF
MIN_ZIP_YEAR = 1980
MAX_ZIP_YEAR = 2107

FORBIDDEN_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class ZipRequestError(Exception):
    """A download request that cannot be turned into an archive."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def safe_zip_name(folder: object) -> str:
    """Build a friendly download name from the folder being browsed."""
    raw = folder if isinstance(folder, str) else "/"
    name = raw.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    name = FORBIDDEN_FILENAME.sub("_", name).strip(" .")
    if not name:
        name = "lanshelf"
    return f"{name[:ZIP_NAME_LIMIT]}.zip"


def resolve_zip_entries(
    root: Path,
    raw_paths: object,
) -> tuple[list[tuple[Path, str]], int]:
    """Validate requested files and return (path, archive name) pairs."""
    if not isinstance(raw_paths, list) or not raw_paths:
        raise ZipRequestError(
            HTTPStatus.BAD_REQUEST,
            "select at least one file",
        )

    if len(raw_paths) > MAX_ZIP_ENTRIES:
        raise ZipRequestError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            f"at most {MAX_ZIP_ENTRIES} files fit in one zip",
        )

    entries: list[tuple[Path, str]] = []
    total = 0
    seen_targets: set[Path] = set()
    used_names: set[str] = set()

    for raw in raw_paths:
        if not isinstance(raw, str):
            raise ZipRequestError(
                HTTPStatus.BAD_REQUEST,
                "paths must be text",
            )

        try:
            _, target = resolve_file(root, raw)
        except InvalidPathError:
            raise ZipRequestError(
                HTTPStatus.FORBIDDEN,
                "invalid path",
            ) from None
        except IsADirectoryError:
            raise ZipRequestError(
                HTTPStatus.BAD_REQUEST,
                "folders cannot be added to a zip",
            ) from None
        except FileNotFoundError:
            raise ZipRequestError(
                HTTPStatus.NOT_FOUND,
                "file not found",
            ) from None
        except PermissionError:
            raise ZipRequestError(
                HTTPStatus.FORBIDDEN,
                "permission denied",
            ) from None
        except OSError:
            raise ZipRequestError(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not read a file",
            ) from None

        try:
            key = target.resolve()
        except (OSError, RuntimeError):
            key = target

        if key in seen_targets:
            continue
        seen_targets.add(key)

        try:
            size = target.stat().st_size
        except OSError:
            raise ZipRequestError(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not read a file",
            ) from None

        entries.append(
            (
                target,
                _archive_name(_safe_entry_name(target.name), used_names),
            )
        )
        total += size

    if not entries:
        raise ZipRequestError(
            HTTPStatus.BAD_REQUEST,
            "select at least one file",
        )

    return entries, total


def write_zip(
    entries: list[tuple[Path, str]],
    stream: BinaryIO,
) -> None:
    """Stream a stored (uncompressed) zip archive to an unseekable sink."""
    with zipfile.ZipFile(
        stream,
        "w",
        compression=zipfile.ZIP_STORED,
        allowZip64=True,
    ) as archive:
        for target, arcname in entries:
            try:
                source = target.open("rb")
                size = source.seek(0, os.SEEK_END)
                source.seek(0)
            except OSError:
                continue

            info = zipfile.ZipInfo(
                arcname,
                date_time=_zip_date_time(target),
            )
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o600 << 16

            with source, archive.open(
                info,
                "w",
                force_zip64=size > ZIP64_THRESHOLD,
            ) as destination:
                while True:
                    chunk = source.read(COPY_CHUNK)
                    if not chunk:
                        break
                    destination.write(chunk)


def _safe_entry_name(name: str) -> str:
    cleaned = FORBIDDEN_FILENAME.sub("_", name).strip(" .")
    if not cleaned:
        cleaned = "file"
    return cleaned[:200]


def _archive_name(name: str, used_names: set[str]) -> str:
    if name.casefold() not in used_names:
        used_names.add(name.casefold())
        return name
    stem, suffix = os.path.splitext(name)
    for index in range(1, 10000):
        candidate = f"{stem} ({index}){suffix}"
        if candidate.casefold() not in used_names:
            used_names.add(candidate.casefold())
            return candidate

    raise ZipRequestError(
        HTTPStatus.BAD_REQUEST,
        "too many files with the same name",
    )


def _zip_date_time(target: Path) -> tuple[int, int, int, int, int, int]:
    try:
        stamp = target.stat().st_mtime
        parts = time.localtime(stamp)
    except (OSError, OverflowError, ValueError):
        return (MIN_ZIP_YEAR, 1, 1, 0, 0, 0)

    if parts.tm_year < MIN_ZIP_YEAR:
        return (MIN_ZIP_YEAR, 1, 1, 0, 0, 0)
    if parts.tm_year > MAX_ZIP_YEAR:
        return (MAX_ZIP_YEAR, 12, 31, 23, 59, 58)
    return (
        parts.tm_year,
        parts.tm_mon,
        parts.tm_mday,
        parts.tm_hour,
        parts.tm_min,
        parts.tm_sec,
    )
