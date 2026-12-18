"""Test the bird classification geomodel helpers."""

import datetime
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

import numpy as np

import frigate.data_processing.real_time.bird as bird_module
from frigate.config.classification import BirdGeomodelConfig
from frigate.data_processing.real_time.bird import (
    BirdRealTimeProcessor,
    geomodel_week,
    map_classifier_to_geomodel,
    normalize_scientific_name,
)
from frigate.util import downloader as downloader_module


class TestGeomodelWeek(unittest.TestCase):
    def test_first_week_of_january(self):
        self.assertEqual(geomodel_week(datetime.date(2025, 1, 1)), 1)

    def test_late_january_is_fifth_week(self):
        self.assertEqual(geomodel_week(datetime.date(2025, 1, 31)), 5)

    def test_mid_year(self):
        self.assertEqual(geomodel_week(datetime.date(2025, 6, 1)), 21)

    def test_december_clamps_to_last_week(self):
        self.assertEqual(geomodel_week(datetime.date(2025, 12, 31)), 48)

    def test_last_day_of_each_quarter(self):
        self.assertEqual(geomodel_week(datetime.date(2025, 3, 31)), 13)
        self.assertEqual(geomodel_week(datetime.date(2025, 6, 30)), 24)
        self.assertEqual(geomodel_week(datetime.date(2025, 9, 30)), 36)


class TestNormalizeScientificName(unittest.TestCase):
    def test_lowercase_and_whitespace(self):
        self.assertEqual(normalize_scientific_name("Parus  major"), "parus major")

    def test_underscores_become_spaces(self):
        self.assertEqual(normalize_scientific_name("Parus_major"), "parus major")

    def test_strip_outer_whitespace(self):
        self.assertEqual(normalize_scientific_name("  Corvus corax  "), "corvus corax")


class TestMapClassifierToGeomodel(unittest.TestCase):
    def setUp(self) -> None:
        # labels.txt ships "id<TAB>scientific<TAB>common" in output order
        self.species_index = {
            "parus major": 0,
            "turdus merula": 1,
            "columba livia": 2,
            "larus argentatus": 3,
        }
        self.common_index = {
            "great tit": 0,
            "common blackbird": 1,
            "rock pigeon": 2,
            "herring gull": 3,
        }

    def test_exact_scientific_match(self):
        mapping = map_classifier_to_geomodel(
            {0: "Parus major"}, {0: "Great Tit"}, self.species_index, self.common_index
        )
        self.assertEqual(mapping, {0: 0})

    def test_binomial_fallback_for_subspecies(self):
        mapping = map_classifier_to_geomodel(
            {0: "Larus argentatus smithsonianus"},
            {0: "American Herring Gull"},
            self.species_index,
            self.common_index,
        )
        self.assertEqual(mapping, {0: 3})

    def test_outdated_taxonomy_without_common_name_stays_unmapped(self):
        # the classifier uses an old scientific name and the geomodel knows
        # this species under a different common name, so nothing matches
        mapping = map_classifier_to_geomodel(
            {0: "Accipiter cooperii"},
            {0: "Cooper's Hawk"},
            self.species_index,
            self.common_index,
        )
        self.assertNotIn(0, mapping)

    def test_common_name_used_when_scientific_unknown(self):
        mapping = map_classifier_to_geomodel(
            {0: "Not a bird at all"},
            {0: "Rock Pigeon"},
            self.species_index,
            self.common_index,
        )
        self.assertEqual(mapping, {0: 2})

    def test_unknown_species_stays_unmapped(self):
        mapping = map_classifier_to_geomodel(
            {0: "Buteo galapagoensis"},
            {0: "Galapagos Hawk"},
            self.species_index,
            self.common_index,
        )
        self.assertEqual(mapping, {})

    def test_unmapped_species_passes_filter(self):
        # no mapping entry for an id must be interpreted as "no filtering"
        mapping = map_classifier_to_geomodel(
            {0: "Parus major", 1: "Unknown weirdus"},
            {0: "Great Tit", 1: "Unknown Weirdus"},
            self.species_index,
            self.common_index,
        )
        self.assertEqual(mapping, {0: 0})

    def test_missing_common_name_does_not_crash(self):
        mapping = map_classifier_to_geomodel(
            {0: "Parus major"}, {}, self.species_index, self.common_index
        )
        self.assertEqual(mapping, {0: 0})


