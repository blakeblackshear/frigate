"""Frigate keeps running when the recordings storage is offline."""

import asyncio
import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from frigate.api.export import RECORDINGS_UNAVAILABLE_MESSAGE, _validate_export_source
from frigate.app import FrigateApp
from frigate.const import BASE_DIR, CONFIG_DIR
from frigate.record.cleanup import RecordingCleanup
from frigate.record.export import PlaybackSourceEnum, RecordingExporter
from frigate.record.maintainer import RecordingMaintainer
from frigate.stats.util import stats_snapshot
from frigate.storage import StorageMaintainer
from frigate.test.test_tracked_object_zones import CAMERA, _config, _obj_data
from frigate.track.tracked_object import TrackedObject
from frigate.util.media import recordings_available, sync_all_media

# mkdir under /proc fails for every user, so the tests do not depend on the
# permissions of whoever runs them
OFFLINE_DIR = "/proc/frigate-offline"


class TestRecordingsAvailable(unittest.TestCase):
    def test_checks_the_nearest_existing_parent_of_a_missing_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("frigate.util.media.RECORD_DIR", f"{tmp}/a/b/recordings"),
                patch("frigate.util.media.os.access", return_value=True) as access,
            ):
                self.assertTrue(recordings_available())

            self.assertEqual(access.call_args.args[0], tmp)

    def test_unwritable_directory_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("frigate.util.media.RECORD_DIR", tmp),
                patch("frigate.util.media.os.access", return_value=False),
            ):
                self.assertFalse(recordings_available())


class TestEnsureDirs(unittest.TestCase):
    def _app(self) -> FrigateApp:
        app = FrigateApp.__new__(FrigateApp)
        app.config_holder = MagicMock()
        app.config_holder.config.face_recognition.enabled = False
        app.config_holder.config.semantic_search.enabled = False
        return app

    def _ensure_dirs(self, failing_prefix: str) -> Mock:
        def makedirs(path: str, exist_ok: bool = False) -> None:
            if path.startswith(failing_prefix):
                raise PermissionError(1, "Operation not permitted", path)

        with (
            patch("frigate.app.os.path.exists", return_value=False),
            patch("frigate.app.os.path.islink", return_value=False),
            patch("frigate.app.os.makedirs", side_effect=makedirs) as mocked,
            patch("frigate.app.chown_to_runtime"),
        ):
            self._app().ensure_dirs()

        return mocked

    def test_starts_without_the_media_volume(self):
        mocked = self._ensure_dirs(f"{BASE_DIR}/")

        self.assertIn(CONFIG_DIR, [call.args[0] for call in mocked.call_args_list])

    def test_config_directory_is_still_required(self):
        with self.assertRaises(PermissionError):
            self._ensure_dirs(CONFIG_DIR)


class TestRecordingMaintainerOffline(unittest.TestCase):
    def _maintainer(self) -> RecordingMaintainer:
        camera_config = MagicMock()
        camera_config.record.enabled = True

        maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
        maintainer.config = MagicMock()
        maintainer.config.cameras = {"cam": camera_config}
        maintainer.end_time_cache = {}
        maintainer.drop_segment = MagicMock()
        return maintainer

    def test_segments_are_discarded_while_storage_is_offline(self):
        maintainer = self._maintainer()
        maintainer.storage_available = False
        probe = AsyncMock()

        with patch("frigate.record.maintainer.get_video_properties", probe):
            result = asyncio.run(
                maintainer.validate_and_move_segment(
                    "cam",
                    reviews=[],
                    recording={
                        "start_time": datetime.datetime.now(datetime.UTC),
                        "cache_path": "/tmp/cache/cam@20260101000000+0000.mp4",
                        "stream_type": "main",
                    },
                )
            )

        self.assertIsNone(result)
        probe.assert_not_awaited()
        maintainer.drop_segment.assert_called_once()

    def test_recording_resumes_when_storage_returns(self):
        maintainer = self._maintainer()

        with patch("frigate.record.maintainer.recordings_available") as available:
            available.return_value = False
            maintainer._refresh_storage_available()
            self.assertFalse(maintainer.storage_available)

            available.return_value = True
            maintainer._refresh_storage_available()
            self.assertTrue(maintainer.storage_available)


