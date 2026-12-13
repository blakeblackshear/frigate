"""Tests for stopping camera capture without concurrent reads from FFmpeg."""

import subprocess as sp
import unittest
from unittest.mock import MagicMock, call, patch

from frigate.config.camera.ffmpeg import CameraRoleEnum
from frigate.video.ffmpeg import CameraWatchdog


class TestCameraWatchdogStop(unittest.TestCase):
    def _build_stopping_watchdog(self, capture_reading: bool) -> CameraWatchdog:
        watchdog = CameraWatchdog.__new__(CameraWatchdog)
        watchdog.config = MagicMock()
        watchdog.logger = MagicMock()
        watchdog.ffmpeg_other_processes = []
        watchdog.ffmpeg_detect_process = MagicMock()
        watchdog.capture_thread = MagicMock()
        watchdog.capture_thread.is_alive.return_value = capture_reading
        return watchdog

    def test_live_capture_thread_terminates_without_reading_stdout(self):
        watchdog = self._build_stopping_watchdog(capture_reading=True)
        process = watchdog.ffmpeg_detect_process

        with patch("frigate.video.ffmpeg.stop_ffmpeg") as stop_ffmpeg:
            watchdog.stop_all_ffmpeg()

        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=30)
        process.kill.assert_not_called()
        process.communicate.assert_not_called()
        stop_ffmpeg.assert_not_called()
        self.assertIsNone(watchdog.ffmpeg_detect_process)

    def test_live_capture_thread_kills_ffmpeg_that_ignores_sigterm(self):
        watchdog = self._build_stopping_watchdog(capture_reading=True)
        process = watchdog.ffmpeg_detect_process
        process.wait.side_effect = [sp.TimeoutExpired("ffmpeg", 30), 0]

        watchdog.stop_all_ffmpeg()

        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_args_list, [call(timeout=30), call()])
        process.communicate.assert_not_called()

    def test_joined_capture_thread_uses_stop_ffmpeg(self):
        watchdog = self._build_stopping_watchdog(capture_reading=False)
        process = watchdog.ffmpeg_detect_process
        watchdog.capture_thread.is_alive.side_effect = [True, False]

        with patch("frigate.video.ffmpeg.stop_ffmpeg") as stop_ffmpeg:
            watchdog.stop_all_ffmpeg()

        stop_ffmpeg.assert_called_once_with(process, watchdog.logger)
        process.terminate.assert_not_called()
        self.assertIsNone(watchdog.ffmpeg_detect_process)


class TestCameraWatchdogStatus(unittest.TestCase):
    def test_recovery_published_immediately_after_record_restart(self):
        watchdog = CameraWatchdog.__new__(CameraWatchdog)
        watchdog.config = MagicMock()
        watchdog.config.name = "entrance"
        watchdog.requestor = MagicMock()
        watchdog.sleeptime = 60
        watchdog._last_record_status = "online"
        watchdog._last_record_status_update_time = 100

        watchdog._send_roles_offline([CameraRoleEnum.record], 101)
        watchdog._send_record_status("online", 102)
        watchdog._send_record_status("online", 103)

        self.assertEqual(
            watchdog.requestor.send_data.call_args_list,
            [
                call("entrance/status/record", "offline"),
                call("entrance/status/record", "online"),
            ],
        )
