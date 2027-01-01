"""Settings changes reach the object processor while it is running."""

import queue
import threading
import unittest
from collections import deque
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.camera.activity_manager import CameraActivityManager
from frigate.config import FrigateConfig
from frigate.track.object_processing import TrackedObjectProcessor

MODULE = "frigate.track.object_processing"
ZMQ_CLASSES = (
    "DetectionPublisher",
    "EventEndSubscriber",
    "EventMetadataSubscriber",
    "EventUpdatePublisher",
    "InterProcessRequestor",
    "SharedMemoryFrameManager",
)


class ObjectProcessorTest(unittest.TestCase):
    """Runs the real processor with the zmq sockets replaced."""

    def setUp(self) -> None:
        for name in ZMQ_CLASSES:
            class_patch = patch(f"{MODULE}.{name}")
            class_patch.start()
            self.addCleanup(class_patch.stop)

        subscriber_patch = patch("frigate.config.camera.updater.ConfigSubscriber")
        subscriber = subscriber_patch.start()
        self.addCleanup(subscriber_patch.stop)
        self.updates: deque[tuple[str, Any]] = deque()
        subscriber.return_value.check_for_update.side_effect = lambda: (
            self.updates.popleft() if self.updates else (None, None)
        )

        self.config = self._make_config()
        self.camera_config = self.config.cameras["front"]
        self.processor = TrackedObjectProcessor(
            self.config, MagicMock(), queue.Queue(), MagicMock(), threading.Event()
        )
        self.processor.sub_label_subscriber.check_for_update.return_value = None
        self.processor.event_end_subscriber.check_for_update.return_value = None

        for state in self.processor.camera_states.values():
            state.update = MagicMock()

    def _make_config(self, **sections: Any) -> FrigateConfig:
        return FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "cameras": {
                    name: {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": f"rtsp://10.0.0.1/{name}",
                                    "roles": ["detect", "record"],
                                }
                            ]
                        },
                        "detect": {"width": 320, "height": 240, "fps": 5},
                        "zones": {"porch": {"coordinates": "0,0,1,0,1,1,0,1"}},
                        **sections,
                    }
                    for name in ("front", "back")
                },
            }
        )

    def _run(self, *steps: Any) -> None:
        """Process a frame per step, where a callable step runs between frames."""
        remaining = list(steps)
        done = threading.Event()

        def advance() -> None:
            while remaining and callable(remaining[0]):
                remaining.pop(0)()

            if remaining:
                self.processor.tracked_objects_queue.put(remaining.pop(0))
            else:
                done.set()

        publish = self.processor.detection_publisher.publish
        publish.side_effect = lambda *_: advance()
        advance()
        self.processor.daemon = True
        self.processor.start()
        finished = done.wait(5)
        self.processor.stop_event.set()

        # wakes the loop, which waits a second for the next frame
        self.processor.tracked_objects_queue.put(("", "", 0, {}, [], []))
        self.processor.join(5)

        self.assertTrue(finished, f"{len(remaining)} steps left")


def _frame(camera: str, frame_time: float, motion: bool = False) -> tuple:
    return (camera, "f", frame_time, {}, [(0, 0, 10, 10)] if motion else [], [])


class TestLiveSettings(ObjectProcessorTest):
    def _save(self, section: str, value: dict[str, Any]) -> None:
        """Queue the update the API publishes after a camera section is saved."""
        saved = self._make_config(**{section: value}).cameras["front"]
        self.updates.append(
            (f"config/cameras/front/{section}", getattr(saved, section))
        )

    def _object(self) -> SimpleNamespace:
        return SimpleNamespace(
            false_positive=False,
            obj_data={"id": "1.0-abc", "position_changes": 1},
            entered_zones=[],
        )

    def test_snapshot_settings(self) -> None:
        self.assertFalse(
            self.processor.should_save_snapshot(self.camera_config, self._object())
        )
        self._save("snapshots", {"enabled": True})

        self._run(_frame("front", 1.0))

        self.assertTrue(
            self.processor.should_save_snapshot(self.camera_config, self._object())
        )

    def test_mqtt_settings(self) -> None:
        self._save("mqtt", {"height": 100, "required_zones": ["porch"]})

        self._run(_frame("front", 1.0))

        self.assertEqual(self.camera_config.mqtt.height, 100)
        self.assertEqual(self.camera_config.mqtt.required_zones, ["porch"])

    def test_record_settings(self) -> None:
        self._save("record", {"enabled": True, "alerts": {"pre_capture": 20}})

        self._run(_frame("front", 1.0))

        self.assertTrue(self.camera_config.record.enabled)
        self.assertEqual(self.camera_config.record.event_pre_capture, 20)

    def test_review_settings(self) -> None:
        self._save("review", {"alerts": {"labels": ["dog"]}})

        self._run(_frame("front", 1.0))

        self.assertEqual(self.camera_config.review.alerts.labels, ["dog"])

    def test_queued_update_does_not_undo_a_newer_change(self) -> None:
        # the dispatcher changes this same config until settings are first saved
        self.processor.dispatcher.config = self.config
        self._save("review", {"alerts": {"labels": ["dog"]}})
        self.camera_config.review.alerts.labels = ["cat"]

        self._run(_frame("front", 1.0))

        self.assertEqual(self.camera_config.review.alerts.labels, ["cat"])


class TestActivityManagerSettings(ObjectProcessorTest):
    def _update_objects(self, current_config: FrigateConfig) -> list[str]:
        """Return the tracked labels after a queued update that tracks only dogs."""
        manager = CameraActivityManager(
            self.config, MagicMock(), current_config=lambda: current_config
        )
        saved = self._make_config(objects={"track": ["dog"]}).cameras["front"]
        self.updates.append(("config/cameras/front/objects", saved.objects))
        self.camera_config.objects.track = ["cat"]
        manager.update_activity({})
        return self.camera_config.objects.track

    def test_object_settings(self) -> None:
        self.assertEqual(self._update_objects(self._make_config()), ["dog"])

    def test_queued_update_does_not_undo_a_newer_change(self) -> None:
        self.assertEqual(self._update_objects(self.config), ["cat"])


class TestDisabledCameraMotion(ObjectProcessorTest):
    def _set_enabled(self, enabled: bool) -> Any:
        return lambda: self.updates.append(("config/cameras/front/enabled", enabled))

    def _motion_states(self) -> list[str]:
        return [
            call.args[1]
            for call in self.processor.dispatcher.publish.call_args_list
            if call.args[0] == "front/motion"
        ]

    def test_motion_turns_off_when_the_camera_is_disabled(self) -> None:
        self._run(
            _frame("front", 1.0, motion=True),
            self._set_enabled(False),
            _frame("back", 2.0),
        )

        self.assertEqual(self._motion_states(), ["ON", "OFF"])

    def test_motion_turns_on_again_after_the_camera_is_enabled(self) -> None:
        self._run(
            _frame("front", 1.0, motion=True),
            self._set_enabled(False),
            _frame("back", 2.0),
            self._set_enabled(True),
            _frame("front", 3.0, motion=True),
        )

        self.assertEqual(self._motion_states(), ["ON", "OFF", "ON"])

    def test_disabling_a_camera_without_motion_publishes_nothing(self) -> None:
        self._run(
            _frame("front", 1.0),
            self._set_enabled(False),
            _frame("back", 2.0),
        )

        self.assertEqual(self._motion_states(), [])


if __name__ == "__main__":
    unittest.main()
