"""HTTP regression tests for export cases in the chat completion path."""

import datetime
import json
from types import SimpleNamespace

from frigate.api.auth import get_allowed_cameras_for_filter
from frigate.models import Export, ExportCase, Previews, Recordings
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class _FakeChatClient:
    supports_vision = True

    def __init__(self):
        self.calls = 0

    def chat_with_tools(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return {
                "content": None,
                "tool_calls": [
                    {"id": "call_1", "name": "get_export_cases", "arguments": {}}
                ],
                "finish_reason": "tool_calls",
            }
        return {"content": "done", "tool_calls": None, "finish_reason": "stop"}


class TestHttpChatExportCases(BaseTestHttp):
    def setUp(self):
        super().setUp([Export, ExportCase, Previews, Recordings])
        self.minimal_config["cameras"]["backyard"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        self.minimal_config["auth"] = {"roles": {"limited_user": ["front_door"]}}
        self.app = super().create_app()
        self.app.dependency_overrides.pop(get_allowed_cameras_for_filter)
        self.app.genai_manager = SimpleNamespace(chat_client=_FakeChatClient())

        now = datetime.datetime.fromtimestamp(1_700_000_000)
        for case_id, name in (
            ("case_front", "Front case"),
            ("case_back", "Back case"),
            ("case_mixed", "Mixed case"),
            ("case_empty", "Empty case"),
        ):
            ExportCase.create(
                id=case_id,
                name=name,
                description=f"{name} description",
                created_at=now,
                updated_at=now,
            )
        for idx, (case_id, camera) in enumerate(
            (("case_front", "front_door"), ("case_back", "backyard"))
        ):
            Export.create(
                id=f"exp_{idx}",
                camera=camera,
                name="export",
                date=1_700_000_000,
                video_path=f"/exports/{idx}.mp4",
                thumb_path=f"/exports/{idx}.jpg",
                in_progress=False,
                export_case=case_id,
            )
        for camera in ("front_door", "backyard"):
            Export.create(
                id=f"exp_mixed_{camera}",
                camera=camera,
                name="mixed export",
                date=1_700_000_000,
                video_path=f"/exports/mixed_{camera}.mp4",
                thumb_path=f"/exports/mixed_{camera}.jpg",
                in_progress=False,
                export_case="case_mixed",
            )

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _tool_cases(self, headers):
        self.app.genai_manager = SimpleNamespace(chat_client=_FakeChatClient())
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/chat/completion",
                json={"messages": [{"role": "user", "content": "list cases"}]},
                headers=headers,
            )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        tool_results = [m for m in data["messages"] if m.get("role") == "tool"]
        self.assertTrue(tool_results)
        return {
            case["name"]: case["export_count"]
            for case in json.loads(tool_results[0]["content"])["cases"]
        }

    def test_restricted_role_only_sees_visible_cases(self):
        cases = self._tool_cases(
            {"remote-user": "limited", "remote-role": "limited_user"}
        )
        self.assertEqual(cases, {"Front case": 1, "Mixed case": 1})

    def test_full_access_roles_see_all_cases(self):
        for role in ("admin", "viewer"):
            with self.subTest(role=role):
                cases = self._tool_cases({"remote-user": role, "remote-role": role})
                self.assertEqual(
                    cases,
                    {
                        "Front case": 1,
                        "Back case": 1,
                        "Mixed case": 2,
                        "Empty case": 0,
                    },
                )
