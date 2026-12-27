"""Search queries are embedded once and then reused."""

import unittest
from unittest.mock import Mock

import numpy as np

from frigate.embeddings.embeddings import Embeddings


class TestEmbedSearch(unittest.TestCase):
    def setUp(self) -> None:
        self.embeddings = Embeddings.__new__(Embeddings)
        self.embeddings.text_inference_speed = Mock()
        self.embeddings.text_eps = Mock()
        self.embeddings.text_embedding = Mock(
            side_effect=lambda texts: [np.array([len(texts[0]), 0.5], np.float32)]
        )

    def test_repeated_query_is_embedded_once(self) -> None:
        self.assertEqual(self.embeddings.embed_search("red car"), [7.0, 0.5])
        self.assertEqual(self.embeddings.embed_search("red car"), [7.0, 0.5])
        self.assertEqual(self.embeddings.text_embedding.call_count, 1)

        self.assertEqual(self.embeddings.embed_search("dog"), [3.0, 0.5])
        self.assertEqual(self.embeddings.text_embedding.call_count, 2)

    def test_failed_query_is_tried_again(self) -> None:
        self.embeddings.text_embedding.side_effect = [
            RuntimeError("provider offline"),
            [np.array([1.0, 0.5], np.float32)],
        ]

        with self.assertRaises(RuntimeError):
            self.embeddings.embed_search("red car")

        self.assertEqual(self.embeddings.embed_search("red car"), [1.0, 0.5])


if __name__ == "__main__":
    unittest.main()
