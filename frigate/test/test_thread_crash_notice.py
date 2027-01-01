"""A crash in one of the app's threads is reported as a notice."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from frigate.app import FrigateApp
from frigate.notices.types import NOTICE_KINDS


class CrashingThread(threading.Thread):
    def run(self) -> None:
        raise RuntimeError("crash")


class TestThreadCrashNotice(unittest.TestCase):
    def setUp(self) -> None:
        self.default_hook = MagicMock()
        hook_patch = patch("threading.excepthook", self.default_hook)
        hook_patch.start()
        self.addCleanup(hook_patch.stop)

        notice_patch = patch("frigate.app.raise_notice")
        self.raise_notice = notice_patch.start()
        self.addCleanup(notice_patch.stop)

        self.app = FrigateApp.__new__(FrigateApp)
        self.app.stop_event = threading.Event()
        self.app.install_thread_crash_notice()
        self.thread = CrashingThread(name="event_cleanup")

    def _crash(self) -> None:
        self.thread.start()
        self.thread.join()

        # the traceback still reaches the log
        self.default_hook.assert_called_once()

    def test_app_thread_raises_a_notice(self) -> None:
        self.app.event_cleanup = self.thread

        self._crash()

        self.raise_notice.assert_called_once_with(
            "thread_crashed",
            scope="event_cleanup",
            params={"thread": "event_cleanup"},
        )
        self.assertIn("thread_crashed", NOTICE_KINDS)

    def test_other_threads_raise_nothing(self) -> None:
        self._crash()

        self.raise_notice.assert_not_called()

    def test_crash_during_shutdown_raises_nothing(self) -> None:
        self.app.event_cleanup = self.thread
        self.app.stop_event.set()

        self._crash()

        self.raise_notice.assert_not_called()


if __name__ == "__main__":
    unittest.main()
