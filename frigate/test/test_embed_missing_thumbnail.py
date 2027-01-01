"""An event without a thumbnail must not stop the embeddings thread."""

import sys
import unittest
from unittest.mock import MagicMock

# Mock TFLite before importing the maintainer
for mod in (
    "tflite_runtime",
    "tflite_runtime.interpreter",
    "ai_edge_litert",
    "ai_edge_litert.interpreter",
):
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

from frigate.embeddings.maintainer import EmbeddingMaintainer  # noqa: E402


class TestEmbedMissingThumbnail(unittest.TestCase):
    def _maintainer(self) -> EmbeddingMaintainer:
        maintainer = object.__new__(EmbeddingMaintainer)
        maintainer.config = MagicMock()
        maintainer.config.semantic_search.enabled = True
        maintainer.embeddings = MagicMock()
        return maintainer

    def test_missing_thumbnail_is_skipped(self):
        # The thumbnail is None when the media directory is unwritable, so it
        # was never saved to disk
        maintainer = self._maintainer()

        maintainer._embed_thumbnail("event", None)

        maintainer.embeddings.embed_thumbnail.assert_not_called()

    def test_thumbnail_is_embedded(self):
        maintainer = self._maintainer()

        maintainer._embed_thumbnail("event", b"jpg")

        maintainer.embeddings.embed_thumbnail.assert_called_once_with("event", b"jpg")


if __name__ == "__main__":
    unittest.main()
