"""Frigate keeps running when the recordings storage is offline."""

import asyncio
import datetime
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import numpy as np
from peewee import SqliteDatabase

from frigate.api.export import _validate_export_source
from frigate.app import FrigateApp
from frigate.camera.state import CameraState
from frigate.comms.recordings_updater import RecordingsDataTypeEnum
from frigate.const import BASE_DIR, CACHE_DIR, CONFIG_DIR, MODEL_CACHE_DIR
from frigate.data_processing.common.face.recognizer import (
    ArcFaceRecognizer,
    FaceNetRecognizer,
)
from frigate.events.maintainer import EventProcessor
from frigate.events.types import EventStateEnum
from frigate.jobs.export import ExportJob, ExportJobManager, reap_stale_exports
from frigate.models import Event, Export, Recordings, RecordingsToDelete
from frigate.output.preview import FOLDER_PREVIEW_FRAMES, PreviewRecorder
from frigate.record.cleanup import RecordingCleanup
from frigate.record.export import PlaybackSourceEnum, RecordingExporter
from frigate.record.maintainer import RecordingMaintainer, SegmentInfo
from frigate.review.maintainer import PendingReviewSegment
from frigate.review.types import SeverityEnum
from frigate.stats.util import stats_snapshot
from frigate.storage import StorageMaintainer
from frigate.test.test_record_sub_maintainer import (
    _build_chaining_maintainer,
    _validate_segment,
)
from frigate.test.test_tracked_object_zones import CAMERA, _config, _obj_data
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.track.tracked_object import TrackedObject
from frigate.types import JobStatusTypesEnum
from frigate.util.media import (
    RECORDINGS_UNAVAILABLE_MESSAGE,
    recordings_available,
    sync_all_media,
    sync_recordings,
)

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

        created = [call.args[0] for call in mocked.call_args_list]

        # the failed media directories must not stop the ones after them
        for required in (CONFIG_DIR, CACHE_DIR, MODEL_CACHE_DIR):
            self.assertIn(required, created)

    def test_config_directory_is_still_required(self):
        with self.assertRaises(PermissionError):
            self._ensure_dirs(CONFIG_DIR)


