from __future__ import annotations

import mimetypes
import os
import re
import stat
from pathlib import Path
from urllib.parse import quote


MAX_LIST_ENTRIES = 2000

HIDDEN_NAMES = {
    "thumbs.db",
    "desktop.ini",
    "$recycle.bin",
    "system volume information",
}

WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

FILE_ATTRIBUTE_HIDDEN = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2)
FILE_ATTRIBUTE_SYSTEM = getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 0x4)

INLINE_MIME_PREFIXES = ("image/", "audio/", "video/", "text/")
INLINE_MIME_TYPES = {"application/pdf", "application/json"}


class InvalidPathError(ValueError):
    """The requested virtual path is unsafe or malformed."""


def normalize_virtual_path(raw: str) -> str:
    if not isinstance(raw, str):
        raise InvalidPathError("path must be text")
    if "\x00" in raw or "\\" in raw:
        raise InvalidPathError("path contains a forbidden character")

    if not raw.startswith("/"):
        raw = "/" + raw

    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise InvalidPathError("parent segments are not allowed")
        if ":" in part:
            raise InvalidPathError("colon is not allowed in a path segment")
        if is_windows_reserved_name(part):
            raise InvalidPathError("reserved Windows name")
        parts.append(part)

    return "/" + "/".join(parts)


def is_windows_reserved_name(name: str) -> bool:
    stem = name.split(".", 1)[0].rstrip(" .").upper()
    return stem in WINDOWS_RESERVED_NAMES


def is_hidden_name(name: str) -> bool:
    return (
        name.startswith(".")
        or name.startswith("~$")
        or name.casefold() in HIDDEN_NAMES
    )


def has_hidden_attribute(stat_result: os.stat_result) -> bool:
    """True when Windows marks the item hidden or system."""
    attributes = getattr(stat_result, "st_file_attributes", 0)
    return bool(attributes & (FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM))


def path_is_hidden(root: Path, virtual_path: str) -> bool:
    """True when any part of the requested path is hidden."""
    if virtual_path == "/":
        return False

    current = root
    for part in virtual_path.strip("/").split("/"):
        if is_hidden_name(part):
            return True

        current = current / part
        try:
            info = current.stat(follow_symlinks=False)
        except OSError:
            # A missing component is reported by the normal 404 path.
            return False

        if has_hidden_attribute(info):
            return True

    return False


def resolve_share_path(root: Path, raw_path: str) -> tuple[str, Path]:
    virtual_path = normalize_virtual_path(raw_path)
    root = root.resolve()

    if path_is_hidden(root, virtual_path):
        raise FileNotFoundError(virtual_path)

    relative = virtual_path.lstrip("/")
    candidate = root / relative if relative else root

    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise InvalidPathError("path cannot be resolved") from exc

    if not resolved.is_relative_to(root):
        raise InvalidPathError("path escapes the share root")

    return virtual_path, resolved


def resolve_file(root: Path, raw_path: str) -> tuple[str, Path]:
    virtual_path, target = resolve_share_path(root, raw_path)

    if not target.exists():
        raise FileNotFoundError(target)
    if target.is_dir():
        raise IsADirectoryError(target)
    if not target.is_file():
        raise FileNotFoundError(target)

    return virtual_path, target


def natural_sort_key(name: str) -> tuple:
    """Compare digit runs by value: "2.txt" before "10.txt"."""
    parts = re.split(r"(\d+)", name.casefold())
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in parts
        if part
    )


def entry_sort_key(entry: dict) -> tuple:
    return (
        entry["type"] != "dir",
        natural_sort_key(entry["name"]),
        entry["name"].casefold(),
    )

def list_directory(root: Path, raw_path: str) -> dict:
    virtual_path, target = resolve_share_path(root, raw_path)

    if not target.exists():
        raise FileNotFoundError(target)
    if not target.is_dir():
        raise NotADirectoryError(target)

    entries: list[dict] = []

    with os.scandir(target) as scanner:
        for item in scanner:
            if is_hidden_name(item.name):
                continue

            try:
                # Symlinks and junctions are skipped entirely. A crafted URL
                # through one would still be caught by the resolve() check.
                if item.is_symlink() or item.is_junction():
                    continue

                info = item.stat(follow_symlinks=False)
                if has_hidden_attribute(info):
                    continue

                if item.is_dir(follow_symlinks=False):
                    entries.append(
                        {
                            "name": item.name,
                            "type": "dir",
                            "size": None,
                            "mtime": info.st_mtime,
                            "path": join_virtual(virtual_path, item.name),
                        }
                    )
                elif item.is_file(follow_symlinks=False):
                    entry_path = join_virtual(virtual_path, item.name)
                    extension = Path(item.name).suffix.lower().lstrip(".")
                    mime = guess_mime(item.name)
                    view_url = "/files" + quote(entry_path, safe="/")
                    entries.append(
                        {
                            "name": item.name,
                            "type": "file",
                            "size": info.st_size,
                            "mtime": info.st_mtime,
                            "path": entry_path,
                            "extension": extension,
                            "mime": mime,
                            "inline": is_inline_type(mime),
                            "view_url": view_url,
                            "download_url": view_url + "?download=1",
                        }
                    )
            except OSError:
                continue

    entries.sort(key=entry_sort_key)

    truncated = len(entries) > MAX_LIST_ENTRIES
    if truncated:
        entries = entries[:MAX_LIST_ENTRIES]

    return {
        "path": virtual_path,
        "parent": parent_of(virtual_path),
        "breadcrumbs": breadcrumbs_for(virtual_path),
        "entries": entries,
        "truncated": truncated,
        "limit": MAX_LIST_ENTRIES,
    }

def parent_of(virtual_path: str) -> str | None:
    if virtual_path == "/":
        return None
    parent = virtual_path.rsplit("/", 1)[0]
    return parent or "/"


def breadcrumbs_for(virtual_path: str) -> list[dict]:
    crumbs = [{"name": "Home", "path": "/"}]
    if virtual_path == "/":
        return crumbs

    current = ""
    for part in virtual_path.strip("/").split("/"):
        current += "/" + part
        crumbs.append({"name": part, "path": current})
    return crumbs


def join_virtual(parent: str, name: str) -> str:
    if parent == "/":
        return "/" + name
    return parent + "/" + name


def guess_mime(name: str) -> str:
    mime_type, _ = mimetypes.guess_file_type(name)
    return mime_type or "application/octet-stream"


def is_inline_type(mime: str) -> bool:
    base = mime.split(";", 1)[0].strip().lower()

    # HTML and XML can run active content when opened as a document.
    if base in {"text/html", "application/xhtml+xml"}:
        return False
    if base in {"application/xml", "text/xml"} or base.endswith("+xml"):
        return False

    if base in INLINE_MIME_TYPES:
        return True
    return base.startswith(INLINE_MIME_PREFIXES)