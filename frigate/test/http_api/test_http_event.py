import json
from datetime import datetime
from typing import Any
from unittest.mock import Mock

from playhouse.shortcuts import model_to_dict

from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataTypeEnum,
)
from frigate.models import Event, Recordings, ReviewSegment, Timeline, Trigger
from frigate.stats.emitter import StatsEmitter
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp, Request
from frigate.test.test_storage import _insert_mock_event


class TestHttpApp(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, Timeline, Trigger])
        self.app = super().create_app()

        # Mock get_current_user for all tests
        async def mock_get_current_user(request: Request):
            username = request.headers.get("remote-user")
            role = request.headers.get("remote-role")
            if not username or not role:
                from fastapi.responses import JSONResponse

                return JSONResponse(
                    content={"message": "No authorization headers."}, status_code=401
                )
            return {"username": username, "role": role}

        self.app.dependency_overrides[get_current_user] = mock_get_current_user

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return ["front_door"]

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    ####################################################################################################################
    ###################################  GET /events Endpoint   #########################################################
    ####################################################################################################################
    def test_get_event_list_no_events(self):
        with AuthTestClient(self.app) as client:
            events = client.get("/events").json()
            assert len(events) == 0

    def test_get_event_list_no_match_event_id(self):
        id = "123456.random"
        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id)
            events = client.get("/events", params={"event_id": "abc"}).json()
            assert len(events) == 0

    def test_get_event_list_match_event_id(self):
        id = "123456.random"
        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id)
            events = client.get("/events", params={"event_id": id}).json()
            assert len(events) == 1
            assert events[0]["id"] == id

    def test_get_event_list_match_length(self):
        now = int(datetime.now().timestamp())

        id = "123456.random"
        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id, now, now + 1)
            events = client.get(
                "/events", params={"max_length": 1, "min_length": 1}
            ).json()
            assert len(events) == 1
            assert events[0]["id"] == id

    def test_get_event_list_no_match_max_length(self):
        now = int(datetime.now().timestamp())

        with AuthTestClient(self.app) as client:
            id = "123456.random"
            super().insert_mock_event(id, now, now + 2)
            events = client.get("/events", params={"max_length": 1}).json()
            assert len(events) == 0

    def test_get_event_list_no_match_min_length(self):
        now = int(datetime.now().timestamp())

        with AuthTestClient(self.app) as client:
            id = "123456.random"
            super().insert_mock_event(id, now, now + 2)
            events = client.get("/events", params={"min_length": 3}).json()
            assert len(events) == 0

    def test_get_event_list_limit(self):
        now = datetime.now().timestamp()
        id = "123456.random"
        id2 = "54321.random"

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id, start_time=now + 1)
            events = client.get("/events").json()
            assert len(events) == 1
            assert events[0]["id"] == id

            super().insert_mock_event(id2, start_time=now)
            events = client.get("/events").json()
            assert len(events) == 2

            events = client.get("/events", params={"limit": 1}).json()
            assert len(events) == 1
            assert events[0]["id"] == id

            events = client.get("/events", params={"limit": 3}).json()
            assert len(events) == 2

    def test_get_event_list_no_match_has_clip(self):
        now = int(datetime.now().timestamp())

        with AuthTestClient(self.app) as client:
            id = "123456.random"
            super().insert_mock_event(id, now, now + 2)
            events = client.get("/events", params={"has_clip": 0}).json()
            assert len(events) == 0

    def test_get_event_list_has_clip(self):
        with AuthTestClient(self.app) as client:
            id = "123456.random"
            super().insert_mock_event(id, has_clip=True)
            events = client.get("/events", params={"has_clip": 1}).json()
            assert len(events) == 1
            assert events[0]["id"] == id

    def test_get_event_list_sort_score(self):
        with AuthTestClient(self.app) as client:
            id = "123456.random"
            id2 = "54321.random"
            super().insert_mock_event(id, top_score=37, score=37, data={"score": 50})
            super().insert_mock_event(id2, top_score=47, score=47, data={"score": 20})
            events = client.get("/events", params={"sort": "score_asc"}).json()
            assert len(events) == 2
            assert events[0]["id"] == id2
            assert events[1]["id"] == id

            events = client.get("/events", params={"sort": "score_desc"}).json()
            assert len(events) == 2
            assert events[0]["id"] == id
            assert events[1]["id"] == id2

    def test_get_event_list_sort_start_time(self):
        now = int(datetime.now().timestamp())

        with AuthTestClient(self.app) as client:
            id = "123456.random"
            id2 = "54321.random"
            super().insert_mock_event(id, start_time=now + 3)
            super().insert_mock_event(id2, start_time=now)
            events = client.get("/events", params={"sort": "date_asc"}).json()
            assert len(events) == 2
            assert events[0]["id"] == id2
            assert events[1]["id"] == id

            events = client.get("/events", params={"sort": "date_desc"}).json()
            assert len(events) == 2
            assert events[0]["id"] == id
            assert events[1]["id"] == id2

    def test_get_event_list_offset_pages_score_sort(self):
        now = datetime.now().timestamp()
        scores = [0.6, 0.9, 0.7, 0.95, 0.8]

        with AuthTestClient(self.app) as client:
            for i, score in enumerate(scores):
                super().insert_mock_event(
                    f"event-{i}", start_time=now + i, data={"score": score}
                )

            params = {"sort": "score_desc"}
            full = [e["id"] for e in client.get("/events", params=params).json()]
            paged = [
                e["id"]
                for offset in (0, 2, 4)
                for e in client.get(
                    "/events", params={**params, "limit": 2, "offset": offset}
                ).json()
            ]

            assert full == ["event-3", "event-1", "event-4", "event-2", "event-0"]
            assert paged == full

    def test_get_event_list_match_multilingual_attribute(self):
        event_id = "123456.zh"
        attribute = "中文标签"

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(event_id, data={"custom_attr": attribute})

            events = client.get("/events", params={"attributes": attribute}).json()
            assert len(events) == 1
            assert events[0]["id"] == event_id

            events = client.get(
                "/events", params={"attributes": "%E4%B8%AD%E6%96%87%E6%A0%87%E7%AD%BE"}
            ).json()
            assert len(events) == 1
            assert events[0]["id"] == event_id

    def test_events_search_match_multilingual_attribute(self):
        event_id = "123456.zh.search"
        attribute = "中文标签"
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [(event_id, 0.05)]

        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(event_id, data={"custom_attr": attribute})

            events = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": event_id,
                    "attributes": attribute,
                },
            ).json()
            assert len(events) == 1
            assert events[0]["id"] == event_id

            events = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": event_id,
                    "attributes": "%E4%B8%AD%E6%96%87%E6%A0%87%E7%AD%BE",
                },
            ).json()
            assert len(events) == 1
            assert events[0]["id"] == event_id

    def test_events_search_offset_pages_score_sort(self):
        now = datetime.now().timestamp()
        scores = [0.6, 0.9, 0.7, 0.95, 0.8]
        ids = [f"event-{i}" for i in range(len(scores))]
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [
            (event_id, 0.1 * i) for i, event_id in enumerate(ids)
        ]

        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            for i, score in enumerate(scores):
                super().insert_mock_event(
                    ids[i], start_time=now + i, data={"score": score}
                )

            params = {
                "search_type": "similarity",
                "event_id": ids[0],
                "sort": "score_desc",
            }
            paged = [
                e["id"]
                for offset in (0, 2, 4)
                for e in client.get(
                    "/events/search",
                    params={**params, "limit": 2, "offset": offset},
                ).json()
            ]

            assert paged == ["event-3", "event-1", "event-4", "event-2", "event-0"]

    def test_events_search_offset_pages_orders_ties_by_id(self):
        now = datetime.now().timestamp()
        ids = ["event-c", "event-a", "event-b"]
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [
            (event_id, 0.1) for event_id in ids
        ]

        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            for i, event_id in enumerate(ids):
                super().insert_mock_event(
                    event_id, start_time=now + i, data={"score": 0.8}
                )

            for sort in ("score_desc", "relevance"):
                params = {
                    "search_type": "similarity",
                    "event_id": ids[0],
                    "sort": sort,
                }
                paged = [
                    e["id"]
                    for offset in (0, 1, 2)
                    for e in client.get(
                        "/events/search",
                        params={**params, "limit": 1, "offset": offset},
                    ).json()
                ]

                assert paged == ["event-a", "event-b", "event-c"]

    def test_event_list_rejects_negative_offset(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/events", params={"offset": -5})
            assert response.status_code == 422

            response = client.get(
                "/events/search",
                params={"query": "car", "offset": -5},
            )
            assert response.status_code == 422

    def test_similarity_search_hides_unauthorized_anchor_event(self):
        mock_embeddings = Mock()
        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            super().insert_mock_event("hidden.anchor", camera="back_door")
            response = client.get(
                "/events/search",
                params={
                    "search_type": "similarity",
                    "event_id": "hidden.anchor",
                },
            )

        assert response.status_code == 404
        assert response.json()["message"] == "Event not found"
        mock_embeddings.search_thumbnail.assert_not_called()

    def test_get_good_event(self):
        id = "123456.random"

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id)
            event = client.get(f"/events/{id}").json()

        assert event
        assert event["id"] == id
        assert event["id"] == model_to_dict(Event.get(Event.id == id))["id"]

    def test_get_bad_event(self):
        id = "123456.random"
        bad_id = "654321.other"

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id)
            event_response = client.get(f"/events/{bad_id}")
            assert event_response.status_code == 404
            assert event_response.json() == "Event not found"

    def test_delete_event(self):
        id = "123456.random"

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(id)
            event = client.get(f"/events/{id}").json()
            assert event
            assert event["id"] == id
            response = client.delete(f"/events/{id}", headers={"remote-role": "admin"})
            assert response.status_code == 200
            event_after_delete = client.get(f"/events/{id}")
            assert event_after_delete.status_code == 404

    def test_event_time_filtering(self):
        morning_id = "123456.random"
        evening_id = "654321.random"
        morning = 1656568800  # 06/30/2022 6 am (GMT)
        evening = 1656612000  # 06/30/2022 6 pm (GMT)

        with AuthTestClient(self.app) as client:
            super().insert_mock_event(morning_id, morning)
            super().insert_mock_event(evening_id, evening)
            # both events come back
            events = client.get("/events").json()
            assert events
            assert len(events) == 2
            # morning event is excluded
            events = client.get(
                "/events",
                params={"time_range": "07:00,24:00"},
            ).json()
            assert events
            assert len(events) == 1
            # evening event is excluded
            events = client.get(
                "/events",
                params={"time_range": "00:00,18:00"},
            ).json()
            assert events
            assert len(events) == 1
            # an event in the first minute of the range is included
            events = client.get(
                "/events",
                params={"time_range": "06:00,24:00"},
            ).json()
            assert len(events) == 2

    def _create_event(self, body: dict[str, Any]) -> tuple[Any, Mock]:
        publisher = Mock(spec=EventMetadataPublisher)
        app = super().create_app(event_metadata_publisher=publisher)

        with AuthTestClient(app) as client:
            response = client.post(
                "/events/front_door/package/create",
                json=body,
                headers={"remote-role": "admin"},
            )

        return response, publisher

    def test_create_event_with_path_data(self):
        path_data = [[[0.25, 0.1], 1000.0], [[0.5, 1.0], 1000.5]]
        response, publisher = self._create_event({"path_data": path_data})

        assert response.status_code == 200
        payload, topic = publisher.publish.call_args.args
        assert topic == EventMetadataTypeEnum.manual_event_create.value
        # the payload is sent to the object processor as JSON
        assert json.loads(json.dumps(payload))[-1] == path_data

    def test_create_event_without_path_data(self):
        response, publisher = self._create_event({})

        assert response.status_code == 200
        assert publisher.publish.call_args.args[0][-1] is None

    def test_create_event_rejects_invalid_path_data(self):
        invalid = {
            "pixel coordinates": [[[640, 360], 1000.0]],
            "negative coordinate": [[[-0.1, 0.5], 1000.0]],
            "missing timestamp": [[[0.5, 0.5]]],
            "missing y": [[[0.5], 1000.0]],
            "negative timestamp": [[[0.5, 0.5], -1]],
            "too many points": [[[0.5, 0.5], 1000.0]] * 1001,
        }

        for name, path_data in invalid.items():
            with self.subTest(name):
                response, publisher = self._create_event({"path_data": path_data})
                assert response.status_code == 422
                publisher.publish.assert_not_called()

    def test_thumbnail_trigger_rejects_non_object_event(self):
        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = Mock()
        super().insert_mock_event("123456.audio", data={"type": "audio"})

        with AuthTestClient(self.app) as client:
            response = client.post(
                "/trigger/embedding",
                params={"camera_name": "front_door", "name": "test"},
                json={"type": "thumbnail", "data": "123456.audio", "threshold": 0.5},
            )
            assert response.status_code == 400
            assert response.json()["success"] is False
            assert Trigger.select().count() == 0

    def test_set_delete_sub_label(self):
        mock_event_updater = Mock(spec=EventMetadataPublisher)
        app = super().create_app(event_metadata_publisher=mock_event_updater)
        id = "123456.random"
        sub_label = "sub"

        def update_event(payload: Any, topic: str):
            event = Event.get(id=id)
            event.sub_label = payload[1]
            event.save()

        mock_event_updater.publish.side_effect = update_event

        with AuthTestClient(app) as client:
            super().insert_mock_event(id)
            new_sub_label_response = client.post(
                f"/events/{id}/sub_label",
                json={"subLabel": sub_label},
                headers={"remote-role": "admin"},
            )
            assert new_sub_label_response.status_code == 200
            event = client.get(f"/events/{id}").json()
            assert event
            assert event["id"] == id
            assert event["sub_label"] == sub_label
            empty_sub_label_response = client.post(
                f"/events/{id}/sub_label",
                json={"subLabel": ""},
                headers={"remote-role": "admin"},
            )
            assert empty_sub_label_response.status_code == 200
            event = client.get(f"/events/{id}").json()
            assert event
            assert event["id"] == id
            assert event["sub_label"] == None

    def test_sub_label_list(self):
        mock_event_updater = Mock(spec=EventMetadataPublisher)
        app = super().create_app(event_metadata_publisher=mock_event_updater)
        app.event_metadata_publisher = mock_event_updater
        id = "123456.random"
        sub_label = "sub"

        def update_event(payload: Any, _: str):
            event = Event.get(id=id)
            event.sub_label = payload[1]
            event.save()

        mock_event_updater.publish.side_effect = update_event

        with AuthTestClient(app) as client:
            super().insert_mock_event(id)
            client.post(
                f"/events/{id}/sub_label",
                json={"subLabel": sub_label},
                headers={"remote-role": "admin"},
            )
            sub_labels = client.get("/sub_labels").json()
            assert sub_labels
            assert sub_labels == [sub_label]

    def test_get_event_list_filter_sub_labels(self):
        sub_labels = {
            "1.cyrillic": "Кузнецова Ира",
            "2.joined": "Ира, Bob",
            "3.ascii": "Alice",
            "4.none": None,
        }
        mock_embeddings = Mock()
        mock_embeddings.search_thumbnail.return_value = [(id, 0.1) for id in sub_labels]

        self.app.frigate_config.semantic_search.enabled = True
        self.app.embeddings = mock_embeddings

        with AuthTestClient(self.app) as client:
            for id, sub_label in sub_labels.items():
                super().insert_mock_event(id)
                Event.update(sub_label=sub_label).where(Event.id == id).execute()

            search_params = {"search_type": "similarity", "event_id": "1.cyrillic"}

            for path, params in (("/events", {}), ("/events/search", search_params)):

                def ids(query: str) -> set[str]:
                    events = client.get(
                        path, params={**params, "sub_labels": query}
                    ).json()
                    return {event["id"] for event in events}

                assert ids("Кузнецова Ира") == {"1.cyrillic"}
                assert ids("Ира") == {"2.joined"}
                assert ids("bob") == {"2.joined"}
                assert ids("ALICE") == {"3.ascii"}
                assert ids("None") == {"4.none"}

    ####################################################################################################################
    ###################################  GET /metrics Endpoint   #########################################################
    ####################################################################################################################
    def test_get_metrics(self):
        """ensure correct prometheus metrics api response"""
        with AuthTestClient(self.app) as client:
            ts_start = datetime.now().timestamp()
            ts_end = ts_start + 30
            _insert_mock_event(id="abcde.random", start=ts_start, end=ts_end)
            _insert_mock_event(id="01234.random", start=ts_start, end=ts_end)
            _insert_mock_event(id="56789.random", start=ts_start, end=ts_end)
            _insert_mock_event(
                id="101112.random",
                label="outside",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="131415.random",
                label="outside",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="161718.random",
                camera="porch",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="192021.random",
                camera="porch",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="222324.random",
                camera="porch",
                label="inside",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="252627.random",
                camera="porch",
                label="inside",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="282930.random",
                label="inside",
                start=ts_start,
                end=ts_end,
            )
            _insert_mock_event(
                id="313233.random",
                label="inside",
                start=ts_start,
                end=ts_end,
            )

            stats_emitter = Mock(spec=StatsEmitter)
            stats_emitter.get_latest_stats.return_value = self.test_stats
            self.app.stats_emitter = stats_emitter
            event = client.get("/metrics")

        assert "# TYPE frigate_detection_total_fps gauge" in event.text
        assert "frigate_detection_total_fps 13.7" in event.text
        assert (
            "# HELP frigate_camera_events Current number of events stored in the database per camera and label"
            in event.text
        )
        assert "# TYPE frigate_camera_events gauge" in event.text
        assert (
            'frigate_camera_events{camera="front_door",label="Mock"} 3.0' in event.text
        )
        assert (
            'frigate_camera_events{camera="front_door",label="inside"} 2.0'
            in event.text
        )
        assert (
            'frigate_camera_events{camera="front_door",label="outside"} 2.0'
            in event.text
        )
        assert 'frigate_camera_events{camera="porch",label="Mock"} 2.0' in event.text
        assert 'frigate_camera_events{camera="porch",label="inside"} 2.0' in event.text
