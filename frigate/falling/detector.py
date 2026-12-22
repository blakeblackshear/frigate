"""Motion analysis and trajectory tracking for overhead falling objects."""

import logging
import math
import random
import string
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from frigate.config.camera.falling_object import (
    FallingObjectAreaConfig,
    FallingObjectConfig,
    parse_coordinates,
)

logger = logging.getLogger(__name__)

# A candidate may move this fraction of the frame diagonal per frame. This is
# deliberately permissive: fast moving objects can jump tens of pixels between
# samples while nearby foliage only produces small, repeated shifts.
MAX_STEP_FRACTION = 0.08


def _new_track_id(frame_time: float) -> str:
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"{int(frame_time)}-{suffix}"


@dataclass
class FallingCandidate:
    """One connected region from the current frame's motion mask."""

    x: float
    y: float
    box: tuple[float, float, float, float]
    area: int
    contrast: float
    area_name: str


@dataclass
class FallingTrackPoint:
    """A normalized trajectory sample."""

    x: float
    y: float
    time: float
    box: tuple[float, float, float, float]
    area: int


@dataclass
class FallingTrack:
    """A candidate or confirmed falling object trajectory."""

    id: str
    points: list[FallingTrackPoint] = field(default_factory=list)
    confirmed: bool = False
    area_name: str = ""
    floor: int | None = None
    last_box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    last_area: int = 0
    suppressed: bool = False

    @property
    def start_time(self) -> float:
        return self.points[0].time

    @property
    def last_time(self) -> float:
        return self.points[-1].time

    @property
    def last_point(self) -> FallingTrackPoint:
        return self.points[-1]

    def to_dict(self) -> dict[str, Any]:
        """Return a process-safe snapshot for the main-process event handler."""
        return {
            "id": self.id,
            "confirmed": self.confirmed,
            "area_name": self.area_name,
            "floor": self.floor,
            "start_time": self.start_time,
            "last_time": self.last_time,
            "last_box": list(self.last_box),
            "last_area": self.last_area,
            "points": [
                [round(point.x, 5), round(point.y, 5), point.time]
                for point in self.points
            ],
        }


@dataclass
class FallingObjectUpdate:
    """Result of analyzing one frame."""

    tracks: list[dict[str, Any]] = field(default_factory=list)
    confirmed: list[dict[str, Any]] = field(default_factory=list)
    ended: list[dict[str, Any]] = field(default_factory=list)
    scene_reset: bool = False


