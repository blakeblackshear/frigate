"""Tests for storing path data on manual events."""

import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.events.maintainer import EventProcessor
from frigate.events.types import EventStateEnum
from frigate.track.object_processing import TrackedObjectProcessor

PATH_DATA = [[[0.25, 0.1], 1000.0], [[0.5, 1.0], 1000.5]]


class TestManualEventPathData(unittest.TestCase):
    def _stored_data(self, path_data: list[Any] | None) -> dict[str, Any]:
        """Run a manual event through both processors and return its Event.data."""
        camera_state = MagicMock()
        camera_state.camera_config.record = SimpleNamespace(
            event_pre_capture=5, enabled=True
        )

        processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        processor.camera_states = {"front_door": camera_state}
        processor.camera_states_lock = threading.Lock()
        processor.event_sender = MagicMock()
        processor.detection_publisher = MagicMock()
        processor.ongoing_manual_events = {}
        processor.create_manual_event(
            (
                1000.0,
                "front_door",
                "package",
                "1000.0-abcdef",
                True,
                0.9,
                None,
                30,
                "api",
                {},
                None,
                path_data,
            )
        )
        event_data = processor.event_sender.publish.call_args.args[0][4]

        maintainer = EventProcessor.__new__(EventProcessor)
        with patch("frigate.events.maintainer.Event") as event:
            maintainer.handle_external_detection(EventStateEnum.start, event_data)
            return event.insert.call_args.args[0][event.data]

    def test_path_data_is_stored(self):
        self.assertEqual(self._stored_data(PATH_DATA)["path_data"], PATH_DATA)

    def test_path_data_is_omitted_when_not_provided(self):
        self.assertNotIn("path_data", self._stored_data(None))


if __name__ == "__main__":
    unittest.main()
