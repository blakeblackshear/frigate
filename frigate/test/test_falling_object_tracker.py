"""Tests for falling object tracker progress, snapshots, and event clips."""

import queue
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from frigate.config.camera.camera import CameraConfig, CameraTypeEnum
from frigate.falling.detector import (
    FallingObjectUpdate,
    FallingTrack,
    FallingTrackPoint,
)
from frigate.falling.event import (
    falling_object_has_clip,
    should_save_falling_object_snapshot,
)
from frigate.video import falling as falling_video
from frigate.video.falling import FallingObjectTracker

WIDTH = 320
HEIGHT = 180


def make_i420() -> np.ndarray:
    """Return a minimal planar YUV frame."""
    frame = np.full((HEIGHT * 3 // 2, WIDTH), 128, dtype=np.uint8)
    return frame


def make_config(
    *,
    analysis_enabled: bool = True,
    with_areas: bool = True,
    record_enabled: bool = False,
    snapshots_enabled: bool = True,
    snapshots_quality: int = 60,
    required_zones: list[str] | None = None,
    motion_days: float = 0,
    continuous_days: float = 0,
    alerts_enabled: bool = True,
) -> CameraConfig:
    """Build a minimal falling object camera config for tracker tests."""
    return CameraConfig(
        name="sky",
        type=CameraTypeEnum.falling_object,
        ffmpeg={
            "inputs": [{"path": "rtsp://example.invalid/stream", "roles": ["detect"]}]
        },
        detect={"width": WIDTH, "height": HEIGHT, "fps": 15},
        falling_object={
            "enabled": analysis_enabled,
            "areas": (
                {"building": {"coordinates": "0,0,1,0,1,1,0,1"}} if with_areas else {}
            ),
        },
        record={
            "enabled": record_enabled,
            "motion": {"days": motion_days},
            "continuous": {"days": continuous_days},
        },
        snapshots={
            "enabled": snapshots_enabled,
            "quality": snapshots_quality,
            "required_zones": required_zones or [],
        },
        review={"alerts": {"enabled": alerts_enabled}},
    )


def make_track(event_id: str = "event-1") -> dict:
    return {
        "id": event_id,
        "area_name": "building",
        "last_box": [0.4, 0.4, 0.6, 0.6],
        "last_area": 120,
        "floor": None,
        "start_time": 1.0,
        "last_time": 1.2,
        "points": [[0.4, 0.4, 1.0], [0.6, 0.6, 1.2]],
    }


class _FakeValue:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value


def make_metrics(frame_queue: queue.Queue) -> SimpleNamespace:
    return SimpleNamespace(
        frame_queue=frame_queue,
        detection_frame=_FakeValue(),
        process_fps=_FakeValue(),
        detection_fps=_FakeValue(),
    )


class TestFallingObjectTrackerKeepalive(unittest.TestCase):
    def run_tracker(
        self, config: CameraConfig
    ) -> tuple[list[dict], threading.Thread, queue.Queue]:
        """Run the tracker over two frames, then stop it."""
        frame_queue: queue.Queue = queue.Queue()
        falling_queue: queue.Queue = queue.Queue()
        stop_event = threading.Event()
        metrics = make_metrics(frame_queue)
        tracker = FallingObjectTracker(config, metrics, falling_queue, stop_event, None)

        frame_manager = MagicMock()
        frame_manager.get.return_value = make_i420()
        subscriber = MagicMock()
        subscriber.check_for_updates.return_value = {}

        frame_queue.put(("frame-0", 1.0))
        frame_queue.put(("frame-1", 1.2))

        with (
            patch.object(tracker, "pre_run_setup"),
            patch(
                "frigate.video.falling.SharedMemoryFrameManager",
                return_value=frame_manager,
            ),
            patch(
                "frigate.video.falling.CameraConfigUpdateSubscriber",
                return_value=subscriber,
            ),
        ):
            thread = threading.Thread(target=tracker.run, daemon=True)
            thread.start()

            deadline = time.time() + 3
            while time.time() < deadline and falling_queue.qsize() < 2:
                time.sleep(0.01)
            stop_event.set()
            thread.join(timeout=3)

        messages: list[dict] = []
        while not falling_queue.empty():
            messages.append(falling_queue.get_nowait())
        return messages, thread, frame_queue

    def test_state_keepalive_when_analysis_is_disabled(self) -> None:
        messages, thread, _ = self.run_tracker(make_config(analysis_enabled=False))

        self.assertFalse(thread.is_alive())
        states = [message for message in messages if message["kind"] == "state"]
        self.assertEqual([state["frame_time"] for state in states], [1.0, 1.2])
        self.assertTrue(all(state["active_count"] == 0 for state in states))
        self.assertEqual(
            [message for message in messages if message["kind"] != "state"], []
        )

    def test_state_keepalive_when_no_areas_are_configured(self) -> None:
        messages, thread, _ = self.run_tracker(make_config(with_areas=False))

        self.assertFalse(thread.is_alive())
        states = [message for message in messages if message["kind"] == "state"]
        self.assertEqual([state["frame_time"] for state in states], [1.0, 1.2])
        self.assertTrue(all(state["active_count"] == 0 for state in states))

    def test_subscribes_to_review_updates_for_clip_decisions(self) -> None:
        config = make_config(analysis_enabled=False)
        frame_queue: queue.Queue = queue.Queue()
        falling_queue: queue.Queue = queue.Queue()
        stop_event = threading.Event()
        tracker = FallingObjectTracker(
            config, make_metrics(frame_queue), falling_queue, stop_event, None
        )
        frame_queue.put(("frame-0", 1.0))
        frame_manager = MagicMock()
        frame_manager.get.return_value = make_i420()
        subscriber = MagicMock()
        subscriber.check_for_updates.return_value = {}

        with (
            patch.object(tracker, "pre_run_setup"),
            patch(
                "frigate.video.falling.SharedMemoryFrameManager",
                return_value=frame_manager,
            ),
            patch(
                "frigate.video.falling.CameraConfigUpdateSubscriber",
                return_value=subscriber,
            ) as subscriber_factory,
        ):
            thread = threading.Thread(target=tracker.run, daemon=True)
            thread.start()
            deadline = time.time() + 3
            while time.time() < deadline and not subscriber.check_for_updates.called:
                time.sleep(0.01)
            stop_event.set()
            thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        topics = {topic.name for topic in subscriber_factory.call_args.args[2]}
        self.assertEqual(
            topics,
            {"enabled", "falling_object", "record", "review", "snapshots"},
        )

    def test_reload_ends_confirmed_tracks_before_replacing_detector(self) -> None:
        config = make_config(analysis_enabled=False)
        frame_queue: queue.Queue = queue.Queue()
        falling_queue: queue.Queue = queue.Queue()
        stop_event = threading.Event()
        tracker = FallingObjectTracker(
            config, make_metrics(frame_queue), falling_queue, stop_event, None
        )
        frame_queue.put(("frame-0", 1.0))
        frame_queue.put(("frame-1", 1.2))

        confirmed = FallingTrack(
            id="confirmed-1",
            points=[
                FallingTrackPoint(
                    x=0.5,
                    y=0.5,
                    time=0.8,
                    box=(0.45, 0.45, 0.55, 0.55),
                    area=20,
                ),
                FallingTrackPoint(
                    x=0.6,
                    y=0.6,
                    time=0.9,
                    box=(0.55, 0.55, 0.65, 0.65),
                    area=20,
                ),
            ],
            confirmed=True,
            area_name="building",
            last_box=(0.55, 0.55, 0.65, 0.65),
            last_area=20,
        )
        candidate = FallingTrack(
            id="candidate-1",
            points=[
                FallingTrackPoint(
                    x=0.2,
                    y=0.2,
                    time=0.9,
                    box=(0.15, 0.15, 0.25, 0.25),
                    area=20,
                )
            ],
            area_name="building",
        )
        old_detector = MagicMock()
        old_detector.enabled = True
        old_detector._tracks = [confirmed, candidate]
        old_detector.update.return_value = FallingObjectUpdate()
        new_detector = MagicMock()
        new_detector.enabled = True
        new_detector._tracks = []
        new_detector.update.return_value = FallingObjectUpdate()

        calls = 0

        def check_for_updates():
            nonlocal calls
            calls += 1
            if calls == 2:
                stop_event.set()
                return {"falling_object": ["sky"]}
            return {}

        subscriber = MagicMock()
        subscriber.check_for_updates.side_effect = check_for_updates
        frame_manager = MagicMock()
        frame_manager.get.return_value = make_i420()

        with (
            patch.object(tracker, "pre_run_setup"),
            patch(
                "frigate.video.falling.SharedMemoryFrameManager",
                return_value=frame_manager,
            ),
            patch(
                "frigate.video.falling.CameraConfigUpdateSubscriber",
                return_value=subscriber,
            ),
            patch(
                "frigate.video.falling.FallingObjectDetector",
                side_effect=[old_detector, new_detector],
            ) as detector_factory,
        ):
            thread = threading.Thread(target=tracker.run, daemon=True)
            thread.start()
            thread.join(timeout=3)

        messages: list[dict] = []
        while not falling_queue.empty():
            messages.append(falling_queue.get_nowait())

        self.assertEqual(detector_factory.call_count, 2)
        ends = [message for message in messages if message["kind"] == "end"]
        self.assertEqual([end["track"]["id"] for end in ends], ["confirmed-1"])
        self.assertEqual(ends[0]["track"]["last_time"], 0.9)


class TestFallingObjectSnapshotConfig(unittest.TestCase):
    def make_tracker(self, config: CameraConfig) -> FallingObjectTracker:
        tracker = FallingObjectTracker.__new__(FallingObjectTracker)
        tracker.config = config
        return tracker

    def test_snapshot_disabled_still_writes_thumbnail_for_clip_record(self) -> None:
        tracker = self.make_tracker(
            make_config(record_enabled=True, snapshots_enabled=False)
        )
        with (
            TemporaryDirectory() as temp_dir,
            patch.object(falling_video, "CLIPS_DIR", temp_dir),
            patch.object(falling_video, "THUMB_DIR", temp_dir),
            patch.object(falling_video, "write_image", return_value=True) as writer,
            patch.object(
                falling_video, "get_snapshot_bytes", return_value=(b"thumb", None)
            ),
        ):
            has_snapshot = tracker._save_event_images(
                make_i420(), "event-1", make_track(), has_clip=True
            )

            self.assertFalse(has_snapshot)
            writer.assert_not_called()
            self.assertTrue(Path(temp_dir, "sky", "event-1.webp").exists())

    def test_snapshot_disabled_and_no_clip_writes_nothing(self) -> None:
        tracker = self.make_tracker(make_config(snapshots_enabled=False))
        with (
            patch.object(falling_video, "write_image", return_value=True) as writer,
            patch.object(
                falling_video, "get_snapshot_bytes", return_value=(b"thumb", None)
            ) as thumb_writer,
        ):
            has_snapshot = tracker._save_event_images(
                make_i420(), "event-1", make_track(), has_clip=False
            )

        self.assertFalse(has_snapshot)
        writer.assert_not_called()
        thumb_writer.assert_not_called()

    def test_snapshot_quality_comes_from_the_camera_config(self) -> None:
        tracker = self.make_tracker(
            make_config(snapshots_enabled=True, snapshots_quality=37)
        )
        with (
            TemporaryDirectory() as temp_dir,
            patch.object(falling_video, "CLIPS_DIR", temp_dir),
            patch.object(falling_video, "THUMB_DIR", temp_dir),
            patch.object(falling_video, "write_image", return_value=True) as writer,
            patch.object(
                falling_video, "get_snapshot_bytes", return_value=(b"thumb", None)
            ),
        ):
            has_snapshot = tracker._save_event_images(
                make_i420(), "event-1", make_track(), has_clip=False
            )

        self.assertTrue(has_snapshot)
        quality = writer.call_args.args[2][1]
        self.assertEqual(quality, 37)

    def test_required_zones_must_match_the_track_area(self) -> None:
        tracker = self.make_tracker(
            make_config(snapshots_enabled=True, required_zones=["other"])
        )
        with (
            patch.object(falling_video, "write_image", return_value=True) as writer,
            patch.object(
                falling_video, "get_snapshot_bytes", return_value=(b"thumb", None)
            ) as thumb_writer,
        ):
            has_snapshot = tracker._save_event_images(
                make_i420(), "event-1", make_track(), has_clip=False
            )

        self.assertFalse(has_snapshot)
        writer.assert_not_called()
        thumb_writer.assert_not_called()

    def test_failed_snapshot_write_is_not_reported_as_saved(self) -> None:
        tracker = self.make_tracker(make_config(snapshots_enabled=True))
        with (
            patch.object(falling_video, "CLIPS_DIR", "/tmp"),
            patch.object(falling_video, "THUMB_DIR", "/tmp"),
            patch.object(falling_video, "write_image", return_value=False),
            patch.object(
                falling_video, "get_snapshot_bytes", return_value=(b"thumb", None)
            ),
        ):
            has_snapshot = tracker._save_event_images(
                make_i420(), "event-1", make_track(), has_clip=False
            )

        self.assertFalse(has_snapshot)


class TestFallingObjectEventHelpers(unittest.TestCase):
    def test_has_clip_follows_record_and_retention_paths(self) -> None:
        self.assertFalse(falling_object_has_clip(make_config(record_enabled=False)))
        self.assertTrue(falling_object_has_clip(make_config(record_enabled=True)))
        self.assertFalse(
            falling_object_has_clip(
                make_config(record_enabled=True, alerts_enabled=False)
            )
        )
        self.assertTrue(
            falling_object_has_clip(
                make_config(
                    record_enabled=True,
                    alerts_enabled=False,
                    motion_days=1,
                )
            )
        )
        self.assertTrue(
            falling_object_has_clip(
                make_config(
                    record_enabled=True,
                    alerts_enabled=False,
                    continuous_days=1,
                )
            )
        )

    def test_snapshot_eligibility_matches_config(self) -> None:
        config = make_config(snapshots_enabled=False)
        self.assertFalse(should_save_falling_object_snapshot(config, "building"))
        config = make_config(snapshots_enabled=True)
        self.assertTrue(should_save_falling_object_snapshot(config, "building"))
        config = make_config(snapshots_enabled=True, required_zones=["other"])
        self.assertFalse(should_save_falling_object_snapshot(config, "building"))
        self.assertTrue(should_save_falling_object_snapshot(config, "other"))


if __name__ == "__main__":
    unittest.main()
