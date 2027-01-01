"""Training and inference must give a classification model the same input.

The realtime processor saves the crop at its own size for the user to
categorise, and resizes it to the model input for inference. Training later
loads the saved crop from the dataset. If the two resize it differently, the
model learns pixels it never sees live.
"""

import math
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

# Mock TFLite before importing the classification processor
_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for mod in _MOCK_MODULES:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

import frigate.util.classification as classification  # noqa: E402
from frigate.data_processing.real_time.custom_classification import (  # noqa: E402
    CustomStateClassificationProcessor,
)

CAMERA = "cam"
MODEL_NAME = "parity"
FRAME_WIDTH = 1280
FRAME_HEIGHT = 720
# Below, near and above the 224 px model input, so crops are both upscaled
# and downscaled. 79 px is the crop size this was found on.
CROP_SIZES = (64, 79, 224, 600)


class _TrainingStopped(Exception):
    pass


def _frame() -> np.ndarray:
    """A fixed random I420 frame."""
    return np.random.default_rng(0).integers(
        0, 256, (FRAME_HEIGHT * 3 // 2, FRAME_WIDTH), dtype=np.uint8
    )


def _square_crop(size: int, x: int = 100, y: int = 60) -> list[float]:
    """Relative crop coordinates for a size x size px crop at (x, y).

    The half pixel keeps the processor's int() truncation on the intended
    pixel.
    """
    return [
        (x + 0.5) / FRAME_WIDTH,
        (y + 0.5) / FRAME_HEIGHT,
        (x + size + 0.5) / FRAME_WIDTH,
        (y + size + 0.5) / FRAME_HEIGHT,
    ]


def _inference_input_and_saved_crop(
    frame: np.ndarray, crop: list[float]
) -> tuple[np.ndarray, np.ndarray]:
    """Run the state processor on a frame.

    Returns the image it classifies and the crop it saves for training.
    """
    height = frame.shape[0] * 2 // 3
    width = frame.shape[1]

    config = MagicMock()
    config.cameras[CAMERA].detect.width = width
    config.cameras[CAMERA].detect.height = height
    model_config = MagicMock()
    model_config.name = MODEL_NAME
    model_config.state_config.cameras = {CAMERA: MagicMock(crop=crop)}
    model_config.state_config.interval = 1

    with tempfile.TemporaryDirectory() as model_cache:
        with patch(
            "frigate.data_processing.real_time.custom_classification.MODEL_CACHE_DIR",
            model_cache,
        ):
            processor = CustomStateClassificationProcessor(
                config, model_config, MagicMock(), None
            )

    try:
        tasks = []
        processor._enqueue_task = tasks.append
        processor.last_run = -math.inf
        processor.process_frame({"camera": CAMERA, "motion": []}, frame)
    finally:
        processor.shutdown()

    assert len(tasks) == 1, "processor did not classify the frame"
    _, _, _, resized_frame, crop_bgr = tasks[0]
    return resized_frame, crop_bgr


def _training_batch(dataset_crop_bgr: np.ndarray) -> np.ndarray:
    """Run the training process up to the first batch it would train on."""
    with tempfile.TemporaryDirectory() as root:
        clips_dir = os.path.join(root, "clips")
        model_cache = os.path.join(root, "model_cache")

        # Two classes are required. Both get the same image, so every image
        # in the batch must match the inference input regardless of shuffling.
        for class_name in ("a", "b"):
            class_dir = os.path.join(clips_dir, MODEL_NAME, "dataset", class_name)
            os.makedirs(class_dir)
            cv2.imwrite(os.path.join(class_dir, "crop.png"), dataset_crop_bgr)

        import tensorflow as tf

        captured = []

        def fit(train_gen, *args, **kwargs):
            # read the batch now, while the training images still exist
            captured.append(train_gen[0][0])
            raise _TrainingStopped()

        model = MagicMock()
        model.fit.side_effect = fit

        process = classification.ClassificationTrainingProcess(MODEL_NAME)
        process.BASE_WEIGHT_URL = ""

        with (
            patch.object(classification, "CLIPS_DIR", clips_dir),
            patch.object(classification, "MODEL_CACHE_DIR", model_cache),
            patch.object(tf.keras.applications, "MobileNetV2"),
            patch.object(tf.keras.models, "Sequential", return_value=model),
        ):
            process._ClassificationTrainingProcess__train_classification_model()

    assert captured, "training did not reach model.fit"
    return captured[0]


def _calibration_image(dataset_crop_bgr: np.ndarray) -> np.ndarray:
    """Return the image used to calibrate the quantized model."""
    with tempfile.TemporaryDirectory() as dataset_dir:
        cv2.imwrite(os.path.join(dataset_dir, "crop.png"), dataset_crop_bgr)

        process = classification.ClassificationTrainingProcess(MODEL_NAME)
        representative_dataset = process._ClassificationTrainingProcess__generate_representative_dataset_factory(
            dataset_dir
        )
        [[batch]] = representative_dataset()

    return batch[0]


def _to_uint8(model_input: np.ndarray) -> np.ndarray:
    """Convert the -1 to 1 input MobileNetV2 expects to the uint8 inference input."""
    return np.rint((model_input + 1.0) * 127.5).astype(np.uint8)


class TestTrainingMatchesInference(unittest.TestCase):
    def test_training_input_matches_inference_input(self):
        frame = _frame()

        for size in CROP_SIZES:
            with self.subTest(crop_size=size):
                inference_input, saved_crop = _inference_input_and_saved_crop(
                    frame, _square_crop(size)
                )

                # Saved training crops are webp, which cv2 writes losslessly
                # by default, and categorising converts them to png. Writing
                # png here gives the same dataset pixels.
                training_input = _to_uint8(_training_batch(saved_crop))

                self.assertEqual(training_input.shape[1:], inference_input.shape)
                for image in training_input:
                    np.testing.assert_array_equal(image, inference_input)

    def test_calibration_input_matches_inference_input(self):
        inference_input, saved_crop = _inference_input_and_saved_crop(
            _frame(), _square_crop(CROP_SIZES[0])
        )

        # the first row holds the pixels that pin the input range
        np.testing.assert_array_equal(
            _to_uint8(_calibration_image(saved_crop))[1:], inference_input[1:]
        )

    def test_calibration_spans_the_input_range_for_a_washed_out_crop(self):
        calibration_image = _calibration_image(
            np.full((79, 79, 3), 200, dtype=np.uint8)
        )

        self.assertEqual(calibration_image.min(), -1.0)
        self.assertEqual(calibration_image.max(), 1.0)


class TestPrepareTrainingDataset(unittest.TestCase):
    def test_skips_files_that_are_not_images(self):
        with (
            tempfile.TemporaryDirectory() as dataset_dir,
            tempfile.TemporaryDirectory() as output_dir,
        ):
            os.makedirs(os.path.join(dataset_dir, "open"))
            cv2.imwrite(
                os.path.join(dataset_dir, "open", "a.png"),
                np.zeros((79, 79, 3), dtype=np.uint8),
            )

            with open(os.path.join(dataset_dir, "open", "broken.png"), "w") as f:
                f.write("not an image")

            with open(os.path.join(dataset_dir, ".training_metadata.json"), "w") as f:
                f.write("{}")

            classification.prepare_training_dataset(dataset_dir, output_dir)

            self.assertEqual(os.listdir(output_dir), ["open"])
            self.assertEqual(os.listdir(os.path.join(output_dir, "open")), ["a.png"])


if __name__ == "__main__":
    unittest.main()
