"""Tests for the latest stats served before the first collection."""

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from frigate.stats import emitter


class TestLatestStats(unittest.TestCase):
    def setUp(self):
        self.emitter = emitter.StatsEmitter.__new__(emitter.StatsEmitter)
        self.emitter.config = MagicMock()
        self.emitter.stats_tracking = MagicMock()
        self.emitter.hardware_stats = MagicMock()
        self.emitter.stats_history = []
        self.emitter.snapshot_lock = threading.Lock()
        self.emitter._startup_snapshot = {}
        self.emitter._startup_snapshot_at = 0.0

    def test_startup_snapshot_is_not_reused(self):
        with patch.object(
            emitter,
            "stats_snapshot",
            side_effect=[{"camera_fps": 0.0}, {"camera_fps": 5.0}],
        ):
            self.assertEqual(self.emitter.get_latest_stats(), {"camera_fps": 0.0})
            self.assertEqual(self.emitter.get_latest_stats(), {"camera_fps": 5.0})

        self.assertEqual(self.emitter.stats_history, [])

    def test_collected_stats_are_served(self):
        self.emitter.stats_history = [{"camera_fps": 4.0}, {"camera_fps": 5.0}]

        with patch.object(emitter, "stats_snapshot") as snapshot:
            self.assertEqual(self.emitter.get_latest_stats(), {"camera_fps": 5.0})

        snapshot.assert_not_called()

    def test_history_before_first_collection_is_a_fresh_snapshot(self):
        with patch.object(
            emitter,
            "stats_snapshot",
            return_value={"service": {"last_updated": 1, "uptime": 2}},
        ):
            self.assertEqual(
                self.emitter.get_stats_history(["service.last_updated"]),
                [{"service": {"last_updated": 1}}],
            )

        self.assertEqual(self.emitter.stats_history, [])

    def test_waiting_requests_share_one_snapshot(self):
        results = []
        requests = [
            threading.Thread(
                target=lambda: results.append(self.emitter.get_latest_stats())
            )
            for _ in range(5)
        ]

        with patch.object(
            emitter, "stats_snapshot", return_value={"camera_fps": 5.0}
        ) as snapshot:
            # every request queues on the lock before the first snapshot
            with self.emitter.snapshot_lock:
                for request in requests:
                    request.start()

                time.sleep(0.2)

            for request in requests:
                request.join()

        snapshot.assert_called_once()
        self.assertEqual(results, [{"camera_fps": 5.0}] * 5)
