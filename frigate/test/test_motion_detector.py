import unittest
from unittest.mock import patch

import numpy as np
from pydantic import ValidationError

from frigate.config.camera.motion import MotionConfig
from frigate.motion.improved_motion import ImprovedMotionDetector


class TestImprovedMotionDetector(unittest.TestCase):
    def setUp(self):
        # small frame for testing; actual frames are grayscale
        self.frame_shape = (100, 100)  # height, width
        self.config = MotionConfig()
        # motion detector assumes a rasterized_mask attribute exists on config
        # when update_mask() is called; add one manually by bypassing pydantic.
        object.__setattr__(
            self.config,
            "rasterized_mask",
            np.ones((self.frame_shape[0], self.frame_shape[1]), dtype=np.uint8),
        )

        # create minimal PTZ metrics stub to satisfy detector checks
        class _Stub:
            def __init__(self, value=False):
                self.value = value

            def is_set(self):
                return bool(self.value)

        class DummyPTZ:
            def __init__(self):
                self.motor_stopped = _Stub(False)
                self.stop_time = _Stub(0)

        self.detector = ImprovedMotionDetector(
            self.frame_shape, self.config, fps=30, ptz_metrics=DummyPTZ()
        )

        # establish a baseline frame (all zeros)
        base_frame = np.zeros(
            (self.frame_shape[0], self.frame_shape[1]), dtype=np.uint8
        )
        self.detector.detect(base_frame)

    def _half_change_frame(self) -> np.ndarray:
        """Produce a frame where roughly half of the pixels are different."""
        frame = np.zeros((self.frame_shape[0], self.frame_shape[1]), dtype=np.uint8)
        # flip the top half to white
        frame[: self.frame_shape[0] // 2, :] = 255
        return frame

    def test_skip_motion_threshold_default(self):
        """With the default (None) setting, motion should always be reported."""
        frame = self._half_change_frame()
        boxes = self.detector.detect(frame)
        self.assertTrue(
            boxes, "Expected motion boxes when skip threshold is unset (disabled)"
        )

    def test_skip_motion_threshold_applied(self):
        """Setting a low skip threshold should prevent any boxes from being returned."""
        # change the config and update the detector reference
        self.config.skip_motion_threshold = 0.4
        self.detector.config = self.config
        self.detector.update_mask()

        frame = self._half_change_frame()
        boxes = self.detector.detect(frame)
        self.assertEqual(
            boxes,
            [],
            "Motion boxes should be empty when scene change exceeds skip threshold",
        )

    def _bright_frame(self, offset: int) -> np.ndarray:
        """Produce a bright frame with a small dark object that moves."""
        frame = np.full((self.frame_shape[0], self.frame_shape[1]), 200, dtype=np.uint8)
        x = 10 + (offset * 5) % 60
        frame[40:60, x : x + 15] = 20
        return frame

    def test_skip_motion_threshold_recovers_after_skip(self):
        """Skipped frames must still be blended into the background.

        A bright scene differs from the zeroed background across the whole
        frame, so the first frames are skipped. The background has to catch up
        anyway, otherwise motion detection never returns.
        """
        self.config.skip_motion_threshold = 0.5
        self.config.improve_contrast = False
        self.detector.config = self.config
        self.detector.update_mask()

        boxes = [len(self.detector.detect(self._bright_frame(i))) for i in range(40)]

        self.assertEqual(boxes[0], 0, "First frame should exceed the skip threshold")
        self.assertGreater(
            self.detector.avg_frame.max(),
            0,
            "Background was never updated while frames were skipped",
        )
        self.assertTrue(any(boxes), "Motion detection never recovered after a skip")

    def test_skip_motion_cooldown_validation(self):
        self.assertEqual(MotionConfig().skip_motion_cooldown, 0)
        self.assertEqual(
            MotionConfig(skip_motion_cooldown=0.5).skip_motion_cooldown, 0.5
        )
        for value in (-1, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                MotionConfig(skip_motion_cooldown=value)

    def test_skip_motion_cooldown_requires_threshold(self):
        self.config.skip_motion_cooldown = 2
        self.assertTrue(self.detector.detect(self._half_change_frame()))

    def test_skip_motion_cooldown_zero_preserves_behavior(self):
        self.config.skip_motion_threshold = 0.4
        self.config.improve_contrast = False
        self.assertEqual(self.detector.detect(self._half_change_frame()), [])
        small = np.zeros(self.frame_shape, dtype=np.uint8)
        small[60:80, 40:60] = 255
        self.detector.avg_frame[:] = 0
        self.assertTrue(self.detector.detect(small))

    def test_skip_motion_cooldown(self):
        self.config.skip_motion_threshold = 0.4
        self.config.skip_motion_cooldown = 2
        self.config.improve_contrast = False
        with patch("frigate.motion.improved_motion.time.monotonic") as clock:
            clock.return_value = 10
            self.assertEqual(self.detector.detect(self._half_change_frame()), [])
            small = np.zeros(self.frame_shape, dtype=np.uint8)
            small[40:60, 40:60] = 255
            self.detector.avg_frame[:] = 0
            clock.return_value = 11
            self.assertEqual(self.detector.detect(small), [])
            self.assertGreater(self.detector.avg_frame.max(), 0)
            clock.return_value = 12
            self.assertTrue(self.detector.detect(small))

    def test_skip_motion_cooldown_suppresses_settling_motion(self):
        self.config.skip_motion_threshold = 0.4
        self.config.skip_motion_cooldown = 2
        self.config.improve_contrast = False
        with patch("frigate.motion.improved_motion.time.monotonic") as clock:
            clock.return_value = 10
            self.assertEqual(self.detector.detect(self._bright_frame(0)), [])
            for i in range(1, 30):
                clock.return_value = 10 + i / 30
                self.assertEqual(self.detector.detect(self._bright_frame(i)), [])
            self.assertGreater(self.detector.avg_frame.max(), 150)
            clock.return_value = 20
            self.assertTrue(self.detector.detect(self._bright_frame(35)))

    def test_skip_motion_cooldown_restarts(self):
        self.config.skip_motion_threshold = 0.4
        self.config.skip_motion_cooldown = 2
        with patch("frigate.motion.improved_motion.time.monotonic") as clock:
            clock.return_value = 10
            self.detector.detect(self._half_change_frame())
            clock.return_value = 11
            self.detector.detect(self._half_change_frame())
            self.assertEqual(self.detector.skip_motion_until, 13)
            self.detector.update_mask()
            self.assertEqual(self.detector.skip_motion_until, 0)

    def test_skip_motion_threshold_does_not_affect_calibration(self):
        """Even when skipping, the detector should go into calibrating state."""
        self.config.skip_motion_threshold = 0.4
        self.detector.config = self.config
        self.detector.update_mask()

        frame = self._half_change_frame()
        _ = self.detector.detect(frame)
        self.assertTrue(
            self.detector.calibrating,
            "Detector should be in calibrating state after skip event",
        )


if __name__ == "__main__":
    unittest.main()
