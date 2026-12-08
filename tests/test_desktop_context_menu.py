from __future__ import annotations

import unittest
from unittest import mock

from lanshelf.desktop import context_menu


class ContextMenuTests(unittest.TestCase):
    def test_keys_are_per_user_directory_verbs(self) -> None:
        self.assertEqual(
            context_menu.DIRECTORY_KEY,
            r"Software\Classes\Directory\shell\LanShelf",
        )
        self.assertEqual(
            context_menu.BACKGROUND_KEY,
            r"Software\Classes\Directory\Background\shell\LanShelf",
        )
        self.assertEqual(
            context_menu.DRIVE_KEY,
            r"Software\Classes\Drive\shell\LanShelf",
        )

    def test_command_quotes_folder_and_protects_drive_roots(self) -> None:
        value = context_menu.command("%1")
        self.assertTrue(value.endswith('--share "%1\\."'))

    def test_frozen_command_uses_the_installed_exe(self) -> None:
        with mock.patch.object(
            context_menu.sys, "frozen", True, create=True
        ), mock.patch.object(
            context_menu.sys,
            "executable",
            r"C:\Program Files\LanShelf\LanShelf.exe",
        ):
            value = context_menu.command("%V")
        self.assertEqual(
            value,
            r'"C:\Program Files\LanShelf\LanShelf.exe" --share "%V\."',
        )