class FallingObjectDetector:
    """Detect small moving objects against a learned background.

    The detector works on the luma plane of the existing detect frame. It
    keeps a temporal background for the configured building areas, turns
    compact differences into candidates, and only promotes a candidate after
    it forms a coherent track with enough displacement. The tracked object's
    class is never classified; its label is always ``falling_object``.
    """

    def __init__(
        self, config: FallingObjectConfig, frame_shape: tuple[int, int]
    ) -> None:
        self.config = config
        self.frame_height, self.frame_width = frame_shape
        motion = config.motion
        self.analysis_height = min(motion.analysis_height, self.frame_height)
        self.analysis_width = max(
            1, round(self.frame_width * self.analysis_height / self.frame_height)
        )
        self._valid_mask, self._area_labels, self._areas = self._build_areas()
        self._background: np.ndarray | None = None
        self._tracks: list[FallingTrack] = []
        self._last_confirm_time: float | None = None
        self._valid_pixels = int(np.count_nonzero(self._valid_mask))

    @property
    def enabled(self) -> bool:
        """Return whether there is any valid analysis area to process."""
        return self.config.enabled and bool(self._areas) and self._valid_pixels > 0

    @property
    def analysis_shape(self) -> tuple[int, int]:
        """Return the (height, width) of the analysis luma buffer."""
        return (self.analysis_height, self.analysis_width)

    def _build_areas(
        self,
    ) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
        height, width = self.analysis_height, self.analysis_width
        valid_mask = np.zeros((height, width), dtype=bool)
        area_labels = np.zeros((height, width), dtype=np.int32)
        areas: list[dict[str, Any]] = []

        for name, area in self.config.areas.items():
            if not area.coordinates:
                continue

            try:
                points = parse_coordinates(
                    area.coordinates, (self.frame_height, self.frame_width)
                )
            except ValueError as error:
                logger.warning(
                    "Falling object area %s has invalid coordinates: %s", name, error
                )
                continue

            polygon = np.array(
                [
                    [
                        round(x * width),
                        round(y * height),
                    ]
                    for x, y in points
                ],
                dtype=np.int32,
            )
            area_mask = np.zeros((height, width), dtype=np.uint8)
            cv2.fillPoly(area_mask, [polygon], 1)  # type: ignore[call-overload]
            current = area_mask.astype(bool)
            valid_mask |= current
            index = len(areas) + 1
            area_labels[current] = index
            areas.append(
                {
                    "name": name,
                    "friendly_name": area.get_formatted_name(name),
                    "polygon": polygon,
                    "floors": self._build_floors(area),
                }
            )

        return valid_mask, area_labels, areas

    def _build_floors(
        self, area: FallingObjectAreaConfig
    ) -> list[tuple[int, np.ndarray]]:
        floors: list[tuple[int, np.ndarray]] = []
        for floor in area.floors:
            if not floor.coordinates:
                continue
            try:
                points = parse_coordinates(
                    floor.coordinates, (self.frame_height, self.frame_width)
                )
            except ValueError as error:
                logger.warning(
                    "Falling object floor %s has invalid coordinates: %s",
                    floor.number,
                    error,
                )
                continue
            floors.append(
                (
                    floor.number,
                    np.array(
                        [
                            [
                                round(x * self.analysis_width),
                                round(y * self.analysis_height),
                            ]
                            for x, y in points
                        ],
                        dtype=np.int32,
                    ),
                )
            )
        return floors

    def _estimate_floor(self, track: FallingTrack) -> int | None:
        area = next(
            (item for item in self._areas if item["name"] == track.area_name), None
        )
        if area is None or not area["floors"]:
            return None

        found: list[int] = []
        for point in track.points:
            px = point.x * self.analysis_width
            py = point.y * self.analysis_height
            for number, polygon in area["floors"]:
                if cv2.pointPolygonTest(polygon, (px, py), False) >= 0:
                    found.append(number)
        return max(found) if found else None

    def _area_for_point(self, x: float, y: float) -> str | None:
        ix = min(max(int(x * self.analysis_width), 0), self.analysis_width - 1)
        iy = min(max(int(y * self.analysis_height), 0), self.analysis_height - 1)
        index = int(self._area_labels[iy, ix])
        if index <= 0 or index > len(self._areas):
            return None
        return str(self._areas[index - 1]["name"])

    def _candidates(
        self, gray: np.ndarray, frame_time: float
    ) -> tuple[list[FallingCandidate], bool]:
        motion = self.config.motion
        if self._background is None:
            self._background = gray.astype(np.float32)
            return [], False

        delta = gray.astype(np.float32) - self._background
        # Remove a global brightness shift before thresholding. This keeps
        # slow exposure changes from turning the whole area into candidates.
        mean_shift = float(delta[self._valid_mask].mean())
        diff = np.abs(delta - mean_shift)
        changed = diff >= motion.threshold
        changed_fraction = float(changed[self._valid_mask].mean())

        if changed_fraction >= motion.scene_change_threshold:
            self._background = gray.astype(np.float32)
            return [], True

        mask = np.zeros(gray.shape, dtype=np.uint8)
        mask[self._valid_mask & changed] = 255
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(  # type: ignore[call-overload]
            mask, 8
        )

        candidates: list[FallingCandidate] = []
        for index in range(1, count):
            area = int(stats[index, cv2.CC_STAT_AREA])
            if area < motion.min_area or area > motion.max_area:
                continue

            x = int(stats[index, cv2.CC_STAT_LEFT])
            y = int(stats[index, cv2.CC_STAT_TOP])
            width = int(stats[index, cv2.CC_STAT_WIDTH])
            height = int(stats[index, cv2.CC_STAT_HEIGHT])
            center_x, center_y = centroids[index]
            normalized_x = float(center_x) / self.analysis_width
            normalized_y = float(center_y) / self.analysis_height
            area_name = self._area_for_point(normalized_x, normalized_y)
            if area_name is None:
                continue

            component = labels[y : y + height, x : x + width] == index
            contrast = float(diff[y : y + height, x : x + width][component].mean())
            candidates.append(
                FallingCandidate(
                    x=normalized_x,
                    y=normalized_y,
                    box=(
                        x / self.analysis_width,
                        y / self.analysis_height,
                        (x + width) / self.analysis_width,
                        (y + height) / self.analysis_height,
                    ),
                    area=area,
                    contrast=contrast,
                    area_name=area_name,
                )
            )

        return candidates, False

    def _track_is_confirmed(self, track: FallingTrack) -> bool:
        motion = self.config.motion
        if len(track.points) < motion.min_track_points:
            return False
        if track.last_time - track.start_time < motion.min_track_seconds:
            return False

        first = track.points[0]
        last = track.points[-1]
        diagonal = math.hypot(1.0, 1.0)
        displacement = math.hypot(last.x - first.x, last.y - first.y)
        if displacement < motion.min_displacement * diagonal:
            return False
        if (
            motion.min_downward_progress > 0
            and (last.y - first.y) < motion.min_downward_progress
        ):
            return False

        path_length = 0.0
        for index in range(1, len(track.points)):
            path_length += math.hypot(
                track.points[index].x - track.points[index - 1].x,
                track.points[index].y - track.points[index - 1].y,
            )
        if path_length <= 0 or displacement / path_length < motion.min_straightness:
            return False

        # Require the track to speed up. A leaf or swaying branch can drift
        # coherently for a while, but it normally oscillates or decelerates.
        third = max(1, len(track.points) // 3)
        early = track.points[third]
        early_dt = early.time - first.time
        late = track.points[-1 - third]
        late_dt = track.points[-1].time - late.time
        early_speed = (
            math.hypot(early.x - first.x, early.y - first.y) / early_dt
            if early_dt > 0
            else 0.0
        )
        late_speed = (
            math.hypot(track.points[-1].x - late.x, track.points[-1].y - late.y)
            / late_dt
            if late_dt > 0
            else 0.0
        )
        # A stationary residual blob has zero speed in both windows and must
        # not pass the acceleration test by comparing zero with zero.
        if late_speed <= 0 or (
            early_speed > 0 and late_speed < early_speed * motion.min_speedup
        ):
            return False

        return True

    def _expire_tracks(self, frame_time: float) -> list[FallingTrack]:
        motion = self.config.motion
        active: list[FallingTrack] = []
        ended: list[FallingTrack] = []

        for track in self._tracks:
            if track.last_time and (
                frame_time - track.last_time > motion.max_gap_seconds
                or frame_time - track.start_time > motion.max_track_seconds
            ):
                ended.append(track)
            else:
                active.append(track)

        self._tracks = active
        return ended

    def _associate(
        self, candidates: list[FallingCandidate], frame_time: float
    ) -> list[FallingTrack]:
        new_tracks: list[FallingTrack] = []
        tracks = self._tracks
        unmatched_tracks = set(range(len(tracks)))
        unmatched_candidates = set(range(len(candidates)))

        pairs: list[tuple[float, int, int]] = []
        for track_index, track in enumerate(tracks):
            last = track.last_point
            for candidate_index, candidate in enumerate(candidates):
                distance = math.hypot(
                    candidate.x - last.x,
                    candidate.y - last.y,
                )
                if distance <= MAX_STEP_FRACTION:
                    pairs.append((distance, track_index, candidate_index))

        for _, track_index, candidate_index in sorted(pairs):
            if (
                track_index not in unmatched_tracks
                or candidate_index not in unmatched_candidates
            ):
                continue

            candidate = candidates[candidate_index]
            track = tracks[track_index]
            track.points.append(
                FallingTrackPoint(
                    x=candidate.x,
                    y=candidate.y,
                    time=frame_time,
                    box=candidate.box,
                    area=candidate.area,
                )
            )
            track.last_box = candidate.box
            track.last_area = candidate.area
            unmatched_tracks.remove(track_index)
            unmatched_candidates.remove(candidate_index)

        for candidate_index in unmatched_candidates:
            candidate = candidates[candidate_index]
            track = FallingTrack(
                id=_new_track_id(frame_time),
                points=[
                    FallingTrackPoint(
                        x=candidate.x,
                        y=candidate.y,
                        time=frame_time,
                        box=candidate.box,
                        area=candidate.area,
                    )
                ],
                area_name=candidate.area_name,
                last_box=candidate.box,
                last_area=candidate.area,
            )
            new_tracks.append(track)

        self._tracks.extend(new_tracks)
        return new_tracks

    def update(self, frame: np.ndarray, frame_time: float) -> FallingObjectUpdate:
        """Analyze one full YUV420 frame and update candidate tracks.

        Args:
            frame: I420 frame from the camera's shared detect buffer.
            frame_time: Capture timestamp for the frame.

        Returns:
            The active track snapshot plus tracks that were confirmed or ended
            on this frame.
        """
        if not self.enabled:
            return FallingObjectUpdate()

        luma = frame[0 : self.frame_height, 0 : self.frame_width]
        gray = cv2.resize(
            luma,
            (self.analysis_width, self.analysis_height),
            interpolation=cv2.INTER_AREA,
        )
        # A light blur removes high frequency sensor noise without erasing
        # objects that are only a few pixels tall at analysis resolution.
        gray = cv2.GaussianBlur(gray, (3, 3), 0)

        expired = self._expire_tracks(frame_time)

        candidates, scene_reset = self._candidates(gray, frame_time)
        confirmed: list[dict[str, Any]] = []

        if scene_reset:
            # Discard truncated tracks without confirming them. A scene-wide
            # lighting change can make a partial trajectory look like a fall,
            # so even an expired candidate that would pass the confirmation
            # gates must not become an event on this frame.
            # Already confirmed tracks still end normally so their events close.
            ended = [track for track in expired if track.confirmed]
            ended.extend(track for track in self._tracks if track.confirmed)
            self._tracks = []
        else:
            self._associate(candidates, frame_time)

            # A trajectory is confirmed only after the full track has been
            # seen. Shorter prefixes can transiently look like an accelerating
            # fall and then turn into slow foliage drift, so judging the
            # settled track avoids leaving an event that later evidence
            # contradicts.
            for track in expired:
                if (
                    not track.confirmed
                    and not track.suppressed
                    and self._track_is_confirmed(track)
                ):
                    cooldown = self.config.motion.cooldown_seconds
                    if (
                        self._last_confirm_time is not None
                        and frame_time - self._last_confirm_time < cooldown
                    ):
                        # Another fragment or branch movement from the same
                        # activity should not become a second event.
                        track.suppressed = True
                    else:
                        track.confirmed = True
                        self._last_confirm_time = frame_time
                        track.floor = self._estimate_floor(track)
                if track.confirmed:
                    confirmed.append(track.to_dict())

            ended = [track for track in expired if track.confirmed]

        if not scene_reset:
            background = self._background
            if background is not None:
                alpha = self.config.motion.background_alpha
                self._background = background + alpha * (
                    gray.astype(np.float32) - background
                )

        return FallingObjectUpdate(
            tracks=[track.to_dict() for track in self._tracks],
            confirmed=confirmed,
            ended=[track.to_dict() for track in ended],
            scene_reset=scene_reset,
        )
