"""Handle processing images to classify birds."""

import datetime
import logging
import os
from typing import Any

import cv2
import numpy as np

from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataTypeEnum,
)
from frigate.config import BirdNameLanguageEnum, FrigateConfig
from frigate.const import MODEL_CACHE_DIR
from frigate.log import suppress_stderr_during
from frigate.util.image import calculate_region

from ..types import DataProcessorMetrics
from .api import RealTimeProcessorApi

try:
    from tflite_runtime.interpreter import Interpreter
except ModuleNotFoundError:
    from ai_edge_litert.interpreter import Interpreter

logger = logging.getLogger(__name__)

# German species names from the iNaturalist label map, copied into the
# container image next to the audio label map at build time
BIRD_LABELMAP_DE_PATH = "/bird-labelmap-de.txt"

# Geomodel files from the BirdNET project (https://github.com/birdnet-team/geomodel).
# Maps (lat, lon, week) to per-species occurrence probabilities for the BirdNET
# taxonomy. Files are fetched from the v4.0 release.
GEOMODEL_WEEKS_PER_YEAR = 48


def geomodel_week(date: datetime.date) -> int:
    """Convert a date to the geomodel week (1-48, four weeks per month)."""
    return min((date.month * 4 - 3) + int(date.day / 7.6), GEOMODEL_WEEKS_PER_YEAR)


def normalize_scientific_name(name: str) -> str:
    """Normalize a scientific name for comparison between label maps."""
    return " ".join(name.replace("_", " ").lower().split())


def map_classifier_to_geomodel(
    scientific_labels: dict[int, str],
    common_labels: dict[int, str],
    species_index: dict[str, int],
    common_index: dict[str, int],
) -> dict[int, int]:
    """Map classifier labels onto geomodel species ids.

    Tries the normalized scientific name first, then falls back to the
    binomial for subspecies entries like "Larus argentatus smithsonianus",
    and finally to the common name to cover classifier labels that use an
    outdated taxonomy. Species that do not appear in the geomodel are left
    unmapped so their classifications pass the geographic filter.
    """
    mapping: dict[int, int] = {}

    for label_id, scientific in scientific_labels.items():
        normalized = normalize_scientific_name(scientific)
        geomodel_id = species_index.get(normalized)

        if geomodel_id is None and " " in normalized:
            geomodel_id = species_index.get(" ".join(normalized.split()[:2]))

        if geomodel_id is None:
            geomodel_id = common_index.get(
                normalize_scientific_name(common_labels.get(label_id, ""))
            )

        if geomodel_id is not None:
            mapping[label_id] = geomodel_id

    return mapping


