"""Slow recording and review queries must not run on the event loop.

An async handler that runs a synchronous peewee query blocks the event loop
for the whole query, so every other request (live views, the UI's polling)
waits behind it. These handlers have to run their queries in FastAPI's
thread pool instead.
"""

import asyncio

from fastapi import Request

from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.models import Event, Recordings, ReviewSegment, UserReviewStatus
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

ENDPOINTS = (
    "/front_door/recordings?after=1000&before=2000",
    "/front_door/recordings/summary",
    "/recordings/unavailable?after=1000&before=2000",
    "/review?after=1000&before=2000",
    "/review/summary",
    "/vod/front_door/start/1000/end/2000",
)

# only the slow tables; auth dependencies may still touch the user table
WATCHED_TABLES = ('"recordings"', '"reviewsegment"')


class TestHttpEventLoop(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, UserReviewStatus])
        self.app = super().create_app()

        async def mock_get_current_user(request: Request):
            return {
                "username": request.headers.get("remote-user"),
                "role": request.headers.get("remote-role"),
            }

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return ["front_door"]

        self.app.dependency_overrides[get_current_user] = mock_get_current_user
        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

        self.on_loop: list[str] = []
        original = self.db.execute_sql

        def execute_sql(sql, *args, **kwargs):
            if any(table in sql for table in WATCHED_TABLES):
                try:
                    asyncio.get_running_loop()
                    self.on_loop.append(sql)
                except RuntimeError:
                    pass  # a worker thread: fine
            return original(sql, *args, **kwargs)

        self.db.execute_sql = execute_sql

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_recording_and_review_queries_run_off_the_event_loop(self):
        with AuthTestClient(self.app) as client:
            for url in ENDPOINTS:
                with self.subTest(url=url):
                    self.on_loop.clear()
                    response = client.get(url)
                    self.assertLess(response.status_code, 500, response.text)
                    self.assertEqual(
                        self.on_loop,
                        [],
                        f"{url} queried the database on the event loop",
                    )
