"""Tests for face reprocessing weighted-average sub_label updates."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.comms.event_metadata_updater import EventMetadataTypeEnum
from frigate.data_processing.real_time.face import FaceRealTimeProcessor


def _make_processor(
    unknown_score: float = 0.8,
    recognition_threshold: float = 0.9,
    min_faces: int = 1,
    save_attempts: int = 200,
) -> FaceRealTimeProcessor:
    """Build a FaceRealTimeProcessor with stubbed dependencies."""
    processor = FaceRealTimeProcessor.__new__(FaceRealTimeProcessor)
    face_config = SimpleNamespace(
        unknown_score=unknown_score,
        recognition_threshold=recognition_threshold,
        min_faces=min_faces,
        save_attempts=save_attempts,
    )
    processor.face_config = face_config
    processor.config = SimpleNamespace(face_recognition=face_config)
    processor.recognizer = MagicMock()
    processor.sub_label_publisher = MagicMock()
    processor.person_face_history = {}
    processor.camera_current_people = {}
    return processor


def _write_dummy_face(path: str, height: int = 50, width: int = 50) -> None:
    """Write a dummy face image with the given dimensions."""
    assert cv2.imwrite(path, np.zeros((height, width, 3), dtype=np.uint8))


class TestReprocessFaceWeightedAverage(unittest.TestCase):
    """Verify reprocessing a face attempt recalculates the event weighted average."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.face_dir = os.path.join(self.temp_dir.name, "faces-dir")
        self.train_dir = os.path.join(self.face_dir, "train")
        os.makedirs(self.train_dir, exist_ok=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_reprocess_recalculates_weighted_average_and_publishes_sub_label(
        self,
    ) -> None:
        processor = _make_processor()
        event_id = "1700000000.123-abc123"

        _write_dummy_face(
            os.path.join(self.train_dir, f"{event_id}-1700000000.5-alice-0.9.webp"),
            40,
            40,
        )
        target_file = os.path.join(
            self.train_dir, f"{event_id}-1700000000.8-unknown-0.45.webp"
        )
        _write_dummy_face(target_file, 60, 60)
        # Unrelated event that must be ignored
        _write_dummy_face(
            os.path.join(
                self.train_dir, "1700000001.456-def456-1700000001.5-bob-0.99.webp"
            ),
            80,
            80,
        )

        processor.recognizer.classify.return_value = ("alice", 0.96)

        with patch("frigate.data_processing.real_time.face.FACE_DIR", self.face_dir):
            response = processor.handle_request(
                EmbeddingsRequestEnum.reprocess_face.value,
                {"image_file": target_file},
            )

        expected_label, expected_score = processor.weighted_average(
            [("alice", 0.9, 1600), ("alice", 0.96, 3600)]
        )
        assert response is not None
        self.assertTrue(response["success"])
        self.assertEqual(response["sub_label"], expected_label)
        self.assertAlmostEqual(response["sub_label_score"], expected_score)

        published_payload, published_topic = (
            processor.sub_label_publisher.publish.call_args[0]
        )
        self.assertEqual(published_topic, EventMetadataTypeEnum.sub_label.value)
        self.assertEqual(published_payload[0], event_id)
        self.assertEqual(published_payload[1], expected_label)
        self.assertAlmostEqual(published_payload[2], expected_score)

    def test_reprocess_updates_in_memory_person_face_history(self) -> None:
        processor = _make_processor()
        event_id = "1700000002.111-xyz789"
        target_file = os.path.join(
            self.train_dir, f"{event_id}-1700000002.2-unknown-0.5.webp"
        )
        _write_dummy_face(target_file, 50, 50)
        processor.person_face_history[event_id] = [("unknown", 0.5, 2500)]
        processor.recognizer.classify.return_value = ("alice", 0.95)

        with patch("frigate.data_processing.real_time.face.FACE_DIR", self.face_dir):
            processor.handle_request(
                EmbeddingsRequestEnum.reprocess_face.value,
                {"image_file": target_file},
            )

        self.assertEqual(
            processor.person_face_history[event_id], [("alice", 0.95, 2500)]
        )

    def test_reprocess_below_threshold_does_not_publish_sub_label(self) -> None:
        processor = _make_processor()
        event_id = "1700000003.111-aaa111"
        target_file = os.path.join(
            self.train_dir, f"{event_id}-1700000003.2-unknown-0.5.webp"
        )
        _write_dummy_face(target_file, 50, 50)
        processor.recognizer.classify.return_value = ("alice", 0.85)

        with patch("frigate.data_processing.real_time.face.FACE_DIR", self.face_dir):
            response = processor.handle_request(
                EmbeddingsRequestEnum.reprocess_face.value,
                {"image_file": target_file},
            )

        assert response is not None
        self.assertTrue(response["success"])
        self.assertNotIn("sub_label", response)
        processor.sub_label_publisher.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
