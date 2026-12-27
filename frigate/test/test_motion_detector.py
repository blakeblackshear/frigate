import unittest

import numpy as np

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

    def _mask_top_half(self) -> None:
        mask = np.ones(self.frame_shape, dtype=np.uint8)
        mask[: self.frame_shape[0] // 2, :] = 0
        object.__setattr__(self.config, "rasterized_mask", mask)
        self.detector.update_mask()

    def _scene(self, masked_value: int) -> np.ndarray:
        """Produce a still gradient below a masked top half of one brightness."""
        frame = np.full(self.frame_shape, masked_value, dtype=np.uint8)
        frame[self.frame_shape[0] // 2 :, :] = np.linspace(
            60, 120, self.frame_shape[1], dtype=np.uint8
        )
        return frame

    def _settle(self, frame: np.ndarray) -> None:
        """Show a still frame until contrast and background no longer change."""
        for _ in range(600):
            self.detector.detect(frame)

    def test_change_in_masked_area_is_not_motion(self):
        """A brightness change inside of a mask must not cause motion elsewhere."""
        self._mask_top_half()
        self._settle(self._scene(0))
        self.assertEqual(self.detector.detect(self._scene(0)), [])

        boxes = [self.detector.detect(self._scene(255)) for _ in range(50)]
        self.assertFalse(any(boxes), "Still area reported motion")

    def test_masked_area_does_not_hide_motion(self):
        """The same object must be found whatever the brightness of the masked area."""
        self._mask_top_half()
        for masked_value in (90, 255):
            with self.subTest(masked_value=masked_value):
                self.detector.update_mask()
                self._settle(self._scene(masked_value))
                frame = self._scene(masked_value)
                frame[65:85, 40:55] -= 20
                self.assertTrue(self.detector.detect(frame), "Object was not found")

    def test_fully_masked_frame(self):
        """A mask over the whole frame leaves no pixels to measure contrast on."""
        object.__setattr__(
            self.config, "rasterized_mask", np.zeros(self.frame_shape, dtype=np.uint8)
        )
        self.detector.update_mask()
        self.assertEqual(self.detector.detect(self._half_change_frame()), [])


if __name__ == "__main__":
    unittest.main()
