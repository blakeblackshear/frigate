import unittest

import numpy as np

from frigate.detectors.detector_config import ModelConfig, ModelTypeEnum
from frigate.detectors.detector_utils import TFLiteDetectionModel


class _FakeInterpreter:
    """Minimal TFLite interpreter stub for testing TFLiteDetectionModel post-processing."""

    def __init__(self, boxes_tensor: np.ndarray, scores_tensor: np.ndarray):
        self._tensors = {
            1: boxes_tensor,
            2: scores_tensor,
        }
        self._input_details = [
            {"index": 0, "shape": np.array([1, 320, 320, 3]), "dtype": np.uint8}
        ]
        self._output_details = [
            {
                "index": 1,
                "shape": np.array(boxes_tensor.shape),
                "dtype": boxes_tensor.dtype,
                "quantization": (0.1, 0),
            },
            {
                "index": 2,
                "shape": np.array(scores_tensor.shape),
                "dtype": scores_tensor.dtype,
                "quantization": (0.1, 0),
            },
        ]

    def allocate_tensors(self):
        pass

    def get_input_details(self):
        return self._input_details

    def get_output_details(self):
        return self._output_details

    def set_tensor(self, index, value):
        self._last_input = value

    def invoke(self):
        pass

    def get_tensor(self, index):
        return self._tensors[index]


class TestTFLiteYoloPostProcess(unittest.TestCase):
    def _make_model_config(self) -> ModelConfig:
        return ModelConfig(
            path="/edgetpu_model.tflite",
            width=320,
            height=320,
            model_type=ModelTypeEnum.yologeneric,
            labelmap={0: "person", 2: "car"},
        )

    def test_direct_ltrb_4ch_boxes(self):
        scores = np.full((1, 2100, 18), -100, dtype=np.int8)
        boxes = np.zeros((1, 2100, 4), dtype=np.int8)
        # Anchor 0 is stride 8, center (0.5, 0.5) -> pixel (4, 4).
        # Set class 0 logit = +2.0 (int8 20 * 0.1 -> sigmoid ~0.88), ltrb = [0.5, 0.5, 2.0, 2.0] (int8 [5, 5, 20, 20])
        scores[0, 0, 0] = 20
        boxes[0, 0] = [5, 5, 20, 20]

        model = TFLiteDetectionModel(
            _FakeInterpreter(boxes, scores), self._make_model_config(), "edgetpu"
        )
        self.assertFalse(model.boxes_are_dfl)

        dets = model.detect_raw(np.zeros((1, 320, 320, 3), dtype=np.uint8))
        self.assertEqual(int(dets[0, 0]), 0)
        self.assertAlmostEqual(float(dets[0, 1]), 1.0 / (1.0 + np.exp(-2.0)), places=4)
        # x1=(0.5-0.5)*8=0, y1=0, x2=(0.5+2.0)*8=20, y2=20 -> normalized by 320
        self.assertAlmostEqual(float(dets[0, 2]), 0.0, places=4)
        self.assertAlmostEqual(float(dets[0, 3]), 0.0, places=4)
        self.assertAlmostEqual(float(dets[0, 4]), 20.0 / 320.0, places=4)
        self.assertAlmostEqual(float(dets[0, 5]), 20.0 / 320.0, places=4)

    def test_dfl_64ch_boxes(self):
        scores = np.full((1, 2100, 17), -100, dtype=np.int8)
        boxes = np.full((1, 2100, 64), -100, dtype=np.int8)
        scores[0, 0, 2] = 20
        # Peak DFL bin 1 for all 4 sides -> distance ~ 1.0
        for side in range(4):
            boxes[0, 0, side * 16 + 1] = 100

        model = TFLiteDetectionModel(
            _FakeInterpreter(boxes, scores), self._make_model_config(), "edgetpu"
        )
        self.assertTrue(model.boxes_are_dfl)

        dets = model.detect_raw(np.zeros((1, 320, 320, 3), dtype=np.uint8))
        self.assertEqual(int(dets[0, 0]), 2)
        self.assertAlmostEqual(float(dets[0, 1]), 1.0 / (1.0 + np.exp(-2.0)), places=4)
        # x2=(0.5+1.0)*8=12 -> 12/320
        self.assertAlmostEqual(float(dets[0, 4]), 12.0 / 320.0, places=4)
        self.assertAlmostEqual(float(dets[0, 5]), 12.0 / 320.0, places=4)

    def test_four_class_dfl_both_output_orders(self):
        scores = np.full((1, 2100, 4), -100, dtype=np.int8)
        boxes = np.full((1, 2100, 64), -100, dtype=np.int8)
        scores[0, 0, 3] = 20
        for side in range(4):
            boxes[0, 0, side * 16 + 1] = 100

        # Order 1: boxes (64) first, scores (4) second
        # Order 2: scores (4) first, boxes (64) second
        for first, second in ((boxes, scores), (scores, boxes)):
            model = TFLiteDetectionModel(
                _FakeInterpreter(first, second), self._make_model_config(), "edgetpu"
            )
            self.assertTrue(model.boxes_are_dfl)
            dets = model.detect_raw(np.zeros((1, 320, 320, 3), dtype=np.uint8))
            self.assertEqual(int(dets[0, 0]), 3)
            self.assertAlmostEqual(
                float(dets[0, 1]), 1.0 / (1.0 + np.exp(-2.0)), places=4
            )
            self.assertAlmostEqual(float(dets[0, 4]), 12.0 / 320.0, places=4)
            self.assertAlmostEqual(float(dets[0, 5]), 12.0 / 320.0, places=4)


if __name__ == "__main__":
    unittest.main()
