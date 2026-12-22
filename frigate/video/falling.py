"""Dedicated frame analysis process for falling object cameras."""

import logging
import os
import queue
import time
from multiprocessing import Queue
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import cv2

from frigate.camera import CameraMetrics
from frigate.config import CameraConfig, LoggerConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import CLIPS_DIR, PROCESS_PRIORITY_HIGH, THUMB_DIR
from frigate.falling.detector import FallingObjectDetector
from frigate.falling.event import (
    falling_object_has_clip,
    should_save_falling_object_snapshot,
)
from frigate.util.builtin import EventsPerSecond
from frigate.util.image import (
    SharedMemoryFrameManager,
    get_snapshot_bytes,
    write_image,
)
from frigate.util.process import FrigateProcess

logger = logging.getLogger(__name__)


class FallingObjectTracker(FrigateProcess):
    """Analyze a falling object camera's frames without loading an object detector."""

    def __init__(
        self,
        config: CameraConfig,
        camera_metrics: CameraMetrics,
        falling_object_queue: Queue,
        stop_event: MpEvent,
        log_config: LoggerConfig | None = None,
    ) -> None:
        super().__init__(
            stop_event,
            PROCESS_PRIORITY_HIGH,
            name=f"frigate.falling_object:{config.name}",
            daemon=True,
        )
        self.config = config
        self.camera_metrics = camera_metrics
        self.falling_object_queue = falling_object_queue
        self.log_config = log_config

    def _save_event_images(
        self,
        frame: Any,
        event_id: str,
        track: dict[str, Any],
        has_clip: bool,
    ) -> bool:
        """Save the event snapshot and thumbnail and return whether the snapshot was saved.

        The clean snapshot follows the camera snapshot settings, including
        quality and required zones. Thumbnail generation is independent: it is
        still needed for event cards when recording is enabled even if
        snapshots are disabled.
        """
        camera_config = self.config
        save_snapshot = should_save_falling_object_snapshot(
            camera_config, str(track.get("area_name", ""))
        )
        if not save_snapshot and not has_clip:
            return False

        try:
            image = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
        except cv2.error:
            logger.exception("Failed to decode falling object event frame")
            return False

        has_snapshot = False
        if save_snapshot:
            snapshot_path = os.path.join(
                CLIPS_DIR, f"{camera_config.name}-{event_id}-clean.webp"
            )
            try:
                has_snapshot = write_image(
                    snapshot_path,
                    image,
                    [
                        int(cv2.IMWRITE_WEBP_QUALITY),
                        camera_config.snapshots.quality,
                    ],
                )
            except (cv2.error, OSError):
                logger.exception("Failed to save falling object event snapshot")

        if has_snapshot or has_clip:
            self._save_event_thumbnail(image, event_id, track)

        return has_snapshot

    def _save_event_thumbnail(
        self, image: Any, event_id: str, track: dict[str, Any]
    ) -> None:
        """Save the event card thumbnail, centered on the detected object."""
        try:
            # Match regular tracked-object thumbnails: center the crop on the
            # detected object so a small falling item is actually visible
            # instead of being a few pixels in a full-frame thumbnail.
            frame_height, frame_width = image.shape[:2]
            x1, y1, x2, y2 = track.get("last_box", [0.0, 0.0, 1.0, 1.0])
            box = (
                int(x1 * frame_width),
                int(y1 * frame_height),
                int(x2 * frame_width),
                int(y2 * frame_height),
            )
            thumbnail, _ = get_snapshot_bytes(
                image,
                float(track.get("last_time", 0.0)),
                "webp",
                crop=True,
                height=175,
                quality=80,
                label="falling_object",
                box=box,
                score=1.0,
                area=track.get("last_area"),
                attributes=None,
                color=(0, 165, 255),
            )
            if thumbnail is None:
                return

            thumbnail_dir = os.path.join(THUMB_DIR, self.config.name)
            os.makedirs(thumbnail_dir, exist_ok=True)
            with open(os.path.join(thumbnail_dir, f"{event_id}.webp"), "wb") as thumb:
                thumb.write(thumbnail)
        except (cv2.error, OSError):
            logger.exception("Failed to save falling object event thumbnail")

    def _publish(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            self.falling_object_queue.put_nowait(
                {"kind": kind, "camera": self.config.name, **payload}
            )
        except queue.Full:
            # Frame analysis must never block on the UI/event consumer. Losing
            # a live-debug state update is harmless; event lifecycle messages
            # are retried briefly so an event cannot be left open.
            if kind == "state":
                return

            try:
                self.falling_object_queue.put(
                    {"kind": kind, "camera": self.config.name, **payload},
                    timeout=0.5,
                )
            except queue.Full:
                logger.warning(
                    "Falling object event queue is full; dropping %s for %s",
                    kind,
                    self.config.name,
                )

    def _publish_open_track_ends(
        self,
        detector: FallingObjectDetector,
        last_seen_frames: dict[str, tuple[str, float]],
    ) -> None:
        """Close confirmed tracks before discarding detector state."""
        for track in detector._tracks:
            if not track.confirmed:
                continue
            frame_name, frame_time = last_seen_frames.get(
                track.id, ("", track.last_time)
            )
            self._publish(
                "end",
                {
                    "frame_name": frame_name,
                    "frame_time": frame_time,
                    "track": track.to_dict(),
                },
            )

    def run(self) -> None:
        self.pre_run_setup(self.log_config)
        cv2.setNumThreads(1)

        frame_queue = self.camera_metrics.frame_queue
        frame_manager = SharedMemoryFrameManager()
        detector = FallingObjectDetector(
            self.config.falling_object, self.config.frame_shape
        )
        config_subscriber = CameraConfigUpdateSubscriber(
            None,
            {self.config.name: self.config},
            [
                CameraConfigUpdateEnum.enabled,
                CameraConfigUpdateEnum.falling_object,
                CameraConfigUpdateEnum.record,
                CameraConfigUpdateEnum.review,
                CameraConfigUpdateEnum.snapshots,
            ],
        )
        camera_enabled = self.config.enabled
        fps_tracker = EventsPerSecond()
        fps_tracker.start()
        last_state_time = 0.0
        # Frames are confirmed after the track has settled. Keep the last SHM
        # frame name for each candidate so the event image still shows the
        # object instead of the empty frame where the track expired.
        last_seen_frames: dict[str, tuple[str, float]] = {}

        while not self.stop_event.is_set():
            updates = config_subscriber.check_for_updates()
            if "enabled" in updates:
                was_enabled = camera_enabled
                camera_enabled = self.config.enabled
                if was_enabled and not camera_enabled:
                    self._publish_open_track_ends(detector, last_seen_frames)
                    last_seen_frames.clear()
                    detector = FallingObjectDetector(
                        self.config.falling_object, self.config.frame_shape
                    )

            if "falling_object" in updates:
                # Rebuild the analyzer with the new area polygons and motion
                # gates. Active candidates from the old settings cannot be
                # validated against the new configuration.
                self._publish_open_track_ends(detector, last_seen_frames)
                detector = FallingObjectDetector(
                    self.config.falling_object, self.config.frame_shape
                )
                last_seen_frames.clear()
                logger.info("Reloaded falling object settings for %s", self.config.name)

            if not camera_enabled:
                time.sleep(0.1)
                continue

            try:
                frame_name, frame_time = frame_queue.get(True, 1)
            except queue.Empty:
                continue

            self.camera_metrics.detection_frame.value = frame_time
            frame = frame_manager.get(
                frame_name, self.config.frame_shape_yuv, frame_time
            )
            if frame is None:
                logger.debug(
                    "%s: falling object frame %s is not in memory store",
                    self.config.name,
                    frame_time,
                )
                continue

            update = None
            scene_reset = False
            activity_count = 0
            force_state = False
            if detector.enabled:
                update = detector.update(frame, frame_time)
                for track in update.tracks:
                    if abs(float(track["last_time"]) - frame_time) < 1e-6:
                        last_seen_frames[track["id"]] = (frame_name, frame_time)

                for track in update.confirmed:
                    event_frame_name, event_frame_time = last_seen_frames.get(
                        track["id"], (frame_name, frame_time)
                    )
                    snapshot_frame = frame_manager.get(
                        event_frame_name,
                        self.config.frame_shape_yuv,
                        event_frame_time,
                    )
                    has_clip = falling_object_has_clip(self.config)
                    has_snapshot = self._save_event_images(
                        snapshot_frame if snapshot_frame is not None else frame,
                        track["id"],
                        track,
                        has_clip=has_clip,
                    )
                    track["has_clip"] = has_clip
                    track["has_snapshot"] = has_snapshot
                    self._publish(
                        "confirm",
                        {
                            "frame_name": event_frame_name,
                            "frame_time": event_frame_time,
                            "track": track,
                        },
                    )

                for track in update.ended:
                    event_frame_name, event_frame_time = last_seen_frames.get(
                        track["id"], (frame_name, frame_time)
                    )
                    self._publish(
                        "end",
                        {
                            "frame_name": event_frame_name,
                            "frame_time": event_frame_time,
                            "track": track,
                        },
                    )

                for track in update.ended:
                    last_seen_frames.pop(track["id"], None)

                # Also drop candidates that expired without being confirmed.
                active_track_ids = {track["id"] for track in update.tracks}
                for track_id in list(last_seen_frames):
                    if track_id not in active_track_ids:
                        last_seen_frames.pop(track_id, None)

                scene_reset = update.scene_reset
                # Count the tracks that just ended too: a short track can go
                # from first candidate to confirmed between two state ticks.
                activity_count = len(update.tracks) + len(update.ended)
                force_state = bool(update.ended)

            # State messages are also the recording progress signal. Publish
            # them even when the analyzer is disabled so the recording
            # maintainer keeps advancing and moving cached segments.
            if frame_time - last_state_time >= 0.1 or scene_reset or force_state:
                self._publish(
                    "state",
                    {
                        "frame_name": frame_name,
                        "frame_time": frame_time,
                        "active_count": activity_count,
                    },
                )
                last_state_time = frame_time

            fps_tracker.update()
            fps = fps_tracker.eps()
            self.camera_metrics.process_fps.value = fps
            self.camera_metrics.detection_fps.value = fps

        # Close confirmed tracks so an application stop does not leave events open.
        self._publish_open_track_ends(detector, last_seen_frames)

        config_subscriber.stop()
        logger.info("Exiting falling object tracker for %s", self.config.name)
