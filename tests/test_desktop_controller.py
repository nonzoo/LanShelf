from __future__ import annotations

import http.client
import socket
import tempfile
import unittest
from pathlib import Path

from lanshelf.desktop.controller import ServerController


class ServerControllerTests(unittest.TestCase):
    def test_start_stop_and_pin_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            controller = ServerController(Path(tmp), port=0)
            self.addCleanup(controller.stop)

            url = controller.start()
            self.assertTrue(controller.running)
            self.assertTrue(url.startswith("http://"))
            self.assertGreater(controller.port, 0)

            controller.set_pin("123456")
            self.assertEqual(controller.pin, "123456")

            controller.stop()
            self.assertFalse(controller.running)

    def test_stop_closes_keep_alive_connections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            controller = ServerController(Path(tmp), port=0)
            self.addCleanup(controller.stop)
            controller.start()

            connection = http.client.HTTPConnection(
                "127.0.0.1", controller.port, timeout=3
            )
            try:
                connection.request("GET", "/health")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()

                controller.stop()

                with self.assertRaises(
                    (ConnectionError, OSError, http.client.HTTPException)
                ):
                    connection.request("GET", "/health")
                    connection.getresponse()
            finally:
                connection.close()

    def test_logs_capture_requests_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            controller = ServerController(Path(tmp), port=0)
            self.addCleanup(controller.stop)
            controller.start()

            connection = http.client.HTTPConnection(
                "127.0.0.1", controller.port, timeout=3
            )
            try:
                connection.request("GET", "/health")
                response = connection.getresponse()
                response.read()
            finally:
                connection.close()

            logs = controller.logs()
            self.assertTrue(any("/health" in line for line in logs), logs)

            controller.clear_logs()
            self.assertEqual(controller.logs(), [])

    def test_port_conflict_uses_the_next_free_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            blocked_port = blocker.getsockname()[1]
            self.addCleanup(blocker.close)

            controller = ServerController(
                Path(tmp), port=blocked_port, host="127.0.0.1"
            )
            self.addCleanup(controller.stop)
            url = controller.start()

            self.assertNotEqual(controller.port, blocked_port)
            self.assertTrue(url.endswith(f":{controller.port}"), url)

    def test_missing_folder_is_rejected(self) -> None:
        controller = ServerController(Path("Z:/does-not-exist"), port=0)
        with self.assertRaises(Exception):
            controller.start()