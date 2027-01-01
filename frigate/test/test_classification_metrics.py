"""Tests for custom classification speed and rate metrics."""

import sys
import unittest
from multiprocessing import Manager
from unittest.mock import MagicMock, patch

# Mock TFLite before importing the maintainer / classification modules
_MOCK_MODULES = [
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
]
for mod in _MOCK_MODULES:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

from frigate.data_processing.real_time.custom_classification import (  # noqa: E402
    CustomObjectClassificationProcessor,
    CustomStateClassificationProcessor,
)
from frigate.data_processing.types import DataProcessorMetrics  # noqa: E402
from frigate.embeddings.maintainer import EmbeddingMaintainer  # noqa: E402
from frigate.stats.util import embeddings_stats  # noqa: E402


class TestClassificationMetrics(unittest.TestCase):
    def setUp(self):
        self.manager = Manager()
        self.metrics = DataProcessorMetrics(self.manager)

    def tearDown(self):
        self.manager.shutdown()

    def _make_object_processor(self, name: str) -> CustomObjectClassificationProcessor:
        model_config = MagicMock()
        model_config.name = name

        with patch.object(
            CustomObjectClassificationProcessor,
            "_CustomObjectClassificationProcessor__build_detector",
        ):
            processor = CustomObjectClassificationProcessor(
                MagicMock(), model_config, MagicMock(), MagicMock(), self.metrics
            )

        self.addCleanup(processor.shutdown)
        return processor

    def _make_state_processor(self, name: str) -> CustomStateClassificationProcessor:
        model_config = MagicMock()
        model_config.name = name
        model_config.state_config.cameras = {}

        with patch.object(
            CustomStateClassificationProcessor,
            "_CustomStateClassificationProcessor__build_detector",
        ):
            processor = CustomStateClassificationProcessor(
                MagicMock(), model_config, MagicMock(), self.metrics
            )

        self.addCleanup(processor.shutdown)
        return processor

    def _stats(self) -> dict:
        config = MagicMock()
        config.semantic_search.enabled = False
        config.face_recognition.enabled = False
        config.lpr.enabled = False
        return embeddings_stats(config, self.metrics)

    def test_model_added_after_startup_reports_stats(self):
        self._make_object_processor("breed")
        self._make_state_processor("gate")

        stats = self._stats()

        self.assertEqual(stats["breed_classification_speed"], 0.0)
        self.assertEqual(stats["breed_classification_events_per_second"], 0.0)
        self.assertEqual(stats["gate_classification_speed"], 0.0)
        self.assertEqual(stats["gate_classification_events_per_second"], 0.0)

    def test_inference_speed_is_averaged(self):
        processor = self._make_object_processor("breed")

        processor._CustomObjectClassificationProcessor__update_metrics(0.010)
        processor._CustomObjectClassificationProcessor__update_metrics(0.020)

        self.assertAlmostEqual(self.metrics.classification_speeds["breed"], 0.011)
        self.assertEqual(self._stats()["breed_classification_speed"], 11.0)

    def test_process_frame_writes_rate(self):
        processor = self._make_state_processor("gate")
        processor.classifications_per_second = MagicMock()
        processor.classifications_per_second.eps.return_value = 2.5

        processor.process_frame({"camera": "front"}, MagicMock())

        self.assertEqual(self.metrics.classification_cps["gate"], 2.5)

    def test_removed_model_drops_stats(self):
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.metrics = self.metrics
        maintainer.realtime_processors = [
            self._make_object_processor("breed"),
            self._make_state_processor("gate"),
        ]

        maintainer._remove_custom_classification_processor("breed")

        stats = self._stats()
        self.assertNotIn("breed_classification_speed", stats)
        self.assertNotIn("breed_classification_events_per_second", stats)
        self.assertIn("gate_classification_speed", stats)

    def test_worker_finishing_after_removal_does_not_restore_stats(self):
        processor = self._make_object_processor("breed")
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.metrics = self.metrics
        maintainer.realtime_processors = [processor]

        maintainer._remove_custom_classification_processor("breed")
        processor._CustomObjectClassificationProcessor__update_metrics(0.010)

        self.assertNotIn("breed_classification_speed", self._stats())

    def test_stats_tolerate_missing_rate(self):
        self.metrics.classification_speeds["breed"] = 0.01

        stats = self._stats()

        self.assertEqual(stats["breed_classification_events_per_second"], 0.0)


if __name__ == "__main__":
    unittest.main()
