"""Find similar embeds the thumbnail of an object that has no embedding yet."""

import base64
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.embeddings import EmbeddingsContext
from frigate.models import Event

THUMBNAIL = b"webp"


class TestFindSimilarWithoutEmbedding(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.thumb_dir = folder.name
        dir_patch = patch("frigate.util.file.THUMB_DIR", self.thumb_dir)
        dir_patch.start()
        self.addCleanup(dir_patch.stop)

        self.context = EmbeddingsContext.__new__(EmbeddingsContext)
        self.context.requestor = MagicMock()
        self.context.requestor.send_data.return_value = [0.25, 0.5]
        self.context.db = MagicMock()

        # no stored embedding for the object, then the matches for its thumbnail
        self.context.db.execute_sql.return_value.fetchone.return_value = None
        self.context.db.execute_sql.return_value.fetchall.return_value = [("2.0-b", 0)]
        self.event = Event(id="1.0-a", camera="front", label="car", thumbnail="")

    def test_thumbnail_on_disk_is_embedded(self) -> None:
        os.makedirs(os.path.join(self.thumb_dir, "front"))

        with open(os.path.join(self.thumb_dir, "front", "1.0-a.webp"), "wb") as f:
            f.write(THUMBNAIL)

        results = self.context.search_thumbnail(self.event)

        self.assertEqual(results, [("2.0-b", 0)])
        self.context.requestor.send_data.assert_called_once_with(
            EmbeddingsRequestEnum.embed_thumbnail.value,
            {"id": "1.0-a", "thumbnail": base64.b64encode(THUMBNAIL).decode("ASCII")},
        )

    def test_missing_thumbnail_finds_nothing(self) -> None:
        self.assertEqual(self.context.search_thumbnail(self.event), [])
        self.context.requestor.send_data.assert_not_called()


if __name__ == "__main__":
    unittest.main()
