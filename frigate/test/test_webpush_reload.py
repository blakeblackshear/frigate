"""Tests for loading new push subscriptions without a restart."""

import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from peewee import SqliteDatabase

from frigate.comms.webpush import PushNotification, WebPushClient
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
        self.client.registration_lock = threading.RLock()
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
    def test_signs_claims_before_the_swap(self, _build_pushers):
        User.update(notification_tokens=[OLD, NEW]).execute()
        pushers_when_signed = []
        self.client.vapid.sign.side_effect = lambda claim: (
            pushers_when_signed.append(len(self.client.web_pushers["alice"]))
            or {"aud": claim["aud"]}
        )

        self.client.reload_web_pushers("alice")

        # both push services are signed, before the new pushers show up
        self.assertEqual(pushers_when_signed, [1, 1])
        self.assertEqual(
            self.client.claim_headers,
            {
                "https://push.example.com": {"aud": "https://push.example.com"},
                "https://other.example.com": {"aud": "https://other.example.com"},
            },
        )

    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_signs_again_over_a_claim_left_by_cleanup(self, _build_pushers):
        # cleanup removed the subscription, the hourly check then skipped its
        # push service, so the claim it left behind has expired
        self.client.claim_headers["https://other.example.com"] = {"stale": "claim"}
        User.update(notification_tokens=[NEW]).execute()

        self.client.reload_web_pushers("alice")

        self.assertEqual(
            self.client.claim_headers["https://other.example.com"],
            {"aud": "https://other.example.com"},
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

    @patch.object(
        User,
        "get_or_none",
        return_value=SimpleNamespace(notification_tokens=[OLD, NEW]),
    )
    @patch("frigate.comms.webpush._build_web_pushers", side_effect=_build)
    def test_worker_takes_pushers_and_claims_together(self, _build_pushers, _get):
        sent = []

        def send(**kwargs):
            sent.append(kwargs["headers"])
            self.client.stop_event.set()
            return SimpleNamespace(status_code=201)

        old = MagicMock(subscription_info=OLD)
        old.send.side_effect = send
        self.client.web_pushers = {"alice": [old]}
        self.client.stop_event = threading.Event()
        self.client.notification_queue = queue.Queue()
        self.client.notification_queue.put(
            PushNotification(user="alice", payload={}, title="t", message="m")
        )

        # a reload that starts while the worker collects its sends must wait
        reload_thread = threading.Thread(
            target=self.client.reload_web_pushers, args=("alice",)
        )
        reload_waited = []

        def check_registrations():
            reload_thread.start()
            reload_thread.join(timeout=0.2)
            reload_waited.append(reload_thread.is_alive())

        self.client.check_registrations = check_registrations

        self.client._process_notifications()
        reload_thread.join(timeout=5)

        self.assertEqual(reload_waited, [True])
        self.assertEqual(sent, [{"old": "claim", "urgency": "high"}])
        self.assertEqual(len(self.client.web_pushers["alice"]), 2)
        self.assertIn("https://other.example.com", self.client.claim_headers)

    @patch("frigate.comms.webpush._build_web_pushers")
    def test_ignores_unknown_user(self, _build_pushers):
        before = self.client.web_pushers

        self.client.reload_web_pushers("ghost")

        _build_pushers.assert_not_called()
        self.assertIs(self.client.web_pushers, before)
        self.client.vapid.sign.assert_not_called()


if __name__ == "__main__":
    unittest.main()
