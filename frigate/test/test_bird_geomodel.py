"""Test the bird classification geomodel helpers."""

import datetime
import unittest

from frigate.config.classification import BirdGeomodelConfig
from frigate.data_processing.real_time.bird import (
    geomodel_week,
    map_classifier_to_geomodel,
    normalize_scientific_name,
)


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


if __name__ == "__main__":
    unittest.main()
