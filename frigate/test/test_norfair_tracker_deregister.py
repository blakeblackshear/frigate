"""Per-object tracker state is released when an object is deregistered."""

import unittest
from unittest.mock import MagicMock

import numpy as np

from frigate.camera import PTZMetrics
from frigate.config import FrigateConfig
from frigate.track.norfair_tracker import NorfairTracker

CAMERA = "front"
BOX = (400, 200, 500, 500)


class TestNorfairTrackerDeregister(unittest.TestCase):
    def setUp(self) -> None:
        config = FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "cameras": {
                    CAMERA: {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"width": 1280, "height": 720},
                    }
                },
            }
        )
        camera_config = config.cameras[CAMERA]
        self.tracker = NorfairTracker(camera_config, PTZMetrics())
        self.tracker.frame_manager = MagicMock()
        self.tracker.frame_manager.get.return_value = np.zeros(
            camera_config.frame_shape_yuv, dtype=np.uint8
        )
        self.frame_time = 1000.0

    def run_frames(self, count: int, detections: list) -> None:
        for _ in range(count):
            self.frame_time += 0.2
            self.tracker.match_and_update("frame", self.frame_time, detections)

    def test_departed_object_leaves_no_state(self):
        self.run_frames(100, [("car", 0.9, BOX, 30000, 0.33, (0, 0, 640, 640))])

        (obj_id,) = self.tracker.tracked_objects
        classifier = self.tracker.stationary_classifier
        self.assertIn(obj_id, self.tracker.positions)
        self.assertIn(obj_id, classifier.anchor_crops)

        self.run_frames(100, [])

        self.assertEqual(self.tracker.tracked_objects, {})
        self.assertEqual(self.tracker.positions, {})
        self.assertEqual(self.tracker.stationary_box_history, {})
        self.assertEqual(classifier.anchor_crops, {})
        self.assertEqual(classifier.anchor_boxes, {})
        self.assertEqual(classifier.changed_counts, {})
        self.assertEqual(classifier.shift_histories, {})


if __name__ == "__main__":
    unittest.main()
