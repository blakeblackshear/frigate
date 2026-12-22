import unittest
from collections import defaultdict
from datetime import UTC, datetime

from frigate.config import RetainModeEnum
from frigate.record.maintainer import RecordingMaintainer, SegmentInfo


class TestRecordRetention(unittest.TestCase):
    def test_motion_should_keep_motion_not_object(self):
        segment_info = SegmentInfo(
            motion_count=1, active_object_count=0, region_count=0, average_dBFS=0
        )
        assert not segment_info.should_discard_segment(RetainModeEnum.motion)
        assert segment_info.should_discard_segment(RetainModeEnum.active_objects)

    def test_object_should_keep_object_when_motion(self):
        segment_info = SegmentInfo(
            motion_count=0, active_object_count=1, region_count=0, average_dBFS=0
        )
        assert not segment_info.should_discard_segment(RetainModeEnum.motion)
        assert not segment_info.should_discard_segment(RetainModeEnum.active_objects)

    def test_all_should_keep_all(self):
        segment_info = SegmentInfo(
            motion_count=0, active_object_count=0, region_count=0, average_dBFS=0
        )
        assert not segment_info.should_discard_segment(RetainModeEnum.all)

    def test_should_keep_audio_in_motion_mode(self):
        segment_info = SegmentInfo(
            motion_count=0, active_object_count=0, region_count=0, average_dBFS=1
        )
        assert not segment_info.should_discard_segment(RetainModeEnum.motion)
        assert segment_info.should_discard_segment(RetainModeEnum.active_objects)

    def test_falling_object_activity_is_kept_in_every_retain_mode(self):
        segment_info = SegmentInfo(
            motion_count=0,
            active_object_count=0,
            region_count=0,
            average_dBFS=0,
            falling_object_count=1,
        )
        for mode in RetainModeEnum:
            assert not segment_info.should_discard_segment(mode)


class TestFallingObjectSegmentStats(unittest.TestCase):
    def test_segment_stats_counts_falling_activity_in_the_segment_window(self):
        maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
        maintainer.object_recordings_info = defaultdict(list)
        maintainer.audio_recordings_info = defaultdict(list)
        maintainer.falling_object_recordings_info = defaultdict(list)
        maintainer.falling_object_recordings_info["sky"] = [
            (90.0, 1),
            (95.0, 2),
            (105.0, 3),
            (115.0, 4),
        ]

        info = maintainer.segment_stats(
            "sky",
            datetime.fromtimestamp(100, UTC),
            datetime.fromtimestamp(110, UTC),
        )

        self.assertEqual(info.falling_object_count, 3)
        self.assertFalse(info.should_discard_segment(RetainModeEnum.motion))
        self.assertFalse(info.should_discard_segment(RetainModeEnum.active_objects))


if __name__ == "__main__":
    unittest.main()
