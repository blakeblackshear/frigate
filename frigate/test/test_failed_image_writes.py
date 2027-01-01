"""A failed image write must not end a thread that serves every camera."""

import logging
import os
import queue
import resource
import signal
import tempfile
import threading
import unittest
from collections import deque
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np

from frigate.comms.event_metadata_updater import EventMetadataTypeEnum
from frigate.config import FrigateConfig
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.events.maintainer import EventProcessor
from frigate.events.types import EventStateEnum
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.track.tracked_object import TrackedObject
from frigate.util.file import write_file

WIDTH = 320
HEIGHT = 240
OBJECT_ID = "1000.0-abcdef"


class TestFailedImageWrites(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clips_dir = folder.name
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

        # a file where a folder is expected, so writes below it always fail
        self.unwritable_dir = os.path.join(self.clips_dir, "file")
        open(self.unwritable_dir, "w").close()

    def _set_dirs(self, clips_dir: str, thumb_dir: str) -> None:
        for module in ("frigate.track.tracked_object", "frigate.camera.state"):
            for name, path in (("CLIPS_DIR", clips_dir), ("THUMB_DIR", thumb_dir)):
                dir_patch = patch(f"{module}.{name}", path)
                dir_patch.start()
                self.addCleanup(dir_patch.stop)

    def _make_processor(self) -> TrackedObjectProcessor:
        """Build a processor for two cameras without connecting to zmq."""
        processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        threading.Thread.__init__(processor, daemon=True)
        processor.config = FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "snapshots": {"enabled": True},
                "cameras": {
                    name: {
                        "ffmpeg": {
                            "inputs": [
                                {"path": f"rtsp://10.0.0.1/{name}", "roles": ["detect"]}
                            ]
                        },
                        "detect": {"width": WIDTH, "height": HEIGHT, "fps": 5},
                    }
                    for name in ("front", "back")
                },
            }
        )

        for name in (
            "dispatcher",
            "event_sender",
            "requestor",
            "detection_publisher",
            "ptz_autotracker_thread",
            "frame_manager",
            "camera_config_subscriber",
            "sub_label_subscriber",
            "event_end_subscriber",
        ):
            setattr(processor, name, MagicMock())

        self.metadata_updates: deque[tuple[str, tuple]] = deque()
        processor.camera_config_subscriber.check_for_updates.return_value = {}
        processor.sub_label_subscriber.check_for_update.side_effect = lambda timeout: (
            self.metadata_updates.popleft() if self.metadata_updates else None
        )
        processor.event_end_subscriber.check_for_update.return_value = None
        processor.frame_manager.get.return_value = np.full(
            (HEIGHT * 3 // 2, WIDTH), 128, np.uint8
        )
        processor.tracked_objects_queue = queue.Queue()
        processor.stop_event = threading.Event()
        processor.camera_states = {}
        processor.camera_states_lock = threading.Lock()
        processor.camera_activity = {}
        processor.last_motion_detected = {}
        processor.ongoing_manual_events = {}

        for camera in processor.config.cameras:
            processor.create_camera_state(camera)

        return processor

    def _track_object(self, processor: TrackedObjectProcessor) -> None:
        state = processor.camera_states["front"]
        obj = TrackedObject(
            state.model,
            state.camera_config,
            processor.config.ui,
            state.frame_cache,
            {
                "id": OBJECT_ID,
                "label": "person",
                "frame_time": 1000.0,
                "start_time": 1000.0,
                "score": 0.9,
                "score_history": [0.9],
                "box": (100, 60, 160, 200),
                "area": 8400,
                "ratio": 0.43,
                "region": (0, 0, WIDTH, HEIGHT),
                "centroid": (130, 130),
                "position_changes": 1,
                "motionless_count": 0,
                "attributes": [],
            },
        )
        obj.false_positive = False
        obj.thumbnail_data = {
            "frame_time": 1000.0,
            "box": (100, 60, 160, 200),
            "area": 8400,
            "region": (0, 0, WIDTH, HEIGHT),
            "score": 0.9,
            "attributes": [],
            "current_estimated_speed": 0,
        }
        state.frame_cache[1000.0] = {
            "frame": np.full((HEIGHT * 3 // 2, WIDTH), 128, np.uint8),
            "object_id": OBJECT_ID,
        }
        state.tracked_objects[OBJECT_ID] = obj

    def _run(self, processor: TrackedObjectProcessor, *cameras: str) -> None:
        """Process a frame without objects from each camera on the real loop."""
        done = threading.Event()
        processed: list[str] = []

        def publish(message: tuple, _: str) -> None:
            if isinstance(message[1], str):
                processed.append(message[0])

                if len(processed) == len(cameras):
                    done.set()

        processor.detection_publisher.publish.side_effect = publish

        for camera in cameras:
            processor.tracked_objects_queue.put((camera, "f", 1001.0, {}, [], []))

        # a dead thread otherwise prints its traceback into the test output
        with patch.object(threading, "excepthook"):
            processor.start()
            finished = done.wait(5)
            processor.stop_event.set()
            # wakes the loop, which waits a second for the next frame
            processor.tracked_objects_queue.put(("", "", 0, {}, [], []))
            processor.join(5)

        self.assertTrue(finished, f"only processed {processed}")

    def _published_event(self, processor: TrackedObjectProcessor) -> dict[str, Any]:
        processor.event_sender.publish.assert_called_once()
        return processor.event_sender.publish.call_args.args[0][4]

    def test_images_of_an_ended_object(self) -> None:
        for name, clips_dir, thumb_dir, has_snapshot in (
            ("both written", self.clips_dir, self.clips_dir, True),
            ("thumbnail fails", self.clips_dir, self.unwritable_dir, True),
            ("snapshot fails", self.unwritable_dir, self.clips_dir, False),
            ("both fail", self.unwritable_dir, self.unwritable_dir, False),
        ):
            with self.subTest(name):
                self._set_dirs(clips_dir, thumb_dir)
                snapshot = os.path.join(clips_dir, f"front-{OBJECT_ID}-clean.webp")
                thumbnail = os.path.join(thumb_dir, "front", f"{OBJECT_ID}.webp")
                processor = self._make_processor()
                self._track_object(processor)

                self._run(processor, "front", "back")

                self.assertEqual(
                    self._published_event(processor)["has_snapshot"], has_snapshot
                )
                self.assertEqual(os.path.exists(snapshot), has_snapshot)
                self.assertEqual(os.path.exists(thumbnail), thumb_dir == self.clips_dir)

                for path in (snapshot, thumbnail):
                    if os.path.exists(path):
                        os.remove(path)

    def test_no_snapshot_is_reported_when_its_frame_is_gone(self) -> None:
        self._set_dirs(self.clips_dir, self.clips_dir)
        processor = self._make_processor()
        self._track_object(processor)
        processor.camera_states["front"].frame_cache.clear()

        self._run(processor, "front")

        self.assertFalse(self._published_event(processor)["has_snapshot"])

    def test_images_of_a_manual_event(self) -> None:
        for name, clips_dir, thumb_dir, has_snapshot in (
            ("both written", self.clips_dir, self.clips_dir, True),
            ("thumbnail fails", self.clips_dir, self.unwritable_dir, True),
            ("snapshot fails", self.unwritable_dir, self.clips_dir, False),
        ):
            with self.subTest(name):
                self._set_dirs(clips_dir, thumb_dir)
                processor = self._make_processor()
                self.metadata_updates.append(
                    (
                        EventMetadataTypeEnum.manual_event_create.value,
                        (
                            1000.0,
                            "front",
                            "doorbell",
                            "manual",
                            True,
                            0.9,
                            None,
                            10,
                            "api",
                            {},
                            None,
                            None,
                        ),
                    )
                )

                self._run(processor, "back")

                self.assertEqual(
                    self._published_event(processor)["has_snapshot"], has_snapshot
                )

    def test_image_of_a_dedicated_lpr_event(self) -> None:
        self._set_dirs(self.unwritable_dir, self.unwritable_dir)
        processor = self._make_processor()
        # a 1x1 png
        image = (
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
            "hgGAWjR9awAAAABJRU5ErkJggg=="
        )
        self.metadata_updates.append(
            (EventMetadataTypeEnum.save_lpr_snapshot.value, (image, "lpr", "front"))
        )

        self._run(processor, "back")


class TestWriteFile(unittest.TestCase):
    def test_partial_writes_are_not_kept(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "image.webp")
            self.assertTrue(write_file(path, b"old"))

            # the first bytes are written before the disk is full
            limit = resource.getrlimit(resource.RLIMIT_FSIZE)
            handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (50, limit[1]))

            try:
                with self.assertLogs("frigate.util.file", "ERROR"):
                    written = write_file(path, b"x" * 100)
            finally:
                resource.setrlimit(resource.RLIMIT_FSIZE, limit)
                signal.signal(signal.SIGXFSZ, handler)

            self.assertFalse(written)
            self.assertEqual(os.listdir(folder), ["image.webp"])

            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"old")


class TestSnapshotFlag(unittest.TestCase):
    """An event only keeps its snapshot flag until its object ends."""

    def _stored_has_snapshot(self, event_type: EventStateEnum) -> bool:
        """Save an event whose snapshot flag went from True to False."""
        event_data: dict[str, Any] = {
            "id": OBJECT_ID,
            "label": "person",
            "start_time": 1000.0,
            "end_time": 1001.0 if event_type == EventStateEnum.end else None,
            "has_clip": True,
            "has_snapshot": False,
            "snapshot": None,
            "entered_zones": [],
            "top_score": 0.9,
            "average_estimated_speed": 0,
            "velocity_angle": 0,
            "recognized_license_plate": None,
            "path_data": [],
            "max_severity": "alert",
        }
        processor = EventProcessor.__new__(EventProcessor)
        processor.config = MagicMock()
        processor.config.cameras = {
            "front": SimpleNamespace(
                detect=SimpleNamespace(width=WIDTH, height=HEIGHT),
            )
        }
        processor.config.classification.custom = {}
        processor.event_end_publisher = MagicMock()
        processor.events_in_process = {
            OBJECT_ID: {
                **event_data,
                "end_time": None,
                "has_snapshot": True,
                "top_score": 0.8,
            }
        }

        with patch("frigate.events.maintainer.Event") as event:
            processor.handle_object_detection(event_type, "front", event_data)
            return event.insert.call_args.args[0][event.has_snapshot]

    def test_flag_is_kept_while_the_object_is_tracked(self) -> None:
        self.assertTrue(self._stored_has_snapshot(EventStateEnum.update))

    def test_end_decides_whether_there_is_a_snapshot(self) -> None:
        self.assertFalse(self._stored_has_snapshot(EventStateEnum.end))


class TestMissingThumbnail(unittest.TestCase):
    """Events without a thumbnail can't end the embeddings thread."""

    def test_embedding_is_skipped(self) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=True)
        )
        maintainer.embeddings = MagicMock()

        maintainer._embed_thumbnail(OBJECT_ID, None)
        maintainer.embeddings.embed_thumbnail.assert_not_called()


if __name__ == "__main__":
    unittest.main()
