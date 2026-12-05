"""Tests for loading new push subscriptions without a restart."""

import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from frigate.comms.webpush import WebPushClient
from frigate.models import User

OLD = {"endpoint": "https://push.example.com/old", "keys": {}}
NEW = {"endpoint": "https://other.example.com/new", "keys": {}}


def _pusher(sub: dict) -> SimpleNamespace:
    return SimpleNamespace(subscription_info=sub)


def _build(user: str, subs: list[dict]) -> list[SimpleNamespace]:
    return [_pusher(sub) for sub in subs]


class TestReloadWebPushers(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.enterContext(self.db.bind_ctx([User]))
        self.db.create_tables([User])

        User.create(
            username="alice",
            password_hash="x",
            role="viewer",
            notification_tokens=[OLD],
        )

        self.client = WebPushClient.__new__(WebPushClient)
        self.client.config = SimpleNamespace(
            cameras={"front": None, "back": None},
            auth=SimpleNamespace(roles={"admin": [], "viewer": ["front"]}),
            notifications=SimpleNamespace(email="admin@example.com"),
        )
        self.client.vapid = MagicMock()
        self.client.vapid.sign.side_effect = lambda claim: {"aud": claim["aud"]}
        self.client.refresh = int(time.time()) + 3600
        self.client.claim_headers = {"https://push.example.com": {"old": "claim"}}
        self.client.web_pushers = {"alice": [_pusher(OLD)]}
        self.client._refresh_user_cameras()

    def tearDown(self):
        self.db.close()

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_loads_new_subscription_for_known_user(self, _build_pushers):
        before = self.client.web_pushers
        User.update(notification_tokens=[OLD, NEW]).execute()

        self.client.reload_web_pushers("alice")

        pushers = self.client.web_pushers["alice"]
        self.assertEqual([p.subscription_info for p in pushers], [OLD, NEW])
        self.assertIsNot(self.client.web_pushers, before)

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_signs_claim_for_new_push_service_before_the_swap(self, _build_pushers):
        User.update(notification_tokens=[OLD, NEW]).execute()
        pushers_when_signed = []
        self.client.vapid.sign.side_effect = lambda claim: (
            pushers_when_signed.append(len(self.client.web_pushers["alice"]))
            or {"aud": claim["aud"]}
        )

        self.client.reload_web_pushers("alice")

        # only the new push service is signed, and before the new pushers show
        self.client.vapid.sign.assert_called_once()
        self.assertEqual(pushers_when_signed, [1])
        self.assertEqual(
            self.client.claim_headers["https://other.example.com"],
            {"aud": "https://other.example.com"},
        )
        self.assertEqual(
            self.client.claim_headers["https://push.example.com"], {"old": "claim"}
        )

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_leaves_expired_claims_to_check_registrations(self, _build_pushers):
        self.client.refresh = int(time.time()) - 1
        User.update(notification_tokens=[OLD, NEW]).execute()

        self.client.reload_web_pushers("alice")

        self.client.vapid.sign.assert_not_called()

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_first_admin_created_after_startup_gets_camera_access(self, _build_pushers):
        # init_auth() creates the first admin after the client has started
        User.create(
            username="admin",
            password_hash="",
            role="admin",
            notification_tokens=[NEW],
        )
        self.assertFalse(self.client._user_has_camera_access("admin", "back"))

        self.client.reload_web_pushers("admin")

        self.assertEqual(len(self.client.web_pushers["admin"]), 1)
        self.assertTrue(self.client._user_has_camera_access("admin", "front"))
        self.assertTrue(self.client._user_has_camera_access("admin", "back"))
        self.assertTrue(self.client._user_has_camera_access("alice", "front"))
        self.assertFalse(self.client._user_has_camera_access("alice", "back"))

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_known_user_keeps_camera_access_cache(self, _build_pushers):
        cache = self.client.user_cameras

        self.client.reload_web_pushers("alice")

        self.assertIs(self.client.user_cameras, cache)

    @patch("frigate.comms.webpush._build_web_pushers")
    def test_ignores_unknown_user(self, _build_pushers):
        before = self.client.web_pushers

        self.client.reload_web_pushers("ghost")

        _build_pushers.assert_not_called()
        self.assertIs(self.client.web_pushers, before)
        self.client.vapid.sign.assert_not_called()


if __name__ == "__main__":
    unittest.main()
