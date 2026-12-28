"""Frame boundaries when the go2rtc Birdseye encoder reconnects."""

import os
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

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


class TestBirdseyeSocketPermissions(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "birdseye.sock"

    def open_socket(self) -> None:
        """Create a fresh listener and track it for cleanup."""
        output = BirdseyeRestream(str(self.path), 2, 2)
        self.addCleanup(output.close)

    def test_shared_service_group(self) -> None:
        """Select the runtime service group regardless of the initial umask."""
        group = Mock(gr_gid=os.getegid())
        with (
            patch("grp.getgrnam", return_value=group) as lookup,
            patch("os.chown", wraps=os.chown) as chown,
        ):
            self.open_socket()
        lookup.assert_called_once_with("frigate-data")
        chown.assert_called_once_with(
            self.path, -1, group.gr_gid, follow_symlinks=False
        )
        self.assertEqual(self.path.stat().st_gid, group.gr_gid)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o660)

    @unittest.skipUnless(
        os.geteuid() == 0 and Path("/command/s6-setuidgid").is_file(),
        "requires the Frigate container's service accounts",
    )
    def test_go2rtc_can_connect(self) -> None:
        """Use the same account and supplementary groups as the go2rtc service."""
        self.path.parent.chmod(0o711)
        self.open_socket()
        subprocess.run(
            [
                "/command/s6-setuidgid",
                "go2rtc",
                sys.executable,
                "-c",
                "import socket, sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])",
                str(self.path),
            ],
            check=True,
            timeout=5,
        )

    def test_missing_group(self) -> None:
        """A single-user install needs only owner access."""
        with patch("grp.getgrnam", side_effect=KeyError):
            self.open_socket()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_custom_user_without_membership(self) -> None:
        """Docker --user may omit the image's supplementary groups."""
        gid = max(os.getegid(), *os.getgroups(), 0) + 1
        with (
            patch("grp.getgrnam", return_value=Mock(gr_gid=gid)),
            patch("os.geteuid", return_value=1000),
            patch("os.chown") as chown,
        ):
            self.open_socket()
        chown.assert_not_called()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_setup_failure_unlinks_bound_socket(self) -> None:
        """Do not leave a listener with unintended permissions."""
        with (
            patch("os.chmod", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            self.open_socket()
        self.assertFalse(self.path.exists())