class TestBirdGeomodelConfig(unittest.TestCase):
    def test_disabled_without_coordinates_is_valid(self):
        config = BirdGeomodelConfig()
        self.assertFalse(config.enabled)

    def test_enabled_requires_both_coordinates(self):
        with self.assertRaises(ValueError):
            BirdGeomodelConfig(enabled=True)

        with self.assertRaises(ValueError):
            BirdGeomodelConfig(enabled=True, latitude=50.83)

        with self.assertRaises(ValueError):
            BirdGeomodelConfig(enabled=True, longitude=12.92)

    def test_enabled_with_coordinates_is_valid(self):
        config = BirdGeomodelConfig(enabled=True, latitude=50.83, longitude=12.92)
        self.assertEqual(config.latitude, 50.83)
        self.assertEqual(config.threshold, 0.03)

    def test_coordinate_bounds(self):
        BirdGeomodelConfig(enabled=True, latitude=-90.0, longitude=-180.0)
        BirdGeomodelConfig(enabled=True, latitude=90.0, longitude=180.0)

        from pydantic import ValidationError

        with self.assertRaises(ValidationError):
            BirdGeomodelConfig(enabled=True, latitude=95.0, longitude=12.92)

        with self.assertRaises(ValidationError):
            BirdGeomodelConfig(enabled=True, latitude=50.83, longitude=-181.0)


class _FakeGeomodelSession:
    """Minimal geomodel session: scores are returned in species order."""

    def __init__(self, scores: list[float]):
        self.scores = np.asarray(scores, dtype=np.float32)
        self.calls = 0

    def get_inputs(self):
        return [_NamedInput("input")]

    def run(self, _, feeds):
        self.calls += 1
        return [self.scores.reshape(1, -1)]


class _NamedInput:
    def __init__(self, name: str):
        self.name = name


class _FakeInterpreter:
    """Minimal tflite interpreter returning a fixed classification."""

    def __init__(self, best_id: int, best_score: float = 0.95, classes: int = 965):
        self.best_id = best_id
        self.probs = np.full(classes, 0.0001, dtype=np.float32)
        self.probs[best_id] = best_score

    def get_input_details(self):
        return [{}]

    def get_output_details(self):
        return [{}]

    def set_tensor(self, _, __):
        pass

    def invoke(self):
        pass

    def get_tensor(self, _):
        return self.probs.reshape(1, -1)


def make_processor(
    enabled: bool, session: _FakeGeomodelSession | None, threshold: float = 0.03
) -> Any:
    """Build a BirdRealTimeProcessor without touching models on disk."""
    proc = BirdRealTimeProcessor.__new__(BirdRealTimeProcessor)
    proc.labelmap = {42: "Test Bird"}
    proc.scientific_labels = {42: "Turdus merula"}
    proc.tensor_input_details = [{"index": 0}]
    proc.tensor_output_details = [{"index": 0}]
    proc.detected_birds = {}
    proc.geomodel_session = session
    proc.geomodel_species_index = {}
    proc.species_to_geomodel = {42: 7}
    proc.geomodel_cache = None
    proc.geomodel_unavailable_logged = False
    proc.geomodel_build_lock = threading.Lock()
    proc.geomodel_downloader = None
    proc.geomodel_files = {
        "geomodel.onnx": "https://example/geomodel.onnx",
        "geomodel_labels.txt": "https://example/geomodel_labels.txt",
    }
    proc.model_files = dict(proc.geomodel_files)
    config = SimpleNamespace()
    config.classification = SimpleNamespace()
    config.classification.bird = SimpleNamespace(
        threshold=0.9,
        geomodel=SimpleNamespace(
            enabled=enabled,
            latitude=50.83,
            longitude=12.92,
            threshold=threshold,
        ),
    )
    proc.config = config
    return proc


