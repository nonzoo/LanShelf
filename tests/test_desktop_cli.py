from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lanshelf.desktop.app import parse_args, resolve_share_folder
from lanshelf.desktop.resources import resource_root


class DesktopCliTests(unittest.TestCase):
    def test_share_and_install_flags_are_parsed(self) -> None:
        args = parse_args(
            ["--share", r"C:\Share", "--install-menu"]
        )
        self.assertEqual(args.share, r"C:\Share")
        self.assertTrue(args.install_menu)
        self.assertFalse(args.remove_menu)
        self.assertFalse(args.with_drive_menu)

    def test_remove_menu_and_drive_flag_are_parsed(self) -> None:
        args = parse_args(["--remove-menu", "--with-drive-menu"])
        self.assertTrue(args.remove_menu)
        self.assertTrue(args.with_drive_menu)

    def test_share_folder_must_exist_and_be_a_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(
                resolve_share_folder(str(folder) + r"\."),
                folder.resolve(),
            )

            file = folder / "note.txt"
            file.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                resolve_share_folder(str(file))

            with self.assertRaises(ValueError):
                resolve_share_folder(str(folder / "missing"))

    def test_resources_resolve_from_the_source_tree(self) -> None:
        self.assertTrue(
            (resource_root() / "web" / "index.html").is_file()
        )