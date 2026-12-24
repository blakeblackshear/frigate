import logging
from typing import Literal

from pydantic import ConfigDict

from frigate.detectors.detection_api import DetectionApi
from frigate.detectors.detector_config import BaseDetectorConfig

from ..detector_utils import (
    TFLiteDetectionModel,
    tflite_load_delegate_interpreter,
)

logger = logging.getLogger(__name__)

# Use _tfl suffix to default tflite model
DETECTOR_KEY = "qualcomm_tfl"


class QualcommDetectorConfig(BaseDetectorConfig):
    """Qualcomm NPU detector using the QNN TFLite delegate to accelerate inference on Qualcomm SoCs with a Hexagon NPU (e.g. IQ9100, QCS6490)."""

    model_config = ConfigDict(
        title="Qualcomm",
    )

    type: Literal[DETECTOR_KEY]


class QualcommTfl(DetectionApi):
    type_key = DETECTOR_KEY
    supported_models = TFLiteDetectionModel.supported_models

    def __init__(self, detector_config: QualcommDetectorConfig):
        # The QNN TFLite delegate and the Hexagon skels it loads match the
        # board's DSP firmware, so they come from the host through CDI
        # rather than from the image or a runtime manifest
        delegate_library = "libQnnTFLiteDelegate.so"
        # Run on the Hexagon Tensor Processor (HTP / NPU) backend
        device_config = {"backend_type": "htp"}

        interpreter = tflite_load_delegate_interpreter(
            delegate_library, detector_config, device_config
        )
        self.tflite_model = TFLiteDetectionModel(
            interpreter, detector_config.model, DETECTOR_KEY
        )

    def detect_raw(self, tensor_input):
        return self.tflite_model.detect_raw(tensor_input)
