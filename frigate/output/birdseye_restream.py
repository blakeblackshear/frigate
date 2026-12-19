"""One local FFmpeg producer per Birdseye restream, shared by go2rtc viewers."""

import grp
import logging
import os
import socket
from pathlib import Path

logger = logging.getLogger(__name__)


class BirdseyeRestream:
    """Never let an encoder inherit bytes from another encoder's partial frame."""

    def __init__(self, path: str, width: int, height: int) -> None:
        self.frame_size = width * height * 3 // 2  # tightly packed yuv420p
        self.path = Path(path)
        self.client: socket.socket | None = None
        if self.path.is_socket():  # stale listener after an unclean shutdown
            self.path.unlink()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.listener.bind(str(self.path))
        except OSError:
            self.listener.close()
            raise

        try:
            self._set_permissions()
            self.listener.listen(1)
            self.listener.setblocking(False)
        except OSError:
            self.close()
            raise

    def _set_permissions(self) -> None:
        # Frigate and go2rtc normally run as distinct users. Older installs
        # and Docker --user can run both services under the same uid.
        mode = 0o600
        try:
            gid = grp.getgrnam("frigate-data").gr_gid
        except KeyError:
            pass
        else:
            if os.geteuid() == 0 or gid == os.getegid() or gid in os.getgroups():
                os.chown(self.path, -1, gid, follow_symlinks=False)
                mode = 0o660
        os.chmod(self.path, mode, follow_symlinks=False)

    def send(self, frame: bytes) -> None:
        """Send a complete frame if go2rtc has an encoder connected."""
        if len(frame) != self.frame_size:
            logger.error("Dropping invalid Birdseye frame (%d bytes)", len(frame))
            return

        if self.client is None:
            try:
                client, _ = self.listener.accept()
            except (BlockingIOError, ConnectionAbortedError):
                return  # no subscribers
            # Bound backpressure on Frigate's shared video output thread.
            client.settimeout(1.0)
            self.client = client

        try:
            self.client.sendall(frame)
        except OSError as exc:
            # Even a timeout can leave a partial frame. Discard the connection
            # so the next reader starts on the first byte of a new frame.
            if isinstance(exc, TimeoutError):
                logger.warning("Disconnecting stalled Birdseye encoder")
            else:
                logger.debug("Birdseye encoder disconnected: %s", exc)
            self.client.close()
            self.client = None

    def close(self) -> None:
        """Release the active connection and remove the listener."""
        if self.client is not None:
            self.client.close()
            self.client = None
        self.listener.close()
        self.path.unlink(missing_ok=True)
