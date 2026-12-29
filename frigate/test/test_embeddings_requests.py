"""Embedding requests from the API only write to the database when asked to."""

import base64
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import numpy as np

from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.embeddings.embeddings import Embeddings
from frigate.embeddings.maintainer import EmbeddingMaintainer

EMBEDDING = [0.25, 0.5]


class TestEmbedRequests(unittest.TestCase):
    def setUp(self) -> None:
        embeddings = Embeddings.__new__(Embeddings)
        embeddings.db = MagicMock()

        for name in (
            "text_inference_speed",
            "text_eps",
            "image_inference_speed",
            "image_eps",
        ):
            setattr(embeddings, name, MagicMock())

        embeddings.text_embedding = lambda _: [np.array(EMBEDDING)]
        embeddings.vision_embedding = lambda _: [np.array(EMBEDDING)]
        self.upsert = embeddings.db.upsert_embeddings

        self.maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        self.maintainer.config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=True)
        )
        self.maintainer.embeddings = embeddings
        self.maintainer.event_subscriber = MagicMock()
        self.maintainer.detection_subscriber = MagicMock()
        self.maintainer.embeddings_responder = MagicMock()

    def _request(self, topic: EmbeddingsRequestEnum, data: dict[str, Any]) -> Any:
        self.maintainer._process_requests()
        responder = self.maintainer.embeddings_responder
        handle_request = responder.check_for_request.call_args.args[0]
        return handle_request(topic.value, data)

    def test_trigger_description_is_not_stored(self) -> None:
        response = self._request(
            EmbeddingsRequestEnum.embed_description,
            {"id": None, "description": "red car", "upsert": False},
        )

        self.assertEqual(response, EMBEDDING)
        self.upsert.assert_not_called()

    def test_trigger_thumbnail_is_not_stored(self) -> None:
        response = self._request(
            EmbeddingsRequestEnum.embed_thumbnail,
            {
                "id": "1.0-abc",
                "thumbnail": base64.b64encode(b"jpg").decode("ASCII"),
                "upsert": False,
            },
        )

        self.assertEqual(response, EMBEDDING)
        self.upsert.assert_not_called()

    def test_object_description_is_stored(self) -> None:
        response = self._request(
            EmbeddingsRequestEnum.embed_description,
            {"id": "1.0-abc", "description": "red car"},
        )

        self.assertEqual(response, EMBEDDING)
        self.upsert.assert_called_once()

    def test_object_thumbnail_is_stored(self) -> None:
        response = self._request(
            EmbeddingsRequestEnum.embed_thumbnail,
            {
                "id": "1.0-abc",
                "thumbnail": base64.b64encode(b"jpg").decode("ASCII"),
            },
        )

        self.assertEqual(response, EMBEDDING)
        self.upsert.assert_called_once()


if __name__ == "__main__":
    unittest.main()
