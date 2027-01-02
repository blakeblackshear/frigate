"""Tests for the features collector."""

import logging
import os
import unittest

from peewee import SqliteDatabase
from peewee_migrate import Router
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.analytics.collectors import features
from frigate.analytics.schema import EnrichmentDevice, SemanticSearchModel
from frigate.models import User
from frigate.test.analytics_helpers import FRONT_CAMERA, make_config, make_context
from frigate.test.const import TEST_DB, TEST_DB_CLEANUPS

TRIGGERS = {
    "cat": {
        "type": "description",
        "data": "a cat",
        "threshold": 0.8,
        "actions": ["notification"],
    }
}

CONFIG = {
    "mqtt": {"host": "mqtt", "enabled": True},
    "genai": {
        "local": {
            "provider": "ollama",
            "model": "llava",
            "base_url": "http://ollama:11434",
            "roles": ["descriptions", "embeddings"],
        }
    },
    "semantic_search": {"enabled": True, "model": "local"},
    "face_recognition": {"enabled": True, "model_size": "large"},
    "birdseye": {"enabled": True, "modes": ["motion", "alerts"], "restream": True},
    "proxy": {"header_map": {"user": "x-forwarded-user"}},
    "camera_groups": {"outside": {"cameras": ["front"], "icon": "LuCar", "order": 0}},
    "cameras": {
        "front": {
            **FRONT_CAMERA,
            "semantic_search": {"triggers": TRIGGERS},
        }
    },
}

TRANSCRIBING_CAMERA = {
    **FRONT_CAMERA,
    "ffmpeg": {
        "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect", "audio"]}]
    },
    "audio": {"enabled": True},
    "audio_transcription": {"enabled": True},
}