class TestBirdGeomodelFilterDecisions(unittest.TestCase):
    def test_mapped_species_above_threshold_is_accepted(self):
        session = _FakeGeomodelSession([0.0] * 7 + [0.5])
        proc = make_processor(enabled=True, session=session)
        self.assertTrue(proc.geomodel_allows(42))

    def test_mapped_species_below_threshold_is_rejected(self):
        session = _FakeGeomodelSession([0.0] * 7 + [0.001])
        proc = make_processor(enabled=True, session=session)
        self.assertFalse(proc.geomodel_allows(42))

    def test_unmapped_species_passes_filter(self):
        session = _FakeGeomodelSession([0.0, 0.0])
        proc = make_processor(enabled=True, session=session)
        proc.species_to_geomodel = {}
        self.assertTrue(proc.geomodel_allows(42))

    def test_unavailable_model_withholds_all_species(self):
        proc = make_processor(enabled=True, session=None)
        self.assertFalse(proc.geomodel_allows(42))
        # the withheld state is logged once, not per frame
        self.assertFalse(proc.geomodel_allows(42))
        self.assertTrue(proc.geomodel_unavailable_logged)

    def test_prediction_cached_until_location_changes(self):
        session = _FakeGeomodelSession([0.1] + [0.0] * 7)
        proc = make_processor(enabled=True, session=session)

        proc.geomodel_allows(42)
        proc.geomodel_allows(42)
        self.assertEqual(session.calls, 1)

        proc.config.classification.bird.geomodel.longitude = 13.0
        proc.geomodel_allows(42)
        self.assertEqual(session.calls, 2)


