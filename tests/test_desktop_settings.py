from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lanshelf.desktop.settings import DesktopSettings


class DesktopSettingsTests(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            DesktopSettings(
                root="C:/share",
                port=8010,
                max_transfers=3,
                uploads_enabled=False,
            ).save(path)

            loaded = DesktopSettings.load(path)
            self.assertEqual(loaded.root, "C:/share")
            self.assertEqual(loaded.port, 8010)
            self.assertEqual(loaded.max_transfers, 3)
            self.assertFalse(loaded.uploads_enabled)

    def test_missing_or_broken_file_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            self.assertEqual(DesktopSettings.load(path).port, 8000)

            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(DesktopSettings.load(path).port, 8000)

    def test_out_of_range_values_are_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(
                '{"port": 1, "max_transfers": 999, "unknown": true}',
                encoding="utf-8",
            )
            loaded = DesktopSettings.load(path)
            self.assertEqual(loaded.port, 8000)
            self.assertEqual(loaded.max_transfers, 20)