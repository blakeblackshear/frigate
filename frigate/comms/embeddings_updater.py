"""Facilitates communication between processes."""

import logging
import threading
from collections.abc import Callable, Sequence
from enum import Enum
from typing import Any

import zmq

from .zmq_proxy import Subscriber

logger = logging.getLogger(__name__)


SOCKET_REP_REQ = "ipc:///tmp/cache/embeddings"


class EmbeddingsRequestEnum(Enum):
    # audio
    transcribe_audio = "transcribe_audio"
    # custom classification
    reload_classification_model = "reload_classification_model"
    # face
    clear_face_classifier = "clear_face_classifier"
    recognize_face = "recognize_face"
    register_face = "register_face"
    reprocess_face = "reprocess_face"
    # semantic search
    embed_description = "embed_description"
    embed_thumbnail = "embed_thumbnail"
    generate_search = "generate_search"
    reindex = "reindex"
    # LPR
    reprocess_plate = "reprocess_plate"
    # Review Descriptions
    summarize_review = "summarize_review"
    regenerate_review_description = "regenerate_review_description"


class EmbeddingsResponder:
    def __init__(self) -> None:
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.REP)
        self.socket.bind(SOCKET_REP_REQ)

    def check_for_request(
        self, process: Callable, subscribers: Sequence[Subscriber] = ()
    ) -> None:
        """Handle queued requests, waiting briefly for one to arrive.

        Args:
            process: Handles the topic and data of a request
            subscribers: Subscribers whose messages end the wait early, so a
                caller that also reads them isn't held up
        """
        sockets = [self.socket, *(subscriber.socket for subscriber in subscribers)]

        while True:  # load all messages that are queued
            ready, _, _ = zmq.select(sockets, [], [], 0.01)

            if self.socket not in ready:
                break

            try:
                raw = self.socket.recv_json(flags=zmq.NOBLOCK)

                if isinstance(raw, list):
                    (topic, value) = raw
                    response = process(topic, value)
                else:
                    logging.warning(
                        f"Received unexpected data type in ZMQ recv_json: {type(raw)}"
                    )
                    response = None

                if response is not None:
                    self.socket.send_json(response)
                else:
                    self.socket.send_json([])
            except zmq.ZMQError:
                break

    def stop(self) -> None:
        self.socket.close()
        self.context.destroy()


class EmbeddingsRequestor:
    """Simplifies sending data to EmbeddingsResponder and getting a reply."""

    def __init__(self) -> None:
        self.context = zmq.Context()
        self.socket = self.context.socket(zmq.REQ)
        self.socket.connect(SOCKET_REP_REQ)
        self.lock = threading.Lock()

    def send_data(self, topic: str, data: Any) -> Any:
        """Sends data and then waits for reply."""
        # an overlapping call fails fast so a slow reply can't stall the API
        if not self.lock.acquire(blocking=False):
            return ""

        try:
            self.socket.send_json((topic, data))
            return self.socket.recv_json()
        except zmq.ZMQError:
            return ""
        finally:
            self.lock.release()

    def stop(self) -> None:
        self.socket.close()
        self.context.destroy()