class TestBirdProcessorProcessFrame(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((336, 224), dtype=np.uint8)
        self.obj_data = {"label": "bird", "id": "obj-1", "box": [5, 5, 100, 100]}

    def test_filtered_in_species_publishes_sub_label(self):
        proc = make_processor(
            enabled=True, session=_FakeGeomodelSession([0.0] * 7 + [0.5])
        )
        proc.interpreter = _FakeInterpreter(best_id=42)
        published = []
        proc.sub_label_publisher = SimpleNamespace(
            publish=lambda data, _: published.append(data)
        )

        proc.process_frame(self.obj_data, self.frame.copy())

        self.assertEqual(len(published), 1)
        obj_id, label, score = published[0]
        self.assertEqual(obj_id, "obj-1")
        # the sub label is the language neutral scientific name
        self.assertEqual(label, proc.scientific_labels[42])
        # the processor normalizes raw interpreter outputs before publishing
        expected = round(
            _FakeInterpreter(42).probs[42] / _FakeInterpreter(42).probs.sum(), 2
        )
        self.assertEqual(score, expected)
        self.assertEqual(proc.detected_birds["obj-1"], expected)

    def test_filtered_out_species_does_not_publish(self):
        proc = make_processor(
            enabled=True, session=_FakeGeomodelSession([0.0] * 7 + [0.001])
        )
        proc.interpreter = _FakeInterpreter(best_id=42)
        published = []
        proc.sub_label_publisher = SimpleNamespace(
            publish=lambda data, _: published.append(data)
        )

        proc.process_frame(self.obj_data, self.frame.copy())

        self.assertEqual(published, [])
        self.assertNotIn("obj-1", proc.detected_birds)

    def test_ignored_and_low_confidence_labels_never_publish(self):
        session = _FakeGeomodelSession([0.0] * 7 + [0.5])
        proc = make_processor(enabled=True, session=session)
        proc.interpreter = _FakeInterpreter(best_id=42)
        published = []
        proc.sub_label_publisher = SimpleNamespace(
            publish=lambda data, _: published.append(data)
        )

        # non-bird labels are skipped before classification runs
        proc.process_frame(
            {"label": "person", "id": "obj-1", "box": [5, 5, 100, 100]},
            self.frame.copy(),
        )
        self.assertEqual(published, [])

        # a classification below the classifier threshold is dropped before
        # the geomodel is even consulted
        proc.interpreter = _FakeInterpreter(best_id=42, best_score=0.5)
        proc.process_frame(self.obj_data, self.frame.copy())
        self.assertEqual(published, [])
        self.assertEqual(session.calls, 0)


class TestBirdProcessorRuntimeConfig(unittest.TestCase):
    def _payload(self, enabled: bool) -> Any:
        return SimpleNamespace(
            bird=SimpleNamespace(
                geomodel=SimpleNamespace(
                    enabled=enabled, latitude=50.83, longitude=12.92, threshold=0.03
                )
            )
        )

    def test_enabling_without_files_starts_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            bird_module.MODEL_CACHE_DIR = tmp
            proc = make_processor(enabled=False, session=None)
            downloads = []

            with mock.patch.object(downloader_module, "ModelDownloader") as fake:
                fake.return_value = SimpleNamespace(
                    ensure_model_files=lambda: downloads.append(
                        fake.call_args.kwargs["file_names"]
                    )
                )
                proc.update_config("config/classification", self._payload(True))

            self.assertEqual(len(downloads), 1)
            self.assertEqual(downloads[0], ["geomodel.onnx", "geomodel_labels.txt"])
            self.assertIsNone(proc.geomodel_session)
            # the processor stays usable but the filter stays inactive
            self.assertFalse(proc.geomodel_allows(42))

    def test_enabling_with_existing_files_builds_geomodel(self):
        with tempfile.TemporaryDirectory() as tmp:
            bird_module.MODEL_CACHE_DIR = tmp
            bird_dir = os.path.join(tmp, "bird")
            os.makedirs(bird_dir)
            for name in ("geomodel.onnx", "geomodel_labels.txt"):
                open(os.path.join(bird_dir, name), "w").close()
            proc = make_processor(enabled=False, session=None)
            built = []

            with mock.patch.object(
                BirdRealTimeProcessor,
                "_BirdRealTimeProcessor__build_geomodel",
                lambda self: built.append(self),
            ):
                proc.update_config("config/classification", self._payload(True))

            self.assertEqual(len(built), 1)

    def test_disabled_update_does_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            bird_module.MODEL_CACHE_DIR = tmp
            proc = make_processor(enabled=False, session=None)
            built = []

            with mock.patch.object(
                BirdRealTimeProcessor,
                "_BirdRealTimeProcessor__build_geomodel",
                lambda self: built.append(self),
            ):
                proc.update_config("config/classification", self._payload(False))

            self.assertEqual(built, [])

    def test_save_while_download_running_keeps_single_downloader(self):
        proc = make_processor(enabled=False, session=None)
        alive_thread = mock.Mock()
        alive_thread.is_alive.return_value = True
        proc.geomodel_downloader = SimpleNamespace(download_thread=alive_thread)
        started = []

        with mock.patch.object(downloader_module, "ModelDownloader") as fake:
            fake.return_value = SimpleNamespace(
                ensure_model_files=lambda: started.append(True)
            )
            proc.update_config("config/classification", self._payload(True))

        fake.assert_not_called()
        # the existing downloader reference is kept untouched
        self.assertEqual(started, [])

    def test_failed_download_allows_retry_on_next_update(self):
        proc = make_processor(enabled=False, session=None)
        dead_thread = mock.Mock()
        dead_thread.is_alive.return_value = False
        proc.geomodel_downloader = SimpleNamespace(download_thread=dead_thread)
        started = []

        with mock.patch.object(downloader_module, "ModelDownloader") as fake:
            fake.return_value = SimpleNamespace(
                ensure_model_files=lambda: started.append(True)
            )
            proc.update_config("config/classification", self._payload(True))

        fake.assert_called_once()
        self.assertEqual(started, [1])

    def test_loaded_session_is_not_rebuilt_by_second_callback(self):
        proc = make_processor(enabled=False, session=None)
        session = _FakeGeomodelSession([0.0] * 7 + [0.5])
        proc.geomodel_session = session
        built = []

        with mock.patch.object(
            BirdRealTimeProcessor,
            "_BirdRealTimeProcessor__build_geomodel",
            lambda self: built.append(self),
        ):
            proc._BirdRealTimeProcessor__attempt_build_geomodel()

        self.assertEqual(built, [])
        self.assertIs(proc.geomodel_session, session)

    def test_scoring_survives_cache_clear_during_rebuild(self):
        scores = [0.0] * 7 + [0.9]
        session = _FakeGeomodelSession(scores)
        proc = make_processor(enabled=True, session=session)
        score = proc._BirdRealTimeProcessor__geomodel_score

        # first call primes the cache, the second call reuses it
        self.assertAlmostEqual(score(42), 0.9, places=3)
        self.assertEqual(session.calls, 1)

        # simulate a rebuild clearing the cache right before the score
        # reads it: the in flight call must not fail on the snapshot
        cache = proc.geomodel_cache
        proc.geomodel_cache = None
        self.assertIsInstance(cache, tuple)

        self.assertAlmostEqual(
            proc._BirdRealTimeProcessor__geomodel_score(42), 0.9, places=3
        )
        self.assertEqual(session.calls, 2)


if __name__ == "__main__":
    unittest.main()