class TestFeaturesCollector(unittest.TestCase):
    def setUp(self):
        migrate_db = SqliteDatabase(TEST_DB)
        del logging.getLogger("peewee_migrate").handlers[:]
        Router(migrate_db).run()
        migrate_db.close()
        self.db = SqliteQueueDatabase(TEST_DB)
        self.db.bind([User])

    def tearDown(self):
        # close() leaves the queue's writer thread running against the deleted file
        self.db.stop()

        if not self.db.is_closed():
            self.db.close()

        for file in TEST_DB_CLEANUPS:
            try:
                os.remove(file)
            except OSError:
                pass

    def test_collects_enrichments_genai_integrations_and_users(self):
        for username, role in (("a", "admin"), ("v", "viewer"), ("o", "operator")):
            User.create(
                username=username, role=role, password_hash="x", notification_tokens=[]
            )

        stats = {
            "embeddings": {
                "devices": {
                    "face_recognition": "OpenVINO GPU.0",
                    "semantic_search": "CUDA",
                }
            }
        }

        section = features.collect(make_context(make_config(CONFIG), stats))

        self.assertEqual(section.face_recognition.device, EnrichmentDevice.openvino_gpu)
        self.assertEqual(section.face_recognition.model_size, "large")
        self.assertIsNone(section.lpr.device)
        self.assertEqual(section.semantic_search.model, SemanticSearchModel.genai)
        self.assertIsNone(section.semantic_search.model_size)
        self.assertEqual(section.semantic_search.device, EnrichmentDevice.cuda)
        self.assertEqual(section.semantic_search.triggers, 1)
        self.assertEqual(section.genai.providers, {"ollama": 1})
        self.assertEqual(section.genai.roles, {"descriptions": 1, "embeddings": 1})
        self.assertEqual(section.birdseye.modes, ["motion", "alerts"])
        self.assertTrue(section.birdseye.restream)
        self.assertTrue(section.mqtt)
        self.assertTrue(section.proxy_auth)
        self.assertEqual(section.users, {"admin": 1, "viewer": 1, "custom": 1})
        self.assertEqual((section.camera_groups, section.profiles), (1, 0))
        self.assertFalse(section.plus_api_key)
        self.assertFalse(section.notifications)

    def test_camera_notifications_count_as_on(self):
        config = {
            **CONFIG,
            "cameras": {"front": {**FRONT_CAMERA, "notifications": {"enabled": True}}},
        }

        section = features.collect(make_context(make_config(config), {}))

        self.assertTrue(section.notifications)

    def test_disabled_features_report_no_settings(self):
        config = {
            "face_recognition": {"enabled": False, "model_size": "large"},
            "lpr": {"enabled": False, "model_size": "large"},
            "semantic_search": {"enabled": False, "model": "jinav2"},
            "audio_transcription": {"enabled": False, "model_size": "large"},
            "birdseye": {"enabled": False, "modes": ["motion"], "restream": True},
            "cameras": {
                "front": {**FRONT_CAMERA, "semantic_search": {"triggers": TRIGGERS}}
            },
        }

        section = features.collect(make_context(make_config(config)))

        self.assertIsNone(section.face_recognition.model_size)
        self.assertIsNone(section.lpr.model_size)
        self.assertIsNone(section.semantic_search.model)
        self.assertIsNone(section.semantic_search.model_size)
        self.assertEqual(section.semantic_search.triggers, 0)
        self.assertFalse(section.audio_transcription.enabled)
        self.assertIsNone(section.audio_transcription.model)
        self.assertIsNone(section.audio_transcription.model_size)
        self.assertIsNone(section.birdseye.modes)
        self.assertFalse(section.birdseye.restream)

    def test_enabled_features_report_default_settings(self):
        config = {
            "lpr": {"enabled": True},
            "semantic_search": {"enabled": True},
            "birdseye": {"enabled": True},
        }

        section = features.collect(make_context(make_config(config)))

        self.assertEqual(section.lpr.model_size, "small")
        self.assertEqual(section.semantic_search.model, SemanticSearchModel.jinav1)
        self.assertEqual(section.semantic_search.model_size, "small")
        self.assertEqual(section.birdseye.modes, ["all_objects"])

    def test_camera_transcription_counts_as_on(self):
        config = {
            "audio_transcription": {"model_size": "large"},
            "cameras": {"front": TRANSCRIBING_CAMERA},
        }

        section = features.collect(make_context(make_config(config)))

        self.assertTrue(section.audio_transcription.enabled)
        self.assertEqual(section.audio_transcription.model, "whisper")
        self.assertEqual(section.audio_transcription.model_size, "large")

    def test_disabled_cameras_are_left_out(self):
        config = {
            "semantic_search": {"enabled": True},
            "cameras": {
                "front": FRONT_CAMERA,
                "parked": {
                    **TRANSCRIBING_CAMERA,
                    "enabled": False,
                    "notifications": {"enabled": True},
                    "semantic_search": {"triggers": TRIGGERS},
                },
            },
        }

        section = features.collect(make_context(make_config(config)))

        self.assertFalse(section.audio_transcription.enabled)
        self.assertIsNone(section.audio_transcription.model_size)
        self.assertFalse(section.notifications)
        self.assertEqual(section.semantic_search.triggers, 0)

    def test_global_transcription_without_a_camera_counts_as_off(self):
        opted_out = {**TRANSCRIBING_CAMERA, "audio_transcription": {"enabled": False}}
        config = {
            "audio_transcription": {"enabled": True},
            "cameras": {"front": opted_out},
        }

        section = features.collect(make_context(make_config(config)))

        self.assertFalse(section.audio_transcription.enabled)
        self.assertIsNone(section.audio_transcription.model)

    def test_cameras_inherit_global_transcription(self):
        inheriting = {
            key: value
            for key, value in TRANSCRIBING_CAMERA.items()
            if key != "audio_transcription"
        }
        config = {
            "audio_transcription": {"enabled": True},
            "cameras": {"front": inheriting},
        }

        section = features.collect(make_context(make_config(config)))

        self.assertTrue(section.audio_transcription.enabled)
        self.assertEqual(section.audio_transcription.model_size, "small")

    def test_genai_transcription_has_no_model_size(self):
        config = {
            "genai": {
                "cloud": {
                    "provider": "openai",
                    "model": "whisper-1",
                    "api_key": "x",
                    "roles": ["transcribe"],
                }
            },
            "audio_transcription": {"model": "cloud"},
            "cameras": {"front": TRANSCRIBING_CAMERA},
        }

        section = features.collect(make_context(make_config(config)))

        self.assertEqual(section.audio_transcription.model, "genai")
        self.assertIsNone(section.audio_transcription.model_size)


class TestFeatureMappings(unittest.TestCase):
    def test_enrichment_device_labels(self):
        cases = {
            "CPU": EnrichmentDevice.cpu,
            "MIGraphX": EnrichmentDevice.migraphx,
            "OpenVINO NPU": EnrichmentDevice.openvino_npu,
            "OpenVINO GPU.0,CPU": EnrichmentDevice.openvino_gpu,
            "OpenVINO (CPU)": EnrichmentDevice.openvino_cpu,
            "OpenVINO": EnrichmentDevice.other,
            "CoreML": EnrichmentDevice.other,
        }

        for label, device in cases.items():
            with self.subTest(label=label):
                self.assertEqual(features.enrichment_device(label), device)

        self.assertIsNone(features.enrichment_device(None))

    def test_models_named_after_a_provider_are_genai(self):
        self.assertEqual(features.semantic_model("jinav2"), SemanticSearchModel.jinav2)
        self.assertEqual(
            features.semantic_model("my-ollama"), SemanticSearchModel.genai
        )
        self.assertIsNone(features.semantic_model(None))
        self.assertEqual(features.transcription_model("openai"), "genai")
