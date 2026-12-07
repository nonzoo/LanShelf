from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_PORT = 8000
DEFAULT_TRANSFERS = 5


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "LanShelf"


@dataclass
class DesktopSettings:
    root: str = ""
    port: int = DEFAULT_PORT
    max_transfers: int = DEFAULT_TRANSFERS
    uploads_enabled: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "DesktopSettings":
        target = path or config_dir() / "settings.json"
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in known}).normalized()

    def save(self, path: Path | None = None) -> None:
        target = path or config_dir() / "settings.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def normalized(self) -> "DesktopSettings":
        try:
            port = int(self.port)
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        try:
            transfers = int(self.max_transfers)
        except (TypeError, ValueError):
            transfers = DEFAULT_TRANSFERS
        return DesktopSettings(
            root=str(self.root or ""),
            port=port if 1024 <= port <= 65535 else DEFAULT_PORT,
            max_transfers=min(max(transfers, 1), 20),
            uploads_enabled=bool(self.uploads_enabled),
        )