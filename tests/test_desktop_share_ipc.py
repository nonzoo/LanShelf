from __future__ import annotations

import queue
import tempfile
import time
import unittest
from pathlib import Path

from lanshelf.desktop.share_ipc import ShareListener, send_share


class ShareIpcTests(unittest.TestCase):
    def test_folder_round_trip(self) -> None:
        received: queue.Queue[Path] = queue.Queue()
        window_class = f"LanShelfShareTest-{time.time_ns()}"
        listener = ShareListener(received.put, window_class=window_class)
        listener.start()
        self.addCleanup(listener.stop)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertTrue(
                send_share(
                    folder,
                    timeout=2.0,
                    window_class=window_class,
                )
            )
            self.assertEqual(received.get(timeout=2.0), folder)

    def test_missing_receiver_returns_false(self) -> None:
        window_class = f"LanShelfNoReceiver-{time.time_ns()}"
        self.assertFalse(
            send_share(
                Path("C:\\"),
                timeout=0.2,
                window_class=window_class,
            )
        )

    def test_too_long_path_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            send_share(Path("C:\\" + "x" * 40000))