class TestExportMigrationOffline(unittest.TestCase):
    def test_first_boot_with_the_volume_offline_does_not_crash(self):
        app = FrigateApp.__new__(FrigateApp)
        app.config_holder = MagicMock()

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("frigate.app.CONFIG_DIR", tmp),
            patch("frigate.app.migrate_exports", side_effect=FileNotFoundError("gone")),
        ):
            app.check_db_data_migrations()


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

    def test_segments_are_not_moved_while_storage_is_offline(self):
        maintainer = self._maintainer()
        maintainer.storage_available = False
        start = datetime.datetime.now(datetime.UTC)

        with patch("frigate.record.maintainer.os.makedirs") as makedirs:
            result = asyncio.run(
                maintainer.move_segment(
                    "cam",
                    "main",
                    start,
                    start,
                    10.0,
                    "/tmp/cache/cam@20260101000000+0000.mp4",
                    SegmentInfo(0, 0, 0, 0),
                )
            )

        self.assertIsNone(result)
        makedirs.assert_not_called()
        maintainer.drop_segment.assert_called_once()

    def test_segments_still_count_as_valid_while_storage_is_offline(self):
        # the camera watchdog restarts ffmpeg when no valid segment is
        # published for a while, so an outage must not stop them
        t0 = datetime.datetime(2026, 6, 10, 14, 30, 22, tzinfo=datetime.UTC).timestamp()
        maintainer = _build_chaining_maintainer(t0)
        maintainer.storage_available = False

        asyncio.run(_validate_segment(maintainer, t0, 0, 10.0))

        published = [
            call.args[1]
            for call in maintainer.recordings_publisher.publish.call_args_list
        ]
        self.assertIn(RecordingsDataTypeEnum.valid.value, published)

    def test_the_run_loop_checks_the_storage_every_cycle(self):
        maintainer = self._maintainer()
        maintainer.stop_event = MagicMock()
        maintainer.stop_event.is_set.side_effect = [False, False, True]
        maintainer.config_subscriber = MagicMock()
        maintainer.detection_subscriber = MagicMock()
        maintainer.detection_subscriber.check_for_update.return_value = None
        maintainer.requestor = MagicMock()
        maintainer.recordings_publisher = MagicMock()

        with (
            patch("frigate.record.maintainer.time.sleep"),
            patch.object(maintainer, "_refresh_storage_available") as refresh,
            patch.object(maintainer, "move_files", new=AsyncMock()),
        ):
            maintainer.run()

        refresh.assert_called_once()

    def test_recording_resumes_when_storage_returns(self):
        maintainer = self._maintainer()

        with (
            patch("frigate.record.maintainer.recordings_available") as available,
            patch("frigate.record.maintainer.raise_notice"),
            patch("frigate.record.maintainer.resolve_notice"),
        ):
            available.return_value = False
            maintainer._refresh_storage_available()
            self.assertFalse(maintainer.storage_available)

            available.return_value = True
            maintainer._refresh_storage_available()
            self.assertTrue(maintainer.storage_available)

    def test_the_outage_is_a_critical_notice_until_storage_returns(self):
        maintainer = self._maintainer()

        with (
            patch("frigate.record.maintainer.recordings_available") as available,
            patch("frigate.record.maintainer.raise_notice") as raised,
            patch("frigate.record.maintainer.resolve_notice") as resolved,
        ):
            available.return_value = False
            maintainer._refresh_storage_available()
            maintainer._refresh_storage_available()

            # once per outage, not once per cycle
            raised.assert_called_once_with("recordings_unavailable")
            resolved.assert_not_called()

            available.return_value = True
            maintainer._refresh_storage_available()
            maintainer._refresh_storage_available()

            resolved.assert_called_once_with("recordings_unavailable")
            raised.assert_called_once()

    def test_a_notice_from_before_a_restart_is_cleared_when_storage_is_fine(self):
        maintainer = self._maintainer()

        with (
            patch("frigate.record.maintainer.recordings_available", return_value=True),
            patch("frigate.record.maintainer.raise_notice") as raised,
            patch("frigate.record.maintainer.resolve_notice") as resolved,
        ):
            maintainer._refresh_storage_available()
            maintainer._refresh_storage_available()

        resolved.assert_called_once_with("recordings_unavailable")
        raised.assert_not_called()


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


class TestExportJobsOffline(unittest.TestCase):
    def test_a_failing_exporter_marks_the_job_failed(self):
        manager = ExportJobManager.__new__(ExportJobManager)
        manager.config = MagicMock()
        manager._broadcast_all_jobs = MagicMock()
        manager._schedule_job_cleanup = MagicMock()
        job = ExportJob(camera="cam")

        with patch(
            "frigate.jobs.export.RecordingExporter",
            side_effect=FileNotFoundError("gone"),
        ):
            manager.run_job(job)

        self.assertEqual(job.status, JobStatusTypesEnum.failed)
        self.assertIsNotNone(job.end_time)

    def test_stale_exports_are_kept_while_the_storage_is_offline(self):
        db = SqliteDatabase(":memory:")
        db.bind([Export])
        db.create_tables([Export])
        self.addCleanup(db.close)

        Export.create(
            id="stale",
            camera="cam",
            name="stale",
            date=1.0,
            video_path="/media/frigate/exports/stale.mp4",
            thumb_path="/media/frigate/clips/export/stale.webp",
            in_progress=True,
        )

        with patch("frigate.jobs.export.recordings_available", return_value=False):
            reap_stale_exports()

        self.assertIsNotNone(Export.get_or_none(Export.id == "stale"))

        with (
            patch("frigate.jobs.export.recordings_available", return_value=True),
            patch("frigate.jobs.export.shutil.rmtree"),
        ):
            reap_stale_exports()

        self.assertIsNone(Export.get_or_none(Export.id == "stale"))