class TestStorageMaintainerOffline(unittest.TestCase):
    def _maintainer(self) -> StorageMaintainer:
        maintainer = StorageMaintainer.__new__(StorageMaintainer)
        maintainer.config = MagicMock()
        maintainer.config.safe_mode = False
        maintainer.camera_storage_stats = {}
        maintainer.config_subscriber = MagicMock()
        return maintainer

    def test_unreadable_storage_does_not_need_cleanup(self):
        with patch(
            "frigate.storage.shutil.disk_usage", side_effect=FileNotFoundError("gone")
        ):
            self.assertFalse(self._maintainer().check_storage_needs_cleanup())

    def test_a_failed_pass_does_not_end_maintenance(self):
        maintainer = self._maintainer()
        maintainer.stop_event = MagicMock()
        maintainer.stop_event.wait.side_effect = [False, False, True]

        with (
            patch.object(maintainer, "calculate_camera_bandwidth"),
            patch.object(
                maintainer, "_maintain_once", side_effect=[OSError("offline"), None]
            ) as maintain,
        ):
            maintainer.run()

        self.assertEqual(maintain.call_count, 2)


class TestRecordingCleanupOffline(unittest.TestCase):
    def test_expiry_waits_for_the_storage(self):
        cleanup = RecordingCleanup.__new__(RecordingCleanup)
        cleanup.config = MagicMock()
        cleanup.config.safe_mode = False
        cleanup.config.record.expire_interval = 1
        cleanup.stop_event = MagicMock()
        cleanup.stop_event.wait.side_effect = [False, True]

        with (
            patch("frigate.record.cleanup.recordings_available", return_value=False),
            patch.object(cleanup, "clean_tmp_previews"),
            patch.object(cleanup, "clean_tmp_clips"),
            patch.object(cleanup, "expire_recordings") as expire,
            patch.object(cleanup, "truncate_wal") as truncate,
        ):
            cleanup.run()

        expire.assert_not_called()
        truncate.assert_called_once()


class TestExportAfterStorageReturns(unittest.TestCase):
    def test_export_directories_are_created_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("frigate.record.export.EXPORT_DIR", f"{tmp}/media/exports"),
                patch("frigate.record.export.CLIPS_DIR", f"{tmp}/media/clips"),
            ):
                RecordingExporter(
                    MagicMock(),
                    "cam_abc123",
                    "cam",
                    None,
                    None,
                    1_000,
                    2_000,
                    PlaybackSourceEnum.recordings,
                )

            self.assertTrue(os.path.isdir(f"{tmp}/media/exports"))
            self.assertTrue(os.path.isdir(f"{tmp}/media/clips/export"))


class TestTrackedObjectOffline(unittest.TestCase):
    def setUp(self):
        config = _config()
        self.obj = TrackedObject(
            config.model_for_camera(CAMERA),
            config.cameras[CAMERA],
            config.ui,
            {},
            {**_obj_data(200, 1000.0), "score_history": [0.9]},
        )

    def test_thumbnail_write_does_not_raise(self):
        with (
            patch("frigate.track.tracked_object.THUMB_DIR", OFFLINE_DIR),
            patch.object(self.obj, "get_thumbnail", return_value=b"thumb"),
        ):
            self.obj.write_thumbnail_to_disk()

    def test_snapshot_write_does_not_raise(self):
        with (
            patch("frigate.track.tracked_object.CLIPS_DIR", OFFLINE_DIR),
            patch.object(self.obj, "get_clean_webp", return_value=b"webp"),
        ):
            self.obj.write_snapshot_to_disk()


class TestOfflineReporting(unittest.TestCase):
    def _snapshot(self, available: bool) -> dict:
        config = SimpleNamespace(
            cameras={},
            telemetry=SimpleNamespace(stats=SimpleNamespace(network_bandwidth=False)),
        )
        tracking = {
            "camera_metrics": {},
            "detectors": {},
            "started": 0,
            "latest_frigate_version": "",
            "processes": {},
            "storage_maintainer": None,
        }

        with (
            patch("frigate.stats.util.get_detector_stats", return_value={}),
            patch("frigate.stats.util.embeddings_stats", return_value={}),
            patch("frigate.stats.util.calculate_shm_requirements", return_value={}),
            patch("frigate.stats.util.recordings_available", return_value=available),
        ):
            return stats_snapshot(config, tracking, Mock())

    def test_stats_report_the_storage_state(self):
        self.assertFalse(self._snapshot(False)["service"]["recordings_available"])
        self.assertTrue(self._snapshot(True)["service"]["recordings_available"])

    def test_export_is_refused(self):
        with patch("frigate.api.export.recordings_available", return_value=False):
            self.assertEqual(
                _validate_export_source("cam", 0, 10, MagicMock()),
                RECORDINGS_UNAVAILABLE_MESSAGE,
            )

    def test_media_sync_is_refused(self):
        # force skips the safety threshold that would otherwise catch this
        with patch("frigate.util.media.recordings_available", return_value=False):
            with self.assertRaises(RuntimeError):
                sync_all_media(force=True)
