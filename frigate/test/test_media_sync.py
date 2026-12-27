"""Tests for media sync orphan cleanup."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from peewee import SqliteDatabase

from frigate.models import Event, Export, ExportCase, Previews, ReviewSegment
from frigate.util.media import (
    sync_event_snapshots,
    sync_event_thumbnails,
    sync_exports,
    sync_previews,
    sync_review_thumbnails,
)


class TestSyncClips(unittest.TestCase):
    def setUp(self):
        db = SqliteDatabase(":memory:")
        self.addCleanup(db.close)
        models = [Event, Previews, ReviewSegment]
        self.enterContext(db.bind_ctx(models))
        db.create_tables(models)

        self.clips = Path(self.enterContext(tempfile.TemporaryDirectory()))
        thumbs = str(self.clips / "thumbs")
        self.enterContext(patch("frigate.util.media.CLIPS_DIR", str(self.clips)))
        self.enterContext(patch("frigate.util.media.THUMB_DIR", thumbs))

    def _insert_event(self, id: str, camera: str, thumbnail: str = "") -> None:
        Event.insert(
            id=id,
            label="person",
            camera=camera,
            start_time=1,
            end_time=2,
            top_score=1,
            score=1,
            false_positive=False,
            zones=[],
            thumbnail=thumbnail,
            has_snapshot=True,
            region=[],
            box=[],
            area=0,
            plus_id="",
            model_hash="",
            detector_type="cpu",
            model_type="ssd",
            data={},
        ).execute()

    def _write(self, name: str) -> Path:
        path = self.clips / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data")
        return path

    def test_snapshots_keep_every_format_of_a_known_event(self):
        self._insert_event("1.a", "front-door")
        kept = [
            self._write(f"front-door-1.a{suffix}")
            for suffix in ("-clean.webp", "-clean.png", ".jpg")
        ]
        kept.append(self._write("unrelated.png"))
        orphan = self._write("front-door-2.b-clean.png")

        result = sync_event_snapshots(dry_run=True)
        self.assertEqual(result.files_checked, 4)
        self.assertEqual(result.orphans_found, 1)
        self.assertEqual(result.orphan_paths, [str(orphan)])
        self.assertEqual(result.bytes_reclaimed, 4)
        self.assertEqual(result.orphans_deleted, 0)
        self.assertTrue(orphan.exists())

        result = sync_event_snapshots()
        self.assertEqual(result.orphans_deleted, 1)
        self.assertEqual(result.bytes_reclaimed, 4)
        self.assertFalse(orphan.exists())
        self.assertTrue(all(path.exists() for path in kept))

    def test_thumbnails_stop_at_the_safety_threshold_unless_forced(self):
        self._insert_event("file", "front_door")
        self._insert_event("inline", "front_door", thumbnail="aW1hZ2U=")
        kept = self._write("thumbs/front_door/file.webp")
        orphans = [
            self._write("thumbs/front_door/inline.webp"),
            self._write("thumbs/front_door/missing.webp"),
        ]

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = sync_event_thumbnails(dry_run=dry_run)
                self.assertTrue(result.aborted)
                self.assertEqual(result.orphans_found, 2)
                self.assertEqual(result.orphans_deleted, 0)
                self.assertTrue(all(path.exists() for path in orphans))

        result = sync_event_thumbnails(force=True)
        self.assertFalse(result.aborted)
        self.assertEqual(result.orphans_deleted, 2)
        self.assertFalse(any(path.exists() for path in orphans))
        self.assertTrue(kept.exists())

    def test_half_orphaned_previews_are_under_the_threshold(self):
        kept = self._write("previews/front/1.mp4")
        orphan = self._write("previews/front/2.mp4")
        Previews.insert(
            id="1", camera="front", path=str(kept), start_time=1, end_time=2, duration=1
        ).execute()

        result = sync_previews()
        self.assertFalse(result.aborted)
        self.assertEqual(result.orphans_deleted, 1)
        self.assertTrue(kept.exists())
        self.assertFalse(orphan.exists())

    def test_files_that_fail_to_delete_are_not_counted(self):
        orphan = self._write("review/thumb-front-1.webp")

        with patch("frigate.util.media.os.unlink", side_effect=PermissionError):
            result = sync_review_thumbnails(force=True)

        self.assertEqual(result.orphans_found, 1)
        self.assertEqual(result.orphans_deleted, 0)
        self.assertEqual(result.bytes_reclaimed, 0)
        self.assertIsNone(result.error)
        self.assertTrue(orphan.exists())


class TestSyncExports(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.enterContext(self.db.bind_ctx([Export, ExportCase]))
        self.db.create_tables([Export, ExportCase])

        self.tmp = tempfile.TemporaryDirectory()
        self.clips_dir = os.path.join(self.tmp.name, "clips")
        self.export_dir = os.path.join(self.tmp.name, "exports")
        self.thumb_dir = os.path.join(self.clips_dir, "export")
        os.makedirs(self.thumb_dir)
        os.makedirs(self.export_dir)

        patcher_clips = patch("frigate.util.media.CLIPS_DIR", self.clips_dir)
        patcher_exports = patch("frigate.util.media.EXPORT_DIR", self.export_dir)
        patcher_clips.start()
        patcher_exports.start()
        self.addCleanup(patcher_clips.stop)
        self.addCleanup(patcher_exports.stop)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _touch(self, path: str) -> str:
        open(path, "wb").close()
        return path

    def test_orphaned_webp_and_jpg_thumbnails_are_removed(self):
        for i, ext in enumerate(("webp", "jpg")):
            Export.insert(
                id=f"front_{i}",
                camera="front",
                name=f"export {i}",
                date=0,
                video_path=self._touch(os.path.join(self.export_dir, f"{i}.mp4")),
                thumb_path=self._touch(os.path.join(self.thumb_dir, f"{i}.{ext}")),
                in_progress=False,
            ).execute()

        orphan_webp = self._touch(os.path.join(self.thumb_dir, "gone.webp"))
        orphan_jpg = self._touch(os.path.join(self.thumb_dir, "gone.jpg"))

        result = sync_exports()

        self.assertEqual(sorted(result.orphan_paths), sorted([orphan_jpg, orphan_webp]))
        self.assertEqual(result.orphans_deleted, 2)
        self.assertEqual(sorted(os.listdir(self.thumb_dir)), ["0.webp", "1.jpg"])


if __name__ == "__main__":
    unittest.main()
