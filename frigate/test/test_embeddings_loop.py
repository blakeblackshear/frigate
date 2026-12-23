"""The embeddings loop keeps up with busy installs and still answers requests."""

import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import zmq

from frigate.comms.detections_updater import (
    DetectionPublisher,
    DetectionSubscriber,
    DetectionTypeEnum,
)
from frigate.comms.embeddings_updater import EmbeddingsRequestor, EmbeddingsResponder
from frigate.comms.events_updater import EventUpdatePublisher, EventUpdateSubscriber
from frigate.comms.zmq_proxy import ZmqProxy
from frigate.embeddings.maintainer import EmbeddingMaintainer

# how long the loop waits for a request when it has nothing else to do
IDLE_WAIT = 0.01
MESSAGES = 200


class TestEmbeddingsLoop(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        for name in (
            "embeddings_updater.SOCKET_REP_REQ",
            "zmq_proxy.SOCKET_PUB",
            "zmq_proxy.SOCKET_SUB",
        ):
            path = f"ipc://{os.path.join(folder.name, name)}"
            socket_patch = patch(f"frigate.comms.{name}", path)
            socket_patch.start()
            self.addCleanup(socket_patch.stop)

        self.addCleanup(ZmqProxy().stop)
        self.handled = 0
        self.passes = 0
        self.maintainer = self._make_maintainer()

    def _make_maintainer(self) -> EmbeddingMaintainer:
        """Build a maintainer that only counts the updates it receives."""
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        threading.Thread.__init__(maintainer, daemon=True)
        maintainer.stop_event = threading.Event()
        maintainer.realtime_processors = []
        maintainer.post_processors = []

        for name in (
            "config_updater",
            "enrichment_config_subscriber",
            "event_end_subscriber",
            "recordings_subscriber",
            "detection_publisher",
            "event_metadata_publisher",
            "event_metadata_subscriber",
            "requestor",
        ):
            setattr(maintainer, name, MagicMock())

        for name in (
            "_check_camera_config_updates",
            "_check_enrichment_config_updates",
            "_process_recordings_updates",
            "_process_review_updates",
            "_process_deferred_results",
            "_expire_dedicated_lpr",
            "_process_finalized",
            "_process_event_metadata",
        ):
            setattr(maintainer, name, MagicMock())

        maintainer._publish_runtime_devices = self._count_pass
        maintainer.event_subscriber = EventUpdateSubscriber()
        maintainer.detection_subscriber = DetectionSubscriber(
            DetectionTypeEnum.video.value
        )
        maintainer.embeddings_responder = EmbeddingsResponder()

        # both kinds of update look their camera up here before doing any work
        maintainer.config = SimpleNamespace(
            semantic_search=SimpleNamespace(enabled=False),
            cameras=MagicMock(),
        )
        maintainer.config.cameras.__contains__.return_value = True
        maintainer.config.cameras.get.side_effect = self._count_update

        return maintainer

    def _count_pass(self) -> None:
        self.passes += 1

    def _count_update(self, _: str) -> None:
        self.handled += 1

    def _start(self) -> None:
        self.maintainer.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.maintainer.stop_event.set()
        self.maintainer.join(5)

    def _queue(self, publisher: Any, subscriber: Any, message: tuple) -> None:
        """Queue messages, once the subscription has reached the publisher."""
        self.addCleanup(publisher.stop)
        deadline = time.monotonic() + 5

        while not zmq.select([subscriber.socket], [], [], IDLE_WAIT)[0]:
            if time.monotonic() > deadline:
                self.fail("subscription never reached the publisher")

            publisher.publish(message)

        for _ in range(MESSAGES):
            publisher.publish(message)

    def _wait_until_handled(self, count: int, timeout: float) -> float:
        start = time.monotonic()

        while self.handled < count and time.monotonic() - start < timeout:
            time.sleep(0.001)

        return time.monotonic() - start

    def _queue_frames(self) -> None:
        self._queue(
            DetectionPublisher(DetectionTypeEnum.video.value),
            self.maintainer.detection_subscriber,
            ("cam", "cam_frame0", 1.0, [], [], []),
        )

    def _assert_no_wait_per_message(self) -> None:
        self._start()
        elapsed = self._wait_until_handled(MESSAGES, 10)

        self.assertGreaterEqual(self.handled, MESSAGES)
        self.assertLess(elapsed, MESSAGES * IDLE_WAIT)

    def test_queued_frames_do_not_wait_for_requests(self) -> None:
        self._queue_frames()
        self._assert_no_wait_per_message()

    def test_queued_events_do_not_wait_for_requests(self) -> None:
        self._queue(
            EventUpdatePublisher(),
            self.maintainer.event_subscriber,
            ("tracked_object", "update", "cam", "f", {"id": "1"}, 1.0),
        )
        self._assert_no_wait_per_message()

    def test_requests_are_answered_while_updates_are_queued(self) -> None:
        def slow_update(_: str) -> None:
            self._count_update(_)
            time.sleep(0.01)

        self.maintainer.config.cameras.get.side_effect = slow_update
        self.maintainer.realtime_processors = [
            MagicMock(
                handle_request=MagicMock(return_value={"success": True}),
                drain_results=MagicMock(return_value=[]),
            )
        ]
        self._queue_frames()
        requestor = EmbeddingsRequestor()
        requestor.socket.setsockopt(zmq.RCVTIMEO, 5000)
        self.addCleanup(requestor.stop)

        self._start()
        self._wait_until_handled(1, 5)
        response = requestor.send_data("clear_face_classifier", None)

        self.assertEqual(response, {"success": True})
        self.assertLess(self.handled, MESSAGES / 2)

    def test_idle_loop_does_not_spin(self) -> None:
        start = time.monotonic()
        self._start()
        time.sleep(0.3)
        self._stop()

        self.assertGreater(self.passes, 0)
        self.assertLessEqual(self.passes, (time.monotonic() - start) / IDLE_WAIT + 1)


if __name__ == "__main__":
    unittest.main()
