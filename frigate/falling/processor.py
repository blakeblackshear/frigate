"""Consume falling object tracks and publish events and reviews."""

import logging
import queue
import threading
import time
from multiprocessing import Queue
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from frigate.comms.detections_updater import DetectionPublisher, DetectionTypeEnum
from frigate.comms.events_updater import EventUpdatePublisher
from frigate.config import CameraConfig, FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.events.types import EventStateEnum, EventTypeEnum
from frigate.falling.const import FALLING_OBJECT_LABEL
from frigate.falling.event import falling_object_has_clip

logger = logging.getLogger(__name__)


class FallingObjectProcessor(threading.Thread):
    """Turn analyzed falling object tracks into native Frigate events and reviews."""

    def __init__(
        self,
        config: FrigateConfig,
        falling_object_queue: Queue,
        stop_event: MpEvent,
        tracked_object_processor: Any,
    ) -> None:
        super().__init__(name="falling_object_processor", daemon=True)
        self.config = config
        self.falling_object_queue = falling_object_queue
        self.stop_event = stop_event
        self.tracked_object_processor = tracked_object_processor
        self.event_publisher = EventUpdatePublisher()
        self.detection_publisher = DetectionPublisher(
            DetectionTypeEnum.falling_object.value
        )
        self.tracks_in_process: dict[str, dict[str, Any]] = {}
        self.event_cameras: dict[str, str] = {}
        # Last known camera config per camera. Unlike self.config.cameras this
        # keeps entries for removed cameras long enough to finish a queued end
        # message and resolve its event metadata.
        self.camera_configs: dict[str, CameraConfig] = {
            camera: camera_config
            for camera, camera_config in self.config.cameras.items()
        }
        self.config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.falling_object,
                CameraConfigUpdateEnum.record,
                CameraConfigUpdateEnum.review,
                CameraConfigUpdateEnum.remove,
            ],
        )
        # Only a recently confirmed trajectory is drawn in the debug view.
        # Raw candidate tracks are intentionally never sent to the image.
        self.recent_debug_tracks: dict[str, tuple[dict[str, Any], float]] = {}

    def _camera_config(self, camera: str) -> CameraConfig | None:
        """Return the current or last known config for a camera."""
        camera_configs = getattr(self, "camera_configs", {})
        camera_config = camera_configs.get(camera)
        if camera_config is None:
            camera_config = self.config.cameras.get(camera)
        return camera_config

    def _event_metadata(
        self,
        track: dict[str, Any],
        camera: str,
        camera_config: CameraConfig | None = None,
    ) -> dict[str, Any]:
        if camera_config is None:
            camera_config = self._camera_config(camera)
        area_id = track.get("area_name", "")
        area = (
            camera_config.falling_object.areas.get(area_id)
            if camera_config is not None
            else None
        )
        building = area.get_formatted_name(area_id) if area else area_id
        trajectory = [
            [round(point[0], 5), round(point[1], 5), point[2]]
            for point in track.get("points", [])
        ]
        x1, y1, x2, y2 = track.get("last_box", [0.0, 0.0, 1.0, 1.0])
        width = max(0.0, x2 - x1)
        height = max(0.0, y2 - y1)
        return {
            "falling_object": {
                "area": area_id,
                "building": building,
                "floor": track.get("floor"),
                "trajectory": trajectory,
            },
            # Standard fields used by the snapshot renderer for the bounding
            # box, crop and score overlays.
            "box": [x1, y1, width, height],
            "region": [0.0, 0.0, 1.0, 1.0],
            "area": track.get("last_area", 0),
            "ratio": width / height if height > 0 else 0.0,
            "path_data": [[[point[0], point[1]], point[2]] for point in trajectory],
        }

    def _event_data(
        self,
        camera: str,
        track: dict[str, Any],
        *,
        snapshot_frame_time: float,
        camera_config: CameraConfig | None = None,
    ) -> dict[str, Any]:
        """Build the flexible Event.data payload for this falling object."""
        if camera_config is None:
            camera_config = self._camera_config(camera)
        max_severity = (
            "alert"
            if camera_config is not None and camera_config.review.alerts.enabled
            else None
        )
        return {
            "type": "falling_object",
            "score": 1.0,
            "top_score": 1.0,
            "snapshot_clean": True,
            "snapshot_frame_time": snapshot_frame_time,
            "max_severity": max_severity,
            **self._event_metadata(track, camera, camera_config),
        }

    def _start_event(
        self, camera: str, frame_name: str, frame_time: float, track: dict[str, Any]
    ) -> None:
        camera_config = self._camera_config(camera)
        if camera_config is None:
            logger.warning(
                "Dropping falling object event for unknown camera %s", camera
            )
            return
        event_id = track["id"]
        if "has_clip" not in track:
            track["has_clip"] = falling_object_has_clip(camera_config)
        has_clip = bool(track.get("has_clip", False))
        has_snapshot = bool(track.get("has_snapshot", False))
        track["snapshot_frame_time"] = frame_time
        self.tracks_in_process[event_id] = track
        self.event_cameras[event_id] = camera
        self.recent_debug_tracks[camera] = (track, time.monotonic())
        self.event_publisher.publish(
            (
                EventTypeEnum.falling_object,
                EventStateEnum.start,
                camera,
                "",
                {
                    "id": event_id,
                    "label": FALLING_OBJECT_LABEL,
                    "sub_label": None,
                    "camera": camera,
                    "start_time": track["start_time"],
                    "end_time": None,
                    "has_clip": has_clip,
                    "has_snapshot": has_snapshot,
                    "score": 1.0,
                    "data": self._event_data(
                        camera,
                        track,
                        snapshot_frame_time=frame_time,
                        camera_config=camera_config,
                    ),
                },
                frame_time,
            )
        )

        # Box is normalized in the track payload. Review crops use absolute
        # pixels at the detect frame resolution.
        height, width = camera_config.frame_shape
        x1, y1, x2, y2 = track.get("last_box", [0, 0, 1, 1])
        box = [
            int(x1 * width),
            int(y1 * height),
            int(x2 * width),
            int(y2 * height),
        ]
        self.detection_publisher.publish(
            (
                camera,
                frame_name,
                frame_time,
                {
                    "state": "start",
                    "event_id": event_id,
                    "label": FALLING_OBJECT_LABEL,
                    "sub_label": None,
                    "end_time": None,
                    "start_time": track["start_time"],
                    "box": box,
                },
            )
        )

    def _end_event(
        self,
        camera: str,
        frame_name: str,
        frame_time: float,
        track: dict[str, Any],
        camera_config: CameraConfig | None = None,
    ) -> None:
        event_id = track["id"]
        previous = self.tracks_in_process.pop(event_id, track)
        self.event_cameras.pop(event_id, None)
        if camera_config is None:
            camera_config = self._camera_config(camera)
        has_snapshot = bool(
            previous.get("has_snapshot", track.get("has_snapshot", False))
        )
        has_clip = bool(previous.get("has_clip", track.get("has_clip", False)))
        # Keep has_clip once it was set, like tracked object events. If record
        # was enabled while the object was in flight, pick up the live value.
        if camera_config is not None and falling_object_has_clip(camera_config):
            has_clip = True
        snapshot_frame_time = previous.get("snapshot_frame_time", track["start_time"])
        self.event_publisher.publish(
            (
                EventTypeEnum.falling_object,
                EventStateEnum.end,
                camera,
                "",
                {
                    "id": event_id,
                    "label": FALLING_OBJECT_LABEL,
                    "sub_label": None,
                    "camera": camera,
                    "start_time": track["start_time"],
                    "end_time": float(track["last_time"]),
                    "has_clip": has_clip,
                    "has_snapshot": has_snapshot,
                    "score": 1.0,
                    "data": self._event_data(
                        camera,
                        track,
                        snapshot_frame_time=snapshot_frame_time,
                        camera_config=camera_config,
                    ),
                },
                frame_time,
            )
        )
        self.detection_publisher.publish(
            (
                camera,
                frame_name,
                frame_time,
                {
                    "state": "end",
                    "event_id": event_id,
                    "label": FALLING_OBJECT_LABEL,
                    "sub_label": None,
                    "end_time": float(track["last_time"]),
                },
            )
        )

    def _handle_camera_removed(self, camera: str) -> None:
        """Close any open falling object events for a removed camera."""
        camera_config = self._camera_config(camera)
        for event_id, event_camera in list(self.event_cameras.items()):
            if event_camera != camera:
                continue
            track = self.tracks_in_process.get(event_id)
            if track is None:
                continue
            self._end_event(
                camera,
                "",
                float(track.get("last_time", time.time())),
                track,
                camera_config=camera_config,
            )
        self.recent_debug_tracks.pop(camera, None)

    def _update_live_state(
        self,
        camera: str,
        frame_name: str,
        frame_time: float,
        active_count: int = 0,
    ) -> None:
        """Update the latest frame and show only recently confirmed tracks.

        Candidate tracks are useful for the detector but drawing all of them
        during a camera shake produces a misleading wall of fragments. They
        remain active internally; only the debug visualization is limited.
        """
        display_tracks: list[dict[str, Any]] = []
        recent = self.recent_debug_tracks.get(camera)
        if recent is not None:
            track, confirmed_at = recent
            if time.monotonic() - confirmed_at <= 10.0:
                display_tracks.append(track)
            else:
                self.recent_debug_tracks.pop(camera, None)

        self.tracked_object_processor.set_falling_object_tracks(
            camera, frame_name, frame_time, display_tracks
        )
        # Recording maintenance needs to know that frame analysis is alive even
        # though no ordinary detection messages exist for this camera type.
        # active_count carries the falling activity needed for retention.
        self.detection_publisher.publish(
            (
                camera,
                frame_name,
                frame_time,
                {"state": "update", "active_count": active_count},
            )
        )

    def run(self) -> None:
        while not self.stop_event.is_set():
            # Keep event metadata (building names and floor mappings) aligned
            # with live edited falling object settings. Add and remove updates
            # keep this worker in sync with replay and dynamically added cameras.
            updates = self.config_subscriber.check_for_updates()

            for camera in updates.get(CameraConfigUpdateEnum.add.name, []):
                camera_config = self.config.cameras.get(camera)
                if camera_config is not None:
                    self.camera_configs[camera] = camera_config

            for camera in updates.get(CameraConfigUpdateEnum.remove.name, []):
                self._handle_camera_removed(camera)

            try:
                message = self.falling_object_queue.get(True, 1)
            except queue.Empty:
                continue
            except (EOFError, OSError):
                break

            camera = message.get("camera")
            if not camera:
                continue
            if camera not in self.camera_configs:
                # Another subscriber may already have installed a newly added
                # camera in the shared config before this worker's add update
                # is consumed. Adopt it rather than dropping its first tracks.
                camera_config = self.config.cameras.get(camera)
                if camera_config is None:
                    continue
                self.camera_configs[camera] = camera_config

            kind = message.get("kind")
            frame_time = message.get("frame_time", 0.0)

            try:
                if kind == "state":
                    self._update_live_state(
                        camera,
                        message.get("frame_name", ""),
                        frame_time,
                        int(message.get("active_count", 0)),
                    )
                elif kind == "confirm":
                    self._start_event(
                        camera,
                        message.get("frame_name", ""),
                        frame_time,
                        message["track"],
                    )
                elif kind == "end":
                    self._end_event(
                        camera,
                        message.get("frame_name", ""),
                        frame_time,
                        message["track"],
                    )
            except Exception:
                logger.exception(
                    "Failed to process falling object %s for camera %s", kind, camera
                )

        self.config_subscriber.stop()
        self.event_publisher.stop()
        self.detection_publisher.stop()
        logger.info("Exiting falling object processor...")
