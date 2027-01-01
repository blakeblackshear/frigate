"""Inbound WebSocket authorization must follow the current runtime config."""

import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from frigate.comms.ws import WebSocketClient
from frigate.config import FrigateConfig


def _config(role_cameras: list[str]) -> FrigateConfig:
    cameras: dict[str, dict[str, Any]] = {
        name: {
            "ffmpeg": {
                "inputs": [{"path": f"rtsp://10.0.0.{i}:554/v", "roles": ["detect"]}],
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        for i, name in enumerate(("cam_a", "cam_b"), start=1)
    }
    return FrigateConfig(
        mqtt={"host": "mqtt"},
        auth={"roles": {"limited": role_cameras}},
        cameras=cameras,
    )


class _FakeSock:
    def setsockopt(self, *args: Any) -> None:
        pass

    def fileno(self) -> int:
        return 99


class TestInboundAuthorizationFollowsConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.dispatcher = MagicMock()
        self.client = WebSocketClient(_config(["cam_a"]))
        self.client.subscribe(self.dispatcher)

        # Start the client without binding a real server so the handler class
        # it builds can be driven directly.
        with (
            patch("frigate.comms.ws.make_server", return_value=MagicMock()),
            patch("frigate.comms.ws.threading.Thread"),
            patch("frigate.comms.ws.OriginCheckedWebSocketApplication") as app,
        ):
            self.client.start()
        handler_cls = app.call_args.kwargs["handler_cls"]
        self.handler = handler_cls(_FakeSock(), environ={"HTTP_REMOTE_ROLE": "limited"})

    def _send(self, topic: str) -> None:
        message = SimpleNamespace(
            data=json.dumps({"topic": topic, "payload": "STOP"}).encode()
        )
        self.handler.received_message(message)

    def _dispatched(self) -> list[str]:
        topics = [c.args[0] for c in self.dispatcher.call_args_list]
        self.dispatcher.reset_mock()
        return topics

    def test_ptz_uses_role_cameras_from_current_config(self) -> None:
        self._send("cam_a/ptz")
        self._send("cam_b/ptz")
        self.assertEqual(self._dispatched(), ["cam_a/ptz"])

        # Runtime config updates rebind the communicator's config
        self.client.config = _config(["cam_b"])

        self._send("cam_a/ptz")
        self._send("cam_b/ptz")
        self.assertEqual(self._dispatched(), ["cam_b/ptz"])


if __name__ == "__main__":
    unittest.main()
