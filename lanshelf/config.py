from __future__ import annotations

from dataclasses import dataclass


DEFAULT_MAX_TRANSFERS = 5
MAX_TRANSFERS_LIMIT = 20


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings shared by the server and the future desktop UI."""

    max_transfers: int = DEFAULT_MAX_TRANSFERS
    uploads_enabled: bool = True
    mdns_enabled: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.max_transfers, bool) or not isinstance(
            self.max_transfers, int
        ):
            raise TypeError("max_transfers must be an integer")
        if not 1 <= self.max_transfers <= MAX_TRANSFERS_LIMIT:
            raise ValueError(
                f"max_transfers must be between 1 and {MAX_TRANSFERS_LIMIT}"
            )