class TestPipelineWritesOffline(unittest.TestCase):
    def test_review_thumbnail_write_does_not_raise(self):
        with patch("frigate.review.maintainer.CLIPS_DIR", OFFLINE_DIR):
            segment = PendingReviewSegment(
                "cam", 1000.0, SeverityEnum.alert, {}, {}, [], set()
            )

        segment.save_full_frame(MagicMock(), np.zeros((720, 640), np.uint8))

    def test_manual_event_images_do_not_raise(self):
        config = _config()
        state = CameraState(CAMERA, config, MagicMock(), MagicMock())

        with (
            patch("frigate.camera.state.CLIPS_DIR", OFFLINE_DIR),
            patch("frigate.camera.state.THUMB_DIR", OFFLINE_DIR),
        ):
            state.save_manual_event_image(
                np.zeros((480, 640, 3), np.uint8), "event", "person", {}
            )

    def test_manual_event_images_are_written_once_the_volume_returns(self):
        # the volume came back empty, so even the clips directory is missing
        state = CameraState(CAMERA, _config(), MagicMock(), MagicMock())

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch("frigate.camera.state.CLIPS_DIR", f"{tmp}/clips"),
                patch("frigate.camera.state.THUMB_DIR", f"{tmp}/clips/thumbs"),
            ):
                state.save_manual_event_image(
                    np.zeros((480, 640, 3), np.uint8), "event", "person", {}
                )

            self.assertTrue(os.path.exists(f"{tmp}/clips/{CAMERA}-event-clean.webp"))
            self.assertTrue(os.path.exists(f"{tmp}/clips/thumbs/{CAMERA}/event.webp"))

    def test_preview_recorder_starts_without_the_media_volume(self):
        config = _config()

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("frigate.output.preview.CACHE_DIR", tmp),
            patch(
                "frigate.output.preview.PREVIEW_CACHE_DIR",
                f"{tmp}/{FOLDER_PREVIEW_FRAMES}",
            ),
            patch("frigate.output.preview.CLIPS_DIR", OFFLINE_DIR),
            patch("frigate.output.preview.InterProcessRequestor"),
        ):
            PreviewRecorder(config.cameras[CAMERA])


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
            self.assertFalse(self.obj.write_snapshot_to_disk())

    def test_snapshot_write_reports_success(self):
        with (
            tempfile.TemporaryDirectory() as clips,
            patch("frigate.track.tracked_object.CLIPS_DIR", clips),
            patch.object(self.obj, "get_clean_webp", return_value=b"webp"),
        ):
            self.assertTrue(self.obj.write_snapshot_to_disk())
            self.assertEqual(len(os.listdir(clips)), 1)

    def test_snapshot_write_reports_a_frame_that_is_not_cached(self):
        with patch.object(self.obj, "get_clean_webp", return_value=None):
            self.assertFalse(self.obj.write_snapshot_to_disk())


