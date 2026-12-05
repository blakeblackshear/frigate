"""Tests for loading new push subscriptions without a restart."""

import unittest
from unittest.mock import patch

from peewee import SqliteDatabase

from frigate.comms.webpush import WebPushClient
from frigate.models import User

OLD = {"endpoint": "https://push.example.com/old", "keys": {}}
NEW = {"endpoint": "https://other.example.com/new", "keys": {}}


class TestReloadWebPushers(unittest.TestCase):
    def setUp(self):
        self.db = SqliteDatabase(":memory:")
        self.enterContext(self.db.bind_ctx([User]))
        self.db.create_tables([User])

        User.create(username="alice", password_hash="x", notification_tokens=[OLD])

        self.client = WebPushClient.__new__(WebPushClient)
        self.client.web_pushers = {"alice": ["old pusher"]}
        self.client.refresh = 9999999999

    def tearDown(self):
        self.db.close()

    @patch("frigate.comms.webpush._build_web_pushers", return_value=["pushers"])
    def test_loads_new_subscription_for_known_user(self, _build):
        before = self.client.web_pushers
        User.update(notification_tokens=[OLD, NEW]).execute()

        self.client.reload_web_pushers("alice")

        _build.assert_called_once_with("alice", [OLD, NEW])
        self.assertEqual(self.client.web_pushers, {"alice": ["pushers"]})
        self.assertIsNot(self.client.web_pushers, before)
        self.assertEqual(self.client.refresh, 0)

    @patch("frigate.comms.webpush._build_web_pushers", return_value=["pushers"])
    def test_adds_user_created_after_startup(self, _build):
        User.create(username="bob", password_hash="x", notification_tokens=[NEW])

        self.client.reload_web_pushers("bob")

        self.assertEqual(self.client.web_pushers["bob"], ["pushers"])
        self.assertEqual(self.client.web_pushers["alice"], ["old pusher"])

    @patch("frigate.comms.webpush._build_web_pushers")
    def test_ignores_unknown_user(self, _build):
        self.client.reload_web_pushers("ghost")

        _build.assert_not_called()
        self.assertEqual(self.client.web_pushers, {"alice": ["old pusher"]})
        self.assertEqual(self.client.refresh, 9999999999)


if __name__ == "__main__":
    unittest.main()
