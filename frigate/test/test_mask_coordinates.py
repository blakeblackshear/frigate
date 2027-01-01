"""Tests for mask coordinate normalization and rasterization."""

import gc
import pickle
import unittest
import weakref
from itertools import product

import numpy as np

from frigate.config import FrigateConfig
from frigate.config.config import RuntimeFilterConfig, RuntimeMotionConfig


class TestMaskCoordinates(unittest.TestCase):
    def test_relative_coordinate_precision(self):
        cases = (
            ("0.000,0.000,{edge},0.000,{edge},0.400,0.000,0.400", slice(0, 41)),
            ("0.000,0.700,{edge},0.700,{edge},{edge},0.000,{edge}", slice(70, 100)),
        )
        for config_type, (template, rows), edge, as_list in product(
            (RuntimeMotionConfig, RuntimeFilterConfig),
            cases,
            ("1", "1.0", "1.00", "1.000", "1.000000"),
            (False, True),
        ):
            coordinates = template.format(edge=edge)
            if as_list:
                coordinates = [coordinates]
            with self.subTest(
                config_type=config_type.__name__, coordinates=coordinates
            ):
                config = config_type(
                    frame_shape=(100, 200),
                    mask={"test_mask": {"coordinates": coordinates}},
                )
                expected = np.full((100, 200), 255, dtype=np.uint8)
                expected[rows] = 0

                np.testing.assert_array_equal(config.rasterized_mask, expected)
                self.assertEqual(config.mask["test_mask"].coordinates, coordinates)

    def test_pixel_coordinates(self):
        pixel_mask = "0,0,200,0,200,40,0,40"
        relative_mask = "0.000,0.700,1.000,0.700,1.000,1.000,0.000,1.000"
        for config_type, coordinates in product(
            (RuntimeMotionConfig, RuntimeFilterConfig),
            (pixel_mask, [pixel_mask], [pixel_mask, relative_mask]),
        ):
            with self.subTest(
                config_type=config_type.__name__, coordinates=coordinates
            ):
                config = config_type(
                    frame_shape=(100, 200),
                    mask={"test_mask": {"coordinates": coordinates}},
                )
                expected = np.full((100, 200), 255, dtype=np.uint8)
                expected[:41] = 0
                if isinstance(coordinates, list) and len(coordinates) == 2:
                    expected[70:] = 0

                np.testing.assert_array_equal(config.rasterized_mask, expected)


class TestSharedObjectMasks(unittest.TestCase):
    MASK = "0.000,0.000,0.500,0.000,0.500,0.500"
    OTHER_MASK = "0.600,0.600,0.900,0.600,0.900,0.900"

    def _filter(self, coordinates: str, frame_shape=(100, 200)) -> RuntimeFilterConfig:
        return RuntimeFilterConfig(
            frame_shape=frame_shape,
            mask={"test_mask": {"coordinates": coordinates}},
        )

    def _camera_filters(self) -> dict[str, RuntimeFilterConfig]:
        config = FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "objects": {"filters": {"person": {"min_score": 0.6}, "dog": {}}},
                "cameras": {
                    "back": {
                        "ffmpeg": {
                            "inputs": [{"path": "rtsp://10.0.0.1", "roles": ["detect"]}]
                        },
                        "detect": {"width": 200, "height": 100},
                        "objects": {
                            "track": ["person"],
                            "mask": {"all": {"coordinates": self.MASK}},
                            "filters": {
                                "dog": {
                                    "mask": {"dog": {"coordinates": self.OTHER_MASK}}
                                }
                            },
                        },
                    }
                },
            }
        )
        return config.cameras["back"].objects.filters

    def test_camera_filters_share_one_mask(self):
        filters = self._camera_filters()
        person = filters["person"].rasterized_mask

        for label in filters.keys() - {"dog"}:
            self.assertIs(filters[label].rasterized_mask, person, label)

        # the dog filter adds a mask of its own
        self.assertEqual(person[70, 150], 255)
        self.assertEqual(filters["dog"].rasterized_mask[70, 150], 0)

    def test_sharing_survives_pickling(self):
        filters = pickle.loads(pickle.dumps(self._camera_filters()))

        self.assertIs(
            filters["person"].rasterized_mask, filters["face"].rasterized_mask
        )

    def test_different_masks_are_not_shared(self):
        mask = self._filter(self.MASK).rasterized_mask

        self.assertIsNot(self._filter(self.OTHER_MASK).rasterized_mask, mask)
        self.assertEqual(
            self._filter(self.MASK, (50, 80)).rasterized_mask.shape, (50, 80)
        )

    def test_filters_with_a_common_mask_keep_their_own(self):
        dog, cat = (
            RuntimeFilterConfig(
                frame_shape=(100, 200),
                mask={
                    "own": {"coordinates": own},
                    "global_all": {"coordinates": self.MASK},
                },
            ).rasterized_mask
            for own in (self.OTHER_MASK, "0.000,0.600,0.300,0.600,0.300,0.900")
        )

        # inside the dog mask, the cat mask, and the mask both have
        points = ([65, 65, 10], [170, 50, 80])
        self.assertEqual(dog[points].tolist(), [0, 255, 0])
        self.assertEqual(cat[points].tolist(), [255, 0, 0])

    def test_shared_mask_is_read_only(self):
        with self.assertRaises(ValueError):
            self._filter(self.MASK).rasterized_mask[0, 0] = 1

    def test_unused_mask_is_freed(self):
        config = self._filter(self.MASK)
        mask = weakref.ref(config.rasterized_mask)

        del config
        gc.collect()

        self.assertIsNone(mask())
