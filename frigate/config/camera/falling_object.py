"""Configuration for overhead falling object detection."""

from typing import Any

from pydantic import Field, field_validator

from ..base import FrigateBaseModel

__all__ = [
    "FallingObjectAreaConfig",
    "FallingObjectConfig",
    "FallingObjectFloorConfig",
    "FallingObjectMotionConfig",
]


def parse_coordinates(
    coordinates: str | list[str], frame_shape: tuple[int, int] | None = None
) -> list[tuple[float, float]]:
    """Parse zone-style polygon coordinates into an ordered list of points.

    Coordinates are relative (0-1) by default. Legacy absolute coordinates are
    accepted and converted when a frame shape is available, matching the
    behavior of regular zones.
    """
    tokens: list[str] = []
    if isinstance(coordinates, str):
        tokens = [token.strip() for token in coordinates.split(",") if token.strip()]
    elif isinstance(coordinates, list):
        for item in coordinates:
            tokens.extend(token.strip() for token in item.split(",") if token.strip())

    if len(tokens) < 6 or len(tokens) % 2:
        raise ValueError("coordinates must contain at least three x,y pairs")

    try:
        values = [float(token) for token in tokens]
    except ValueError as error:
        raise ValueError("coordinates must be numeric") from error

    absolute = any(value > 1.0 for value in values)
    points: list[tuple[float, float]] = []
    for index in range(0, len(values), 2):
        x, y = values[index], values[index + 1]
        if frame_shape and absolute:
            height, width = frame_shape
            x, y = x / width, y / height
        points.append((x, y))

    return points


class FallingObjectFloorConfig(FrigateBaseModel):
    number: int = Field(
        ge=0,
        title="Floor number",
        description="Floor number assigned to this region when a falling object is detected inside it.",
    )
    coordinates: str | list[str] = Field(
        default="",
        title="Floor coordinates",
        description="Normalized x,y polygon coordinates that cover this floor on the camera image.",
    )

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(cls, value: Any) -> str | list[str]:
        if value:
            parse_coordinates(value)
        return value


class FallingObjectAreaConfig(FrigateBaseModel):
    friendly_name: str | None = Field(
        default=None,
        title="Building name",
        description="Optional display name for the building or detection area.",
    )
    coordinates: str | list[str] = Field(
        default="",
        title="Building coordinates",
        description="Normalized x,y polygon coordinates that define the area where falling objects are searched for.",
    )
    floors: list[FallingObjectFloorConfig] = Field(
        default_factory=list,
        title="Floors",
        description="Optional floor regions used to estimate the floor a detected object started falling from.",
    )

    def get_formatted_name(self, area_id: str) -> str:
        """Return the friendly name, falling back to a formatted area id."""
        return self.friendly_name or area_id.replace("_", " ").title()

    @field_validator("coordinates")
    @classmethod
    def validate_coordinates(cls, value: Any) -> str | list[str]:
        if value:
            parse_coordinates(value)
        return value


class FallingObjectMotionConfig(FrigateBaseModel):
    threshold: int = Field(
        default=18,
        ge=1,
        le=255,
        title="Change threshold",
        description="Minimum brightness difference from the background required to form a falling object candidate.",
    )
    min_area: int = Field(
        default=4,
        ge=1,
        title="Minimum candidate area",
        description="Minimum connected component area, in analysis pixels, for a falling object candidate.",
    )
    max_area: int = Field(
        default=8000,
        ge=1,
        title="Maximum candidate area",
        description="Maximum connected component area, in analysis pixels, for a falling object candidate. Larger changes are treated as scene changes.",
    )
    analysis_height: int = Field(
        default=540,
        ge=120,
        le=2160,
        title="Analysis height",
        description="Height used for falling object motion analysis. Keep it high enough that small objects remain several pixels wide.",
    )
    background_alpha: float = Field(
        default=0.05,
        ge=0.001,
        le=0.5,
        title="Background adaptation",
        description="Background learning rate per analyzed frame. Higher values adapt faster to lighting changes.",
    )
    scene_change_threshold: float = Field(
        default=0.1,
        ge=0.05,
        le=1.0,
        title="Scene change threshold",
        description="Fraction of the detection area that must change at once to reset the background and discard active candidates.",
    )
    min_track_points: int = Field(
        default=10,
        ge=2,
        title="Minimum track points",
        description="Minimum number of associated candidate points required before reporting a falling object.",
    )
    min_track_seconds: float = Field(
        default=0.15,
        ge=0.0,
        title="Minimum track duration",
        description="Minimum time a candidate must remain trackable before it can be confirmed.",
    )
    min_displacement: float = Field(
        default=0.12,
        ge=0.0,
        le=1.0,
        title="Minimum displacement",
        description="Minimum end-to-end displacement, as a fraction of the frame diagonal, required to confirm a track.",
    )
    min_straightness: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        title="Minimum path straightness",
        description="Minimum ratio of end-to-end displacement to total track length. Rejects wandering foliage and noise tracks.",
    )
    min_speedup: float = Field(
        default=0.0,
        ge=0.0,
        title="Minimum speed increase",
        description="Optional minimum ratio between the last third and first third of track speed. Set above zero on cameras where falls reliably accelerate; 0 disables this check because sampling rate changes can make it unstable.",
    )
    cooldown_seconds: float = Field(
        default=5.0,
        ge=0.0,
        le=60.0,
        title="Event cooldown",
        description="Seconds after a confirmed falling object during which new candidate tracks are not reported as additional events.",
    )
    min_downward_progress: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        title="Minimum downward progress",
        description="Optional net movement toward the bottom of the image, as a fraction of frame height. Set above zero on downward-looking cameras to reject sideways drift; 0 disables the direction check for cameras at other angles.",
    )
    max_gap_seconds: float = Field(
        default=0.5,
        ge=0.05,
        le=5.0,
        title="Maximum track gap",
        description="Time without a candidate after which an active track is discarded.",
    )
    max_track_seconds: float = Field(
        default=20.0,
        ge=0.5,
        le=120.0,
        title="Maximum track duration",
        description="Longest time a falling object candidate may remain active before it is discarded.",
    )

    @field_validator("max_area")
    @classmethod
    def validate_max_area(cls, value: int, info) -> int:
        min_area = info.data.get("min_area", 1)
        if value < min_area:
            raise ValueError("max_area must be greater than or equal to min_area")
        return value


class FallingObjectConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=True,
        title="Enable falling object detection",
        description="Enable the dedicated falling object analysis for this camera.",
    )
    areas: dict[str, FallingObjectAreaConfig] = Field(
        default_factory=dict,
        title="Detection areas",
        description="Named building polygons where falling objects are searched for. Leave empty to disable analysis without changing the camera type.",
    )
    motion: FallingObjectMotionConfig = Field(
        default_factory=FallingObjectMotionConfig,
        title="Motion detection",
        description="Motion analysis settings for falling object detection. These settings are independent from the camera's regular motion detector.",
    )