class TestSnapshotFailureReachesTheEvent(unittest.TestCase):
    """An object that ends without a saved snapshot must not offer one."""

    def setUp(self):
        self.config = _config()
        self.obj = TrackedObject(
            self.config.model_for_camera(CAMERA),
            self.config.cameras[CAMERA],
            self.config.ui,
            {},
            {**_obj_data(200, 1000.0), "score_history": [0.9]},
        )

        self.processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        self.processor.config = self.config
        self.processor.frame_manager = MagicMock()
        self.processor.ptz_autotracker_thread = MagicMock()
        self.processor.dispatcher = MagicMock()
        self.processor.event_sender = MagicMock()
        self.processor.camera_states = {}
        self.processor.camera_states_lock = threading.Lock()
        self.processor.create_camera_state(CAMERA)

    def _end(self, saved: bool) -> dict:
        end = self.processor.camera_states[CAMERA].callbacks["end"][0]

        with (
            patch.object(self.processor, "should_save_snapshot", return_value=True),
            patch.object(self.processor, "should_retain_recording", return_value=False),
            patch.object(self.obj, "write_thumbnail_to_disk"),
            patch.object(self.obj, "write_snapshot_to_disk", return_value=saved),
        ):
            end(CAMERA, self.obj, "frame", 1010.0)

        return self.processor.event_sender.publish.call_args.args[0][4]

    def test_a_saved_snapshot_is_kept(self):
        data = self._end(saved=True)

        self.assertTrue(data["has_snapshot"])
        self.assertNotIn("snapshot_save_failed", data)

    def test_a_snapshot_that_failed_is_dropped_and_flagged(self):
        data = self._end(saved=False)

        self.assertFalse(data["has_snapshot"])
        self.assertTrue(data["snapshot_save_failed"])

    def _stored_has_snapshot(self, end_data: dict) -> bool:
        with (
            patch("frigate.events.maintainer.EventUpdateSubscriber"),
            patch("frigate.events.maintainer.EventEndPublisher"),
            patch.object(Event, "insert") as insert,
        ):
            processor = EventProcessor(self.config, MagicMock(), MagicMock())
            # an earlier update of this object, while it still wanted a snapshot
            processor.events_in_process[end_data["id"]] = {
                **end_data,
                "end_time": None,
                "has_snapshot": True,
            }
            processor.handle_object_detection(EventStateEnum.end, CAMERA, end_data)

        return insert.call_args.args[0][Event.has_snapshot]

    def test_the_event_keeps_an_earlier_snapshot_flag_by_default(self):
        # long running events are kept as saved even if the setting changes
        self.obj.obj_data["end_time"] = 1010.0
        self.obj.has_snapshot = False

        self.assertTrue(self._stored_has_snapshot(self.obj.to_dict()))

    def test_the_event_drops_the_flag_when_the_snapshot_failed(self):
        self.obj.obj_data["end_time"] = 1010.0
        self.obj.has_snapshot = False

        self.assertFalse(
            self._stored_has_snapshot(
                {**self.obj.to_dict(), "snapshot_save_failed": True}
            )
        )


class TestFaceRecognizersOffline(unittest.TestCase):
    """A face folder that is missing at startup must not stall recognition."""

    def _check(self, recognizer_class, embedder_name):
        module = "frigate.data_processing.common.face.recognizer"
        detector = MagicMock(is_ready=True)

        with (
            patch(f"{module}.{embedder_name}"),
            patch(f"{module}.FACE_DIR", OFFLINE_DIR),
        ):
            recognizer = recognizer_class(_config(), detector)
            recognizer.build()

            # the scan runs in a thread, which must still report a result
            deadline = time.monotonic() + 5

            while (
                recognizer.model_builder_queue.empty() and time.monotonic() < deadline
            ):
                time.sleep(0.01)

            recognizer.build()
            self.assertIsNone(recognizer.model_builder_queue)
            self.assertEqual(recognizer.mean_embs, {})

            # the next call scans again, so the faces load once the storage is back
            recognizer.build()
            self.assertIsNotNone(recognizer.model_builder_queue)

    def test_arcface_scans_again_after_a_failed_scan(self):
        self._check(ArcFaceRecognizer, "ArcfaceEmbedding")

    def test_facenet_scans_again_after_a_failed_scan(self):
        self._check(FaceNetRecognizer, "FaceNetEmbedding")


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


class TestMediaSyncMidOutage(unittest.TestCase):
    """The storage check at the start of a sync is not enough on its own."""

    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.db.bind([Recordings, RecordingsToDelete])
        self.db.create_tables([Recordings])
        Recordings.create(
            id="a",
            camera="cam",
            path=f"{OFFLINE_DIR}/a.mp4",
            start_time=1,
            end_time=2,
            duration=1,
        )

    def tearDown(self):
        self.db.close()

    def test_nothing_is_deleted_when_the_storage_goes_away_mid_sync(self):
        # the file is missing because the volume is gone, not because it was deleted
        with patch("frigate.util.media.recordings_available", return_value=False):
            result = sync_recordings(force=True)

        self.assertEqual(Recordings.select().count(), 1)
        self.assertTrue(result.aborted)
        self.assertEqual(result.error, RECORDINGS_UNAVAILABLE_MESSAGE)

    def test_missing_files_are_still_removed_while_the_storage_is_fine(self):
        with patch("frigate.util.media.recordings_available", return_value=True):
            result = sync_recordings(force=True)

        self.assertEqual(Recordings.select().count(), 0)
        self.assertEqual(result.orphans_deleted, 1)