class BirdRealTimeProcessor(RealTimeProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        sub_label_publisher: EventMetadataPublisher,
        metrics: DataProcessorMetrics,
    ):
        super().__init__(config, metrics)
        self.interpreter: Interpreter | None = None
        self.sub_label_publisher = sub_label_publisher
        self.tensor_input_details: list[dict[str, Any]] | None = None
        self.tensor_output_details: list[dict[str, Any]] | None = None
        self.detected_birds: dict[str, float] = {}
        self.labelmap: dict[int, str] = {}
        self.scientific_labels: dict[int, str] = {}

        # geomodel state, populated in __build_geomodel
        self.geomodel_session = None
        self.geomodel_species_index: dict[str, int] = {}
        self.species_to_geomodel: dict[int, int] = {}
        # cached ((week, latitude, longitude), per-species scores) prediction
        self.geomodel_cache: tuple[tuple[int, float, float], np.ndarray] | None = None
        self.geomodel_unavailable_logged = False

        GITHUB_RAW_ENDPOINT = os.environ.get(
            "GITHUB_RAW_ENDPOINT", "https://raw.githubusercontent.com"
        )
        download_path = os.path.join(MODEL_CACHE_DIR, "bird")
        geomodel_base = os.environ.get(
            "BIRD_GEOMODEL_ENDPOINT",
            "https://github.com/birdnet-team/geomodel/releases/download/v4.0",
        )
        self.model_files = {
            "bird.tflite": f"{GITHUB_RAW_ENDPOINT}/google-coral/test_data/master/mobilenet_v2_1.0_224_inat_bird_quant.tflite",
            "birdmap.txt": f"{GITHUB_RAW_ENDPOINT}/google-coral/test_data/master/inat_bird_labels.txt",
        }
        # the geomodel is optional and only downloaded when it is enabled
        self.geomodel_files = {
            "geomodel.onnx": f"{geomodel_base}/BirdNET%2B_Geomodel_V4.0_Global_17K_INT8.onnx",
            "geomodel_labels.txt": f"{geomodel_base}/BirdNET%2B_Geomodel_V4.0_Global_17K_Labels.txt",
        }

        if self.config.classification.bird.geomodel.enabled:
            self.model_files.update(self.geomodel_files)

        if not all(
            os.path.exists(os.path.join(download_path, n))
            for n in self.model_files.keys()
        ):
            # conditionally import ModelDownloader
            from frigate.util.downloader import ModelDownloader

            self.downloader = ModelDownloader(
                model_name="bird",
                download_path=download_path,
                file_names=list(self.model_files.keys()),
                download_func=self.__download_models,
                complete_func=self.__build_detector,
            )
            self.downloader.ensure_model_files()
        else:
            self.__build_detector()

    def __download_models(self, path: str) -> None:
        try:
            file_name = os.path.basename(path)

            # conditionally import ModelDownloader
            from frigate.util.downloader import ModelDownloader

            ModelDownloader.download_from_url(self.model_files[file_name], path)
        except Exception as e:
            logger.error(f"Failed to download {path}: {e}")

    def __build_detector(self) -> None:
        # Suppress TFLite delegate creation messages that bypass Python logging
        with suppress_stderr_during("tflite_interpreter_init"):
            self.interpreter = Interpreter(
                model_path=os.path.join(MODEL_CACHE_DIR, "bird/bird.tflite"),
                num_threads=2,
            )
            self.interpreter.allocate_tensors()
        self.tensor_input_details = self.interpreter.get_input_details()
        self.tensor_output_details = self.interpreter.get_output_details()

        i = 0

        # label lines are "Scientific name (Common name)", except the final
        # "background" line; the common name is what gets published as the
        # sub label while the scientific name feeds the geomodel mapping
        with open(os.path.join(MODEL_CACHE_DIR, "bird/birdmap.txt")) as f:
            line = f.readline()
            while line:
                start = line.find("(")
                end = line.find(")")
                self.labelmap[i] = line[start + 1 : end]

                if start != -1:
                    self.scientific_labels[i] = line[:start].strip()

                i += 1
                line = f.readline()

        self.english_labelmap = dict(self.labelmap)
        self.__apply_name_language()

        geomodel_config = self.config.classification.bird.geomodel

        if not geomodel_config.enabled:
            return

        if not all(
            os.path.exists(os.path.join(MODEL_CACHE_DIR, "bird", name))
            for name in self.geomodel_files
        ):
            logger.warning(
                "Bird geomodel files are missing, the geographic filter stays inactive until the download completes"
            )
            return

        self.__attempt_build_geomodel()

    def __attempt_build_geomodel(self) -> None:
        """Load the geomodel without breaking the bird classifier on failure.

        A failed geomodel load (missing or corrupt files, missing runtime)
        must not take down the shared enrichment processor, so failures only
        leave the session unset and the filter is treated as unavailable.
        """
        try:
            self.__build_geomodel()
        except Exception:
            logger.exception(
                "Failed to load bird geomodel, the geographic filter stays inactive"
            )

    def __apply_name_language(self) -> None:
        """Switch the published sub label names to the configured language.

        English stays the default and uses the classifier label map as
        before, so existing sub label values are unchanged. The German
        label map is index aligned to the classifier labels and keeps the
        English name for species without a German translation.
        """
        self.labelmap = dict(self.english_labelmap)

        if self.config.classification.bird.name_language != BirdNameLanguageEnum.de:
            return

        if not os.path.exists(BIRD_LABELMAP_DE_PATH):
            logger.warning(
                "German bird labelmap is not available in this environment, bird sub labels stay in English"
            )
            return

        with open(BIRD_LABELMAP_DE_PATH) as f:
            line = f.readline()
            i = 0
            while line:
                start = line.find("(")
                end = line.find(")")

                if start != -1 and end > start:
                    german = line[start + 1 : end].strip()

                    # an empty translation marks a species without a German
                    # name, so keep the English label for it
                    if german:
                        self.labelmap[i] = german

                i += 1
                line = f.readline()

        translated = sum(
            1
            for i, english in self.english_labelmap.items()
            if self.labelmap.get(i, english) != english
        )
        logger.info(
            "Publishing bird sub labels in German, %s of %s species translated",
            translated,
            len(self.scientific_labels),
        )

    def __build_geomodel(self) -> None:
        """Load the geomodel and map the classifier labels onto its species."""
        cache_dir = os.path.join(MODEL_CACHE_DIR, "bird")

        labels_path = os.path.join(cache_dir, "geomodel_labels.txt")
        species_index: dict[str, int] = {}
        common_index: dict[str, int] = {}

        with open(labels_path) as f:
            for line in f:
                columns = line.rstrip("\n").split("\t")

                if len(columns) < 2:
                    continue

                geomodel_id = len(species_index)
                species_index[normalize_scientific_name(columns[1])] = geomodel_id

                if len(columns) >= 3:
                    common_index.setdefault(
                        normalize_scientific_name(columns[2]), geomodel_id
                    )

        # the mapping must always match on the English common names, the
        # display language of the label map does not change the taxonomy
        mapping = map_classifier_to_geomodel(
            self.scientific_labels,
            self.english_labelmap,
            species_index,
            common_index,
        )

        self.geomodel_species_index = species_index
        self.species_to_geomodel = mapping

        import onnxruntime

        session = onnxruntime.InferenceSession(
            os.path.join(cache_dir, "geomodel.onnx"),
            providers=["CPUExecutionProvider"],
        )
        self.geomodel_session = session
        self.geomodel_cache = None
        logger.info(
            "Loaded bird geomodel with %s species, %s classifier species mapped",
            len(species_index),
            len(mapping),
        )

    def __geomodel_score(self, label_id: int) -> float | None:
        """Get the geomodel probability for a classifier species, or None."""
        if not self.geomodel_session:
            return None

        geomodel_id = self.species_to_geomodel.get(label_id)

        if geomodel_id is None:
            return None

        geomodel_config = self.config.classification.bird.geomodel
        latitude = geomodel_config.latitude
        longitude = geomodel_config.longitude

        week = geomodel_week(datetime.datetime.now().date())

        # cache the full prediction per (week, location) so a runtime
        # location change is picked up immediately
        cache_key = (week, latitude, longitude)

        if not self.geomodel_cache or self.geomodel_cache[0] != cache_key:
            model_input = np.array([[latitude, longitude, week]], dtype=np.float32)
            input_name = self.geomodel_session.get_inputs()[0].name
            scores: np.ndarray = self.geomodel_session.run(
                None, {input_name: model_input}
            )[0][0]
            self.geomodel_cache = (cache_key, scores)
            logger.debug("Refreshed bird geomodel scores for week %s", week)

        return float(self.geomodel_cache[1][geomodel_id])

    def geomodel_allows(self, best_id: int) -> bool:
        """Decide whether the geomodel filter allows a classification to publish.

        Returns True for species that pass the filter, False for species
        rejected by their predicted occurrence probability. While the
        enabled geomodel is not available (download still running or a
        failed load), every classification is withheld: users who enabled
        the filter expect implausible species to be suppressed, so
        publishing unfiltered results would silently defeat that choice.
        Species the classifier cannot map onto the geomodel taxonomy always
        pass so an outdated taxonomy never suppresses plausible birds.
        """
        geomodel_config = self.config.classification.bird.geomodel

        if not self.geomodel_session:
            if not self.geomodel_unavailable_logged:
                logger.warning(
                    "Bird geomodel is enabled but not loaded yet, bird sub labels are withheld until it is available"
                )
                self.geomodel_unavailable_logged = True
            return False

        geomodel_score = self.__geomodel_score(best_id)

        if geomodel_score is not None and geomodel_score < geomodel_config.threshold:
            logger.debug(
                f"Species {self.labelmap[best_id]} has geomodel score {round(geomodel_score, 3)} at this location and week, dropping classification"
            )
            return False

        return True

    def process_frame(self, obj_data: dict[str, Any], frame: np.ndarray) -> None:
        if (
            not self.interpreter
            or not self.tensor_input_details
            or not self.tensor_output_details
        ):
            return

        if obj_data["label"] != "bird":
            return

        x, y, x2, y2 = calculate_region(
            frame.shape,
            obj_data["box"][0],
            obj_data["box"][1],
            obj_data["box"][2],
            obj_data["box"][3],
            int(
                max(
                    obj_data["box"][1] - obj_data["box"][0],
                    obj_data["box"][3] - obj_data["box"][2],
                )
                * 1.1
            ),
            1.0,
        )

        rgb = cv2.cvtColor(frame, cv2.COLOR_YUV2RGB_I420)
        input = rgb[
            y:y2,
            x:x2,
        ]

        if input.shape != (224, 224):
            try:
                input = cv2.resize(input, (224, 224))
            except Exception:
                logger.warning("Failed to resize image for bird classification")
                return

        input = np.expand_dims(input, axis=0)
        self.interpreter.set_tensor(self.tensor_input_details[0]["index"], input)
        self.interpreter.invoke()
        res: np.ndarray = self.interpreter.get_tensor(
            self.tensor_output_details[0]["index"]
        )[0]
        probs = res / res.sum(axis=0)
        best_id = int(np.argmax(probs))

        if best_id == 964:
            logger.debug("No bird classification was detected.")
            return

        score = round(probs[best_id], 2)

        if score < self.config.classification.bird.threshold:
            logger.debug(f"Score {score} is not above required threshold")
            return

        geomodel_config = self.config.classification.bird.geomodel

        if geomodel_config.enabled and not self.geomodel_allows(best_id):
            return

        previous_score = self.detected_birds.get(obj_data["id"], 0.0)

        if score <= previous_score:
            logger.debug(f"Score {score} is worse than previous score {previous_score}")
            return

        self.sub_label_publisher.publish(
            (obj_data["id"], self.labelmap[best_id], score),
            EventMetadataTypeEnum.sub_label.value,
        )
        self.detected_birds[obj_data["id"]] = score

    CONFIG_UPDATE_TOPIC = "config/classification"

    def update_config(self, topic: str, payload: Any) -> None:
        """Update bird classification config at runtime."""
        if topic != self.CONFIG_UPDATE_TOPIC:
            return

        previous_name_language = self.config.classification.bird.name_language
        self.config.classification = payload
        logger.debug("Bird classification config updated dynamically")

        if payload.bird.name_language != previous_name_language and hasattr(
            self, "english_labelmap"
        ):
            # changing the language before the classifier finished loading
            # would crash the enrichment loop; the language is applied
            # after the build instead
            self.__apply_name_language()

        geomodel_config = payload.bird.geomodel

        if geomodel_config.enabled and not self.geomodel_session:
            download_path = os.path.join(MODEL_CACHE_DIR, "bird")
            missing = [
                name
                for name in self.geomodel_files
                if not os.path.exists(os.path.join(download_path, name))
            ]
            self.model_files.update(self.geomodel_files)

            if not missing:
                self.__attempt_build_geomodel()
            else:
                # conditionally import ModelDownloader
                from frigate.util.downloader import ModelDownloader

                ModelDownloader(
                    model_name="bird",
                    download_path=download_path,
                    file_names=missing,
                    download_func=self.__download_models,
                    complete_func=self.__attempt_build_geomodel,
                ).ensure_model_files()

    def handle_request(
        self, topic: str, request_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        return None

    def expire_object(self, object_id: str, camera: str) -> None:
        if object_id in self.detected_birds:
            self.detected_birds.pop(object_id)
