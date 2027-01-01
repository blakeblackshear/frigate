"""Tests for JSMPEG websocket authorization."""

import unittest
from types import SimpleNamespace

from frigate.config import AuthConfig, FrigateConfig
from frigate.output.ws_auth import ws_has_camera_access, ws_is_watching


class TestWsHasCameraAccess(unittest.TestCase):
    def setUp(self):
        self.config = FrigateConfig(
            mqtt={"host": "mqtt"},
            auth={"roles": {"limited_user": ["front_door"]}},
            cameras={
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
                "back_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
            },
        )

    def _make_ws(self, role: str, path: str = "", terminated: bool = False):
        return SimpleNamespace(
            environ={"HTTP_REMOTE_ROLE": role, "PATH_INFO": path},
            terminated=terminated,
        )

    def test_restricted_role_only_gets_allowed_camera(self):
        ws = self._make_ws("limited_user")
        self.assertTrue(ws_has_camera_access(ws, "front_door", self.config))
        self.assertFalse(ws_has_camera_access(ws, "back_door", self.config))

    def test_unrestricted_role_can_access_any_camera(self):
        ws = self._make_ws("viewer")
        self.assertTrue(ws_has_camera_access(ws, "front_door", self.config))
        self.assertTrue(ws_has_camera_access(ws, "back_door", self.config))

    def test_birdseye_requires_unrestricted_access(self):
        self.assertTrue(
            ws_has_camera_access(self._make_ws("admin"), "birdseye", self.config)
        )
        self.assertTrue(
            ws_has_camera_access(self._make_ws("viewer"), "birdseye", self.config)
        )
        self.assertFalse(
            ws_has_camera_access(self._make_ws("limited_user"), "birdseye", self.config)
        )

    def test_replaced_auth_config_revokes_camera(self):
        ws = self._make_ws("limited_user")
        self.assertTrue(ws_has_camera_access(ws, "front_door", self.config))

        self.config.auth = AuthConfig(roles={"limited_user": ["back_door"]})
        self.assertFalse(ws_has_camera_access(ws, "front_door", self.config))
        self.assertTrue(ws_has_camera_access(ws, "back_door", self.config))

    def test_watching_requires_the_full_camera_name(self):
        ws = self._make_ws("viewer", path="/front_door")
        self.assertTrue(ws_is_watching(ws, "front_door", self.config))
        self.assertFalse(ws_is_watching(ws, "door", self.config))

    def test_watching_a_similar_camera_is_not_watching_birdseye(self):
        self.assertTrue(
            ws_is_watching(
                self._make_ws("viewer", path="/birdseye"), "birdseye", self.config
            )
        )
        self.assertFalse(
            ws_is_watching(
                self._make_ws("viewer", path="/yard_birdseye"), "birdseye", self.config
            )
        )

    def test_watching_requires_access_and_an_open_connection(self):
        self.assertFalse(
            ws_is_watching(
                self._make_ws("limited_user", path="/back_door"),
                "back_door",
                self.config,
            )
        )
        self.assertFalse(
            ws_is_watching(
                self._make_ws("viewer", path="/front_door", terminated=True),
                "front_door",
                self.config,
            )
        )
