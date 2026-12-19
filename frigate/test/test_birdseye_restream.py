"""Frame boundaries when the go2rtc Birdseye encoder reconnects."""

import socket
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

from frigate.output.birdseye_restream import BirdseyeRestream


class TestBirdseyeRestream(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "birdseye.sock")
        self.output = BirdseyeRestream(self.path, 1920, 1080)
        self.addCleanup(self.output.close)

    def connect(self) -> socket.socket:
        """Connect a local reader with a bounded wait for test failures."""
        reader = socket.socket(socket.AF_UNIX)
        self.addCleanup(reader.close)
        reader.settimeout(3)
        reader.connect(self.path)
        return reader

    def test_disconnect_mid_frame(self) -> None:
        """A replacement encoder must never inherit the old encoder's tail."""
        first = self.connect()
        with ThreadPoolExecutor(max_workers=1) as pool:
            writing = pool.submit(self.output.send, bytes(self.output.frame_size))
            self.assertTrue(first.recv(4096))
            replacement = self.connect()
            first.close()
            writing.result(timeout=3)

            expected = b"X" * self.output.frame_size
            writing = pool.submit(self.output.send, expected)
            with replacement.makefile("rb") as stream:
                self.assertEqual(stream.read(len(expected)), expected)
            writing.result(timeout=3)

    def test_incomplete_frame_is_dropped(self) -> None:
        """An invalid producer frame must not shift later frames."""
        reader = self.connect()
        with self.assertLogs("frigate.output.birdseye_restream", level="ERROR"):
            self.output.send(b"partial")
        with self.assertRaises(BlockingIOError):
            reader.setblocking(False)
            reader.recv(1)

    def test_stalled_encoder_is_disconnected(self) -> None:
        """An interrupted send can leave a partial frame on that connection."""
        client = Mock(spec=socket.socket)
        client.sendall.side_effect = TimeoutError
        self.output.client = client
        with self.assertLogs("frigate.output.birdseye_restream", level="WARNING"):
            self.output.send(bytes(self.output.frame_size))
        client.close.assert_called_once()
        self.assertIsNone(self.output.client)

    def test_no_reader(self) -> None:
        """The normal idle case does not require an encoder."""
        self.output.send(bytes(self.output.frame_size))
        self.assertIsNone(self.output.client)
