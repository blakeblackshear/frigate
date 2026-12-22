"""Tests for the dedicated falling object detector and configuration."""

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import numpy as np
from pydantic import ValidationError

from frigate.config.camera.camera import CameraConfig, CameraTypeEnum
from frigate.config.camera.falling_object import (
    FallingObjectConfig,
    parse_coordinates,
)
from frigate.config.camera.motion import MotionConfig
from frigate.config.config import FrigateConfig, verify_falling_object_config
from frigate.config.profile_manager import ProfileManager
from frigate.falling.detector import (
    FallingObjectDetector,
    FallingTrack,
    FallingTrackPoint,
)
from frigate.falling.processor import FallingObjectProcessor

WIDTH = 320
HEIGHT = 180


def make_i420(gray: np.ndarray) -> np.ndarray:
    """Create a minimal planar YUV frame from a gray image."""
    height, width = gray.shape
    frame = np.full((height * 3 // 2, width), 128, dtype=np.uint8)
    frame[:height] = gray
    return frame


def make_background() -> np.ndarray:
    """Return a static, slightly textured background."""
    return np.tile(np.linspace(90, 150, WIDTH, dtype=np.uint8), (HEIGHT, 1))


def add_object(frame: np.ndarray, position: tuple[float, float]) -> np.ndarray:
    """Draw a small dark object at a normalized position."""
    image = frame.copy()
    x = round(position[0] * WIDTH)
    y = round(position[1] * HEIGHT)
    image[y - 3 : y + 4, x - 3 : x + 4] = 15
    return image


def make_config() -> FallingObjectConfig:
    """Build a config with two optional floors for tests."""
    return FallingObjectConfig(
        areas={
            "building": {
                "coordinates": "0,0,1,0,1,1,0,1",
                "floors": [
                    {
                        "number": 12,
                        "coordinates": "0.1,0.05,0.9,0.05,0.9,0.25,0.1,0.25",
                    },
                    {
                        "number": 6,
                        "coordinates": "0.1,0.4,0.9,0.4,0.9,0.65,0.1,0.65",
                    },
                ],
            }
        }
    )


class TestFallingObjectDetector(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.detector = FallingObjectDetector(self.config, (HEIGHT, WIDTH))
        self.background = make_background()
        self.time = 0.0

    def update(self, position=None):
        image = self.background
        if position is not None:
            image = add_object(image, position)
        self.time += 1 / 15
        return self.detector.update(make_i420(image), self.time)

    def warm_background(self):
        for _ in range(30):
            self.update()

    def test_requires_areas_to_be_enabled(self):
        detector = FallingObjectDetector(FallingObjectConfig(), (HEIGHT, WIDTH))
        self.assertFalse(detector.enabled)
        result = detector.update(make_i420(self.background), 1.0)
        self.assertEqual(result.confirmed, [])

    def test_confirms_accelerating_trajectory_and_establishes_floor(self):
        self.warm_background()
        confirmed = []
        for index in range(20):
            progress = (index + 1) / 20
            position = (
                0.25 + 0.35 * progress,
                0.12 + 0.66 * progress**2,
            )
            confirmed.extend(self.update(position).confirmed)

        self.assertEqual(confirmed, [])

        for _ in range(15):
            confirmed.extend(self.update().confirmed)

        self.assertEqual(len(confirmed), 1)
        track = confirmed[0]
        self.assertEqual(track["area_name"], "building")
        self.assertEqual(track["floor"], 12)
        self.assertEqual(len(track["points"]), 20)
        self.assertLess(track["start_time"], track["last_time"])

    def test_single_frame_flash_does_not_confirm(self):
        self.warm_background()
        self.update((0.5, 0.5))
        confirmed = []
        for _ in range(20):
            confirmed.extend(self.update().confirmed)
        self.assertEqual(confirmed, [])

    def test_large_scene_change_resets_track(self):
        self.warm_background()
        for index in range(10):
            self.update((0.3, 0.3 + index * 0.02))
        changed = self.background.copy()
        changed[:, : WIDTH // 2] = 240
        result = self.detector.update(make_i420(changed), self.time + 1 / 15)
        self.assertTrue(result.scene_reset)
        self.assertEqual(result.confirmed, [])

    def test_scene_reset_does_not_confirm_expired_track(self):
        self.warm_background()
        for index in range(20):
            progress = (index + 1) / 20
            self.update((0.25 + 0.35 * progress, 0.12 + 0.66 * progress**2))

        changed = self.background.copy()
        changed[:, : WIDTH // 2] = 240
        # The frame gap expires the candidate and the scene change happens on
        # the same frame. The track meets the confirmation gates, but must not
        # be reported as an event from a scene reset frame.
        result = self.detector.update(make_i420(changed), self.time + 1.0)

        self.assertTrue(result.scene_reset)
        self.assertEqual(result.confirmed, [])
        self.assertEqual(result.ended, [])
        self.assertEqual(result.tracks, [])

    def test_scene_reset_ends_confirmed_active_track(self):
        self.warm_background()
        self.detector._tracks.append(
            FallingTrack(
                id="confirmed-1",
                points=[
                    FallingTrackPoint(
                        x=0.5,
                        y=0.5,
                        time=self.time,
                        box=(0.45, 0.45, 0.55, 0.55),
                        area=20,
                    )
                ],
                confirmed=True,
                area_name="building",
                last_box=(0.45, 0.45, 0.55, 0.55),
                last_area=20,
            )
        )
        changed = self.background.copy()
        changed[:, : WIDTH // 2] = 240
        result = self.detector.update(make_i420(changed), self.time + 1 / 15)

        self.assertTrue(result.scene_reset)
        self.assertEqual(result.confirmed, [])
        self.assertEqual([track["id"] for track in result.ended], ["confirmed-1"])
        self.assertEqual(result.tracks, [])

    def test_oversized_change_is_ignored(self):
        config = make_config()
        config.motion.max_area = 20
        detector = FallingObjectDetector(config, (HEIGHT, WIDTH))
        for index in range(10):
            frame = self.background.copy()
            frame[50 + index : 80 + index, 100:130] = 5
            result = detector.update(make_i420(frame), index / 15)
            self.assertEqual(result.confirmed, [])
        self.assertEqual(result.tracks, [])


class TestFallingObjectConfiguration(unittest.TestCase):
    def test_camera_type_is_available(self):
        camera = CameraConfig(
            name="sky",
            type=CameraTypeEnum.falling_object,
            ffmpeg={
                "inputs": [
                    {"path": "rtsp://example.invalid/stream", "roles": ["detect"]}
                ]
            },
            detect={"width": 1920, "height": 1080, "fps": 15},
            falling_object={
                "areas": {"building": {"coordinates": "0.1,0.1,0.9,0.1,0.9,0.9"}}
            },
        )
        self.assertEqual(camera.type, CameraTypeEnum.falling_object)
        self.assertEqual(camera.detect.fps, 15)

    def test_floor_configuration_is_validated(self):
        config = make_config()
        self.assertEqual(config.areas["building"].floors[0].number, 12)
        self.assertIsNone(config.areas["building"].friendly_name)

    def test_coordinates_need_three_pairs(self):
        with self.assertRaises(ValidationError):
            FallingObjectConfig(areas={"building": {"coordinates": "0.1,0.1,0.2"}})

    def test_coordinates_accept_normalized_and_legacy_absolute_values(self):
        points = parse_coordinates("0.25,0.5,0.75,0.5,0.75,0.75", (1080, 1920))
        self.assertEqual(points[0], (0.25, 0.5))

        legacy = parse_coordinates("192,216,384,216,384,432", (1080, 1920))
        self.assertAlmostEqual(legacy[0][0], 0.1, places=2)
        self.assertAlmostEqual(legacy[0][1], 0.2, places=2)

    def test_verify_logs_missing_record_and_areas(self):
        camera = CameraConfig(
            name="sky",
            type=CameraTypeEnum.falling_object,
            ffmpeg={
                "inputs": [
                    {"path": "rtsp://example.invalid/stream", "roles": ["detect"]}
                ]
            },
            record={"enabled": False},
        )
        with self.assertLogs("frigate.config.config", level="WARNING") as logs:
            verify_falling_object_config(camera)
        self.assertTrue(any("recording is disabled" in line for line in logs.output))
        self.assertTrue(any("no detection areas" in line for line in logs.output))

    def test_constraints_are_reenforced_after_runtime_overrides(self) -> None:
        camera = make_falling_camera(record_enabled=True)
        camera.detect.enabled = True
        camera.motion = MotionConfig(enabled=True)
        camera.objects.track = ["person"]
        camera.objects.genai.enabled = True
        camera.review.genai.enabled = True
        camera.face_recognition.enabled = True
        camera.lpr.enabled = True
        camera.onvif.autotracking.enabled = True

        camera.enforce_falling_object_constraints()

        self.assertFalse(camera.detect.enabled)
        self.assertFalse(camera.motion.enabled)
        self.assertEqual(camera.objects.track, [])
        self.assertFalse(camera.objects.genai.enabled)
        self.assertFalse(camera.review.genai.enabled)
        self.assertFalse(camera.face_recognition.enabled)
        self.assertFalse(camera.lpr.enabled)
        self.assertFalse(camera.onvif.autotracking.enabled)
        self.assertFalse(camera.objects.genai.enabled_in_config)
        self.assertFalse(camera.review.genai.enabled_in_config)

    @patch.object(ProfileManager, "_persist_active_profile")
    def test_active_profile_cannot_reenable_constraints_after_config_swap(
        self, _persist
    ) -> None:
        data = {
            "mqtt": {"host": "mqtt"},
            "profiles": {"armed": {"friendly_name": "Armed"}},
            "cameras": {
                "sky": {
                    "type": "falling_object",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://example.invalid/stream",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "falling_object": {
                        "areas": {"building": {"coordinates": "0,0,1,0,1,1,0,1"}}
                    },
                    "record": {"enabled": True},
                    "review": {"alerts": {"enabled": True}},
                    "profiles": {
                        "armed": {
                            "detect": {"enabled": True},
                            "motion": {"enabled": True},
                            "objects": {
                                "track": ["person"],
                                "genai": {"enabled": True},
                            },
                            "review": {"genai": {"enabled": True}},
                            "face_recognition": {"enabled": True},
                            "lpr": {"enabled": True},
                        }
                    },
                }
            },
        }

        manager = ProfileManager(FrigateConfig(**data), MagicMock())
        self.assertIsNone(manager.activate_profile("armed"))
        # A config/set swap re-applies the active profile in update_config.
        manager.update_config(FrigateConfig(**data))
        camera = manager.config.cameras["sky"]

        self.assertFalse(camera.detect.enabled)
        self.assertFalse(camera.motion.enabled)
        self.assertEqual(camera.objects.track, [])
        self.assertFalse(camera.objects.genai.enabled)
        self.assertFalse(camera.review.genai.enabled)
        self.assertFalse(camera.face_recognition.enabled)
        self.assertFalse(camera.lpr.enabled)


class TestFallingObjectDebugDisplay(unittest.TestCase):
    def make_processor(
        self, confirmed_at: float
    ) -> tuple[FallingObjectProcessor, Mock, Mock]:
        processor = FallingObjectProcessor.__new__(FallingObjectProcessor)
        processor.recent_debug_tracks = {
            "sky": ({"id": "track-1", "confirmed": True}, confirmed_at)
        }
        processor.tracked_object_processor = Mock()
        processor.detection_publisher = Mock()
        return (
            processor,
            processor.tracked_object_processor,
            processor.detection_publisher,
        )

    def test_only_recent_confirmed_track_is_drawn(self):
        processor, state_processor, publisher = self.make_processor(confirmed_at=100.0)
        with patch("frigate.falling.processor.time.monotonic", return_value=105.0):
            processor._update_live_state("sky", "frame-1", 1.0)

        args = state_processor.set_falling_object_tracks.call_args.args
        self.assertEqual(args[0], "sky")
        self.assertEqual([track["id"] for track in args[3]], ["track-1"])
        publisher.publish.assert_called_once()

    def test_confirmed_track_expires_from_debug_display(self):
        processor, state_processor, _ = self.make_processor(confirmed_at=100.0)
        with patch("frigate.falling.processor.time.monotonic", return_value=111.0):
            processor._update_live_state("sky", "frame-1", 1.0)

        args = state_processor.set_falling_object_tracks.call_args.args
        self.assertEqual(args[3], [])
        self.assertNotIn("sky", processor.recent_debug_tracks)


class TestFallingObjectSnapshotMetadata(unittest.TestCase):
    def test_event_metadata_has_standard_snapshot_box(self):
        processor = FallingObjectProcessor.__new__(FallingObjectProcessor)
        processor.config = SimpleNamespace(
            cameras={"sky": SimpleNamespace(falling_object=make_config())}
        )
        track = {
            "area_name": "building",
            "last_box": [0.1, 0.2, 0.16, 0.3],
            "last_area": 120,
            "floor": 6,
            "points": [(0.1, 0.2, 1.0), (0.16, 0.3, 2.0)],
        }

        metadata = processor._event_metadata(track, "sky")

        self.assertEqual(metadata["box"][:2], [0.1, 0.2])
        self.assertAlmostEqual(metadata["box"][2], 0.06, places=5)
        self.assertAlmostEqual(metadata["box"][3], 0.1, places=5)
        self.assertEqual(metadata["region"], [0.0, 0.0, 1.0, 1.0])
        self.assertEqual(metadata["area"], 120)
        self.assertAlmostEqual(metadata["ratio"], 0.6, places=2)
        self.assertEqual(len(metadata["path_data"]), 2)
        self.assertEqual(metadata["falling_object"]["floor"], 6)


def make_falling_camera(
    *,
    record_enabled: bool = False,
    snapshots_enabled: bool = False,
    alerts_enabled: bool = True,
) -> CameraConfig:
    """Build a minimal falling object camera config for lifecycle tests."""
    return CameraConfig(
        name="sky",
        type=CameraTypeEnum.falling_object,
        ffmpeg={
            "inputs": [{"path": "rtsp://example.invalid/stream", "roles": ["detect"]}]
        },
        detect={"width": WIDTH, "height": HEIGHT, "fps": 15},
        falling_object={"areas": {"building": {"coordinates": "0,0,1,0,1,1,0,1"}}},
        record={"enabled": record_enabled},
        snapshots={"enabled": snapshots_enabled},
        review={"alerts": {"enabled": alerts_enabled}},
    )


class TestFallingObjectProcessorLifecycle(unittest.TestCase):
    def make_processor(self, camera_config: CameraConfig | None = None):
        processor = FallingObjectProcessor.__new__(FallingObjectProcessor)
        processor.config = SimpleNamespace(
            cameras={"sky": camera_config} if camera_config is not None else {}
        )
        processor.camera_configs = (
            {"sky": camera_config} if camera_config is not None else {}
        )
        processor.tracks_in_process = {}
        processor.event_cameras = {}
        processor.recent_debug_tracks = {}
        processor.event_publisher = Mock()
        processor.detection_publisher = Mock()
        processor.tracked_object_processor = Mock()
        return processor

    def make_track(self, event_id: str = "event-1") -> dict:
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

    def test_init_subscribes_to_camera_lifecycle_and_record_updates(self) -> None:
        with (
            patch("frigate.falling.processor.EventUpdatePublisher"),
            patch("frigate.falling.processor.DetectionPublisher"),
            patch(
                "frigate.falling.processor.CameraConfigUpdateSubscriber"
            ) as subscriber,
        ):
            FallingObjectProcessor(SimpleNamespace(cameras={}), Mock(), Mock(), Mock())

        topics = subscriber.call_args.args[2]
        self.assertEqual(
            {topic.name for topic in topics},
            {"add", "falling_object", "record", "remove", "review"},
        )

    def test_removed_camera_closes_open_event_with_has_clip(self) -> None:
        camera_config = make_falling_camera(record_enabled=True)
        processor = self.make_processor(camera_config)
        track = self.make_track()
        processor._start_event("sky", "frame-1", 1.2, track)

        # The remove update arrives before a queued end message, so the camera
        # is already gone from the shared config.
        processor.config.cameras.pop("sky")
        processor._handle_camera_removed("sky")

        self.assertEqual(processor.tracks_in_process, {})
        self.assertEqual(processor.event_cameras, {})
        calls = processor.event_publisher.publish.call_args_list
        self.assertEqual(len(calls), 2)
        end_message = calls[-1].args[0]
        self.assertEqual(end_message[1].name, "end")
        self.assertEqual(end_message[4]["has_clip"], True)
        self.assertEqual(end_message[4]["end_time"], 1.2)
        self.assertRegex(
            end_message[4]["data"]["falling_object"]["building"], "Building"
        )

    def test_end_after_camera_removed_still_resolves_event_metadata(self) -> None:
        camera_config = make_falling_camera(record_enabled=True)
        processor = self.make_processor(camera_config)
        track = self.make_track()
        processor._start_event("sky", "frame-1", 1.2, track)
        processor.config.cameras.pop("sky")

        # The cached camera config keeps the end message usable while the
        # tracker drains its queue after a remove update.
        processor._end_event("sky", "frame-1", 1.3, track)

        message = processor.event_publisher.publish.call_args.args[0]
        self.assertEqual(message[1].name, "end")
        self.assertEqual(message[4]["data"]["falling_object"]["building"], "Building")
        self.assertEqual(message[4]["has_clip"], True)

    def test_record_enabled_before_end_updates_has_clip(self) -> None:
        camera_config = make_falling_camera(record_enabled=False, alerts_enabled=False)
        processor = self.make_processor(camera_config)
        track = self.make_track()
        processor._start_event("sky", "frame-1", 1.2, track)
        start_message = processor.event_publisher.publish.call_args.args[0]
        self.assertEqual(start_message[4]["has_clip"], False)

        camera_config.record.enabled = True
        camera_config.review.alerts.enabled = True
        processor._end_event("sky", "frame-1", 1.3, track)

        end_message = processor.event_publisher.publish.call_args.args[0]
        self.assertEqual(end_message[4]["has_clip"], True)


if __name__ == "__main__":
    unittest.main()
