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

    def test_background_verb_does_not_set_multiselect_model(self) -> None:
        events: list[tuple[str, str, str]] = []

        class FakeKey:
            def __init__(self, key: str) -> None:
                self.key = key

            def __enter__(self) -> "FakeKey":
                return self

            def __exit__(self, *exc: object) -> bool:
                return False

        def create_key(root, key, reserved, access):
            return FakeKey(key)

        def set_value(handle, name, reserved, value_type, value):
            events.append((handle.key, "set", name))

        def delete_value(handle, name):
            events.append((handle.key, "delete", name))
            raise FileNotFoundError(name)

        with mock.patch.object(
            context_menu.winreg, "CreateKeyEx", side_effect=create_key
        ), mock.patch.object(
            context_menu.winreg, "SetValueEx", side_effect=set_value
        ), mock.patch.object(
            context_menu.winreg, "DeleteValue", side_effect=delete_value
        ), mock.patch.object(context_menu, "_notify_shell"):
            context_menu.install()

        self.assertNotIn(
            (context_menu.BACKGROUND_KEY, "set", "MultiSelectModel"),
            events,
        )
        self.assertIn(
            (context_menu.BACKGROUND_KEY, "delete", "MultiSelectModel"),
            events,
        )
        self.assertIn(
            (context_menu.DIRECTORY_KEY, "set", "MultiSelectModel"),
            events,
        )
