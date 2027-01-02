"""Features section: enrichments, GenAI, integrations, and users."""

from collections import Counter

from frigate.analytics.collectors.common import closed, histogram
from frigate.analytics.context import ReportContext
from frigate.analytics.schema import (
    BirdseyeUsage,
    ClassificationUsage,
    EnrichmentDevice,
    EnrichmentUsage,
    FeaturesSection,
    GenAIUsage,
    SemanticSearchModel,
    SemanticSearchUsage,
    TranscriptionModel,
    TranscriptionUsage,
    UserRole,
)
from frigate.config.camera.genai import GenAIProviderEnum, GenAIRoleEnum
from frigate.config.classification import ModelSizeEnum
from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.models import User

RUNTIME_DEVICES = {
    "cpu": EnrichmentDevice.cpu,
    "cuda": EnrichmentDevice.cuda,
    "tensorrt": EnrichmentDevice.tensorrt,
    "migraphx": EnrichmentDevice.migraphx,
}
OPENVINO_DEVICES = {
    "cpu": EnrichmentDevice.openvino_cpu,
    "gpu": EnrichmentDevice.openvino_gpu,
    "npu": EnrichmentDevice.openvino_npu,
}


def enrichment_device(label: object) -> EnrichmentDevice | None:
    """Map a runner's device label, like "CUDA" or "OpenVINO GPU.0,CPU"."""
    if not isinstance(label, str) or not label:
        return None

    runtime, _, target = label.partition(" ")

    if runtime == "OpenVINO":
        # AUTO reports "(CPU)" while it warms up on the CPU
        first = target.split(",")[0].split(".")[0].strip("() ").lower()
        return OPENVINO_DEVICES.get(first, EnrichmentDevice.other)

    return RUNTIME_DEVICES.get(label.lower(), EnrichmentDevice.other)


def model_name(model: object) -> str | None:
    """The model's config value as a string."""
    if model is None:
        return None

    return str(getattr(model, "value", model))


def semantic_model(model: object) -> SemanticSearchModel | None:
    """A built-in Jina model, or genai for any GenAI provider name."""
    name = model_name(model)

    if name is None:
        return None

    if name in ("jinav1", "jinav2"):
        return SemanticSearchModel(name)

    return SemanticSearchModel.genai


def transcription_model(model: object) -> TranscriptionModel | None:
    """Whisper, or genai for any GenAI provider name."""
    name = model_name(model)

    if name is None:
        return None

    return TranscriptionModel.whisper if name == "whisper" else TranscriptionModel.genai


def local_model_size(
    enabled: bool,
    size: ModelSizeEnum,
    model: SemanticSearchModel | TranscriptionModel | None = None,
) -> ModelSizeEnum | None:
    """The configured size, or None when the feature is off or runs on GenAI."""
    if not enabled or model in (SemanticSearchModel.genai, TranscriptionModel.genai):
        return None

    return size


def users() -> dict[UserRole, int]:
    """Count users by role, with any custom role counted as custom."""
    roles: Counter[UserRole] = Counter(
        closed(UserRole, user.role, UserRole.custom) for user in User.select(User.role)
    )
    return histogram(roles)


def collect(ctx: ReportContext) -> FeaturesSection:
    """Report which enrichments and integrations are configured."""
    config = ctx.config
    devices = ctx.stats.get("embeddings", {}).get("devices", {})
    cameras = [
        camera
        for name, camera in config.cameras.items()
        if camera.enabled_in_config and not name.startswith(REPLAY_CAMERA_PREFIX)
    ]
    providers: Counter[GenAIProviderEnum] = Counter(
        genai.provider for genai in config.genai.values()
    )
    roles: Counter[GenAIRoleEnum] = Counter(
        role for genai in config.genai.values() for role in genai.roles
    )
    custom = list(config.classification.custom.values())
    face = config.face_recognition
    lpr = config.lpr
    semantic = config.semantic_search
    embedding_model = semantic_model(semantic.model) if semantic.enabled else None
    transcription = config.audio_transcription
    birdseye = config.birdseye

    # cameras inherit the global setting, and the model loads only if one has it on
    transcribing = any(camera.audio_transcription.enabled for camera in cameras)
    speech_model = transcription_model(transcription.model) if transcribing else None

    return FeaturesSection(
        face_recognition=EnrichmentUsage(
            enabled=face.enabled,
            model_size=local_model_size(face.enabled, face.model_size),
            device=enrichment_device(devices.get("face_recognition")),
        ),
        lpr=EnrichmentUsage(
            enabled=lpr.enabled,
            model_size=local_model_size(lpr.enabled, lpr.model_size),
            device=enrichment_device(devices.get("lpr")),
        ),
        semantic_search=SemanticSearchUsage(
            enabled=semantic.enabled,
            model=embedding_model,
            model_size=local_model_size(
                semantic.enabled, semantic.model_size, embedding_model
            ),
            device=enrichment_device(devices.get("semantic_search")),
            triggers=sum(len(camera.semantic_search.triggers) for camera in cameras)
            if semantic.enabled
            else 0,
        ),
        audio_transcription=TranscriptionUsage(
            enabled=transcribing,
            model=speech_model,
            model_size=local_model_size(
                transcribing, transcription.model_size, speech_model
            ),
        ),
        genai=GenAIUsage(providers=histogram(providers), roles=histogram(roles)),
        classification_models=ClassificationUsage(
            state=sum(1 for model in custom if model.state_config is not None),
            object=sum(1 for model in custom if model.object_config is not None),
        ),
        birdseye=BirdseyeUsage(
            enabled=birdseye.enabled,
            modes=list(birdseye.modes) if birdseye.enabled else None,
            restream=birdseye.enabled and birdseye.restream,
        ),
        mqtt=config.mqtt.enabled,
        notifications=config.notifications.enabled
        or any(camera.notifications.enabled for camera in cameras),
        auth=config.auth.enabled,
        proxy_auth=config.proxy.header_map.user is not None,
        tls=config.tls.enabled,
        users=users(),
        camera_groups=len(config.camera_groups),
        profiles=len(config.profiles),
        plus_api_key=config.plus_api.is_active(),
    )
