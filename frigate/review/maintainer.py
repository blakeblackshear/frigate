"""Maintain review segments in db."""

import copy
import datetime
import json
import logging
import os
import random
import string
import sys
import threading
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from frigate.comms.detections_updater import DetectionSubscriber, DetectionTypeEnum
from frigate.comms.inter_process import InterProcessRequestor
from frigate.comms.review_updater import ReviewDataPublisher
from frigate.config import CameraConfig, FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import (
    CLEAR_ONGOING_REVIEW_SEGMENTS,
    CLIPS_DIR,
    UPSERT_REVIEW_SEGMENT,
)
from frigate.falling.const import FALLING_OBJECT_LABEL
from frigate.models import ReviewSegment
from frigate.review.severity import get_review_severity
from frigate.review.types import SeverityEnum
from frigate.track.object_processing import ManualEventState
from frigate.util.image import (
    SharedMemoryFrameManager,
    calculate_16_9_crop,
    write_image,
)

logger = logging.getLogger(__name__)


THUMB_HEIGHT = 180
THUMB_WIDTH = 320

# seconds before a review item starts that a state classification change is
# still attached to it, e.g. a garage door opening before the car is visible
CLASSIFICATION_STATE_PRE_ROLL = 5


class PendingReviewSegment:
    def __init__(
        self,
        camera: str,
        frame_time: float,
        severity: SeverityEnum,
        detections: dict[str, str],
        sub_labels: dict[str, str],
        zones: list[str],
        audio: set[str],
    ):
        rand_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
        self.id = f"{frame_time}-{rand_id}"
        self.camera = camera
        self.start_time = frame_time
        self.severity = severity
        self.detections = detections
        self.sub_labels = sub_labels
        self.zones = zones
        self.audio = audio
        self.classification_state_changes: list[dict[str, Any]] = []
        # detection-level activity after the last alert activity, split by the
        # detection cutoff, these are published when the alert is cut off
        self.pending_detections: list[PendingReviewSegment] = []
        self.thumb_time: float | None = None
        self.last_alert_time: float | None = None
        self.last_detection_time: float = frame_time

        if severity == SeverityEnum.alert:
            self.last_alert_time = frame_time

        # thumbnail
        self._frame: np.ndarray[Any, Any] = np.zeros(
            (THUMB_HEIGHT * 3 // 2, THUMB_WIDTH), np.uint8
        )
        self.has_frame = False
        self.frame_active_count = 0
        self.frame_path = os.path.join(
            CLIPS_DIR, f"review/thumb-{self.camera}-{self.id}.webp"
        )

    def add_object(self, obj: dict[str, Any], attributes: list[str]) -> None:
        """Add a tracked object's label, sub label, and zones to the segment."""
        if not obj["sub_label"]:
            self.detections[obj["id"]] = obj["label"]
        elif obj["sub_label"][0] in attributes:
            self.detections[obj["id"]] = obj["sub_label"][0]
        else:
            self.detections[obj["id"]] = f"{obj['label']}-verified"
            self.sub_labels[obj["id"]] = obj["sub_label"][0]

        for zone in obj["current_zones"]:
            if zone not in self.zones:
                self.zones.append(zone)

    def add_manual_detection(self, info: dict[str, Any]) -> None:
        """Add a manual event's label and sub label to the segment."""
        if info.get("sub_label"):
            self.detections[info["event_id"]] = f"{info['label']}-verified"
            self.sub_labels[info["event_id"]] = info["sub_label"]
        else:
            self.detections[info["event_id"]] = info["label"]

    def update_frame(
        self,
        camera_config: CameraConfig,
        frame: np.ndarray,
        objects: list[dict[str, Any]],
    ) -> None:
        min_x = camera_config.frame_shape[1]
        min_y = camera_config.frame_shape[0]
        max_x = 0
        max_y = 0

        # find bounds for all boxes
        for o in objects:
            min_x = min(o["box"][0], min_x)
            min_y = min(o["box"][1], min_y)
            max_x = max(o["box"][2], max_x)
            max_y = max(o["box"][3], max_y)

        region = calculate_16_9_crop(
            camera_config.frame_shape, min_x, min_y, max_x, max_y
        )

        # could not find suitable 16:9 region
        if not region:
            return

        self.frame_active_count = len(objects)
        color_frame = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
        color_frame = color_frame[region[1] : region[3], region[0] : region[2]]
        width = int(THUMB_HEIGHT * color_frame.shape[1] / color_frame.shape[0])
        self._frame = cv2.resize(
            color_frame, dsize=(width, THUMB_HEIGHT), interpolation=cv2.INTER_AREA
        )

        if self._frame is not None:
            self.thumb_time = datetime.datetime.now().timestamp()
            self.has_frame = True
            Path(self.frame_path).parent.mkdir(parents=True, exist_ok=True)
            if not write_image(
                self.frame_path, self._frame, [int(cv2.IMWRITE_WEBP_QUALITY), 60]
            ):
                logger.error("Failed to write review thumbnail to %s", self.frame_path)

    def save_full_frame(self, camera_config: CameraConfig, frame: np.ndarray) -> None:
        color_frame = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
        width = int(THUMB_HEIGHT * color_frame.shape[1] / color_frame.shape[0])
        self._frame = cv2.resize(
            color_frame, dsize=(width, THUMB_HEIGHT), interpolation=cv2.INTER_AREA
        )

        if self._frame is not None:
            self.has_frame = True
            Path(self.frame_path).parent.mkdir(parents=True, exist_ok=True)
            if not write_image(
                self.frame_path, self._frame, [int(cv2.IMWRITE_WEBP_QUALITY), 60]
            ):
                logger.error("Failed to write review thumbnail to %s", self.frame_path)

    def get_data(self, ended: bool) -> dict:
        end_time = None

        if ended:
            if self.severity == SeverityEnum.alert:
                end_time = self.last_alert_time
            else:
                end_time = self.last_detection_time

        return copy.deepcopy(
            {
                ReviewSegment.id.name: self.id,
                ReviewSegment.camera.name: self.camera,
                ReviewSegment.start_time.name: self.start_time,
                ReviewSegment.end_time.name: end_time,
                ReviewSegment.severity.name: self.severity.value,
                ReviewSegment.thumb_path.name: self.frame_path,
                ReviewSegment.data.name: {
                    "detections": list(set(self.detections.keys())),
                    "objects": list(set(self.detections.values())),
                    "verified_objects": [
                        o for o in self.detections.values() if "-verified" in o
                    ],
                    "sub_labels": list(self.sub_labels.values()),
                    "zones": self.zones,
                    "audio": list(self.audio),
                    "classification_state_changes": self.classification_state_changes,
                    "thumb_time": self.thumb_time,
                    "metadata": None,
                },
            }
        )


class ActiveObjects:
    def __init__(
        self,
        frame_time: float,
        camera_config: CameraConfig,
        all_objects: list[dict[str, Any]],
    ):
        self.camera_config = camera_config

        # get current categorization of objects to know if
        # these objects are currently being categorized
        self.categorized_objects: dict[str, list[dict[str, Any]]] = {
            "alerts": [],
            "detections": [],
        }

        for o in all_objects:
            severity = get_review_severity(
                camera_config,
                label=o["label"],
                current_zones=o["current_zones"],
                false_positive=o["false_positive"],
                detected=o["frame_time"] == frame_time,
                position_changes=o["position_changes"],
                motionless_count=o["motionless_count"],
                pending_loitering=o["pending_loitering"],
            )

            if severity == SeverityEnum.alert:
                self.categorized_objects["alerts"].append(o)
            elif severity == SeverityEnum.detection:
                self.categorized_objects["detections"].append(o)

    def has_active_objects(self) -> bool:
        return (
            len(self.categorized_objects["alerts"]) > 0
            or len(self.categorized_objects["detections"]) > 0
        )

    def has_activity_category(self, severity: SeverityEnum) -> bool:
        if (
            severity == SeverityEnum.alert
            and len(self.categorized_objects["alerts"]) > 0
        ):
            return True

        if (
            severity == SeverityEnum.detection
            and len(self.categorized_objects["detections"]) > 0
        ):
            return True

        return False

    def get_all_objects(self) -> list[dict[str, Any]]:
        return (
            self.categorized_objects["alerts"] + self.categorized_objects["detections"]
        )


class ReviewSegmentMaintainer(threading.Thread):
    """Maintain review segments."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent):
        super().__init__(name="review_segment_maintainer")
        self.config = config
        self.active_review_segments: dict[str, PendingReviewSegment | None] = {}
        self.frame_manager = SharedMemoryFrameManager()

        # create communication for review segments
        self.requestor = InterProcessRequestor()
        self.config_subscriber = CameraConfigUpdateSubscriber(
            config,
            config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.enabled,
                CameraConfigUpdateEnum.record,
                CameraConfigUpdateEnum.remove,
                CameraConfigUpdateEnum.review,
            ],
        )
        self.detection_subscriber = DetectionSubscriber(DetectionTypeEnum.all.value)
        self.review_publisher = ReviewDataPublisher("")

        # manual events
        self.indefinite_events: dict[str, dict[str, Any]] = {}
        # falling object event ids currently included in a review segment
        self.active_falling_events: dict[str, set[str]] = {}

        # state classification changes seen while a camera had no review item
        self.recent_classification_state_changes: dict[str, list[dict[str, Any]]] = {}

        # ensure dirs
        Path(os.path.join(CLIPS_DIR, "review")).mkdir(exist_ok=True)

        self.stop_event = stop_event

        # clear ongoing review segments from last instance
        self.requestor.send_data(CLEAR_ONGOING_REVIEW_SEGMENTS, "")

    def _publish_segment_start(
        self,
        segment: PendingReviewSegment,
    ) -> None:
        """New segment."""
        new_data = segment.get_data(ended=False)
        self.requestor.send_data(UPSERT_REVIEW_SEGMENT, new_data)
        start_data = {k: v for k, v in new_data.items()}
        review_update = {
            "type": "new",
            "before": start_data,
            "after": start_data,
        }
        self.requestor.send_data(
            "reviews",
            json.dumps(review_update),
        )
        self.review_publisher.publish(review_update, segment.camera)  # type: ignore[arg-type]
        self.requestor.send_data(
            f"{segment.camera}/review_status", segment.severity.value.upper()
        )

    def _publish_segment_update(
        self,
        segment: PendingReviewSegment,
        camera_config: CameraConfig,
        frame: np.ndarray | None,
        objects: list[dict[str, Any]],
        prev_data: dict[str, Any],
    ) -> None:
        """Update segment."""
        if frame is not None:
            segment.update_frame(camera_config, frame, objects)

        new_data = segment.get_data(ended=False)
        self.requestor.send_data(UPSERT_REVIEW_SEGMENT, new_data)
        review_update = {
            "type": "update",
            "before": {k: v for k, v in prev_data.items()},
            "after": {k: v for k, v in new_data.items()},
        }
        self.requestor.send_data(
            "reviews",
            json.dumps(review_update),
        )
        self.review_publisher.publish(review_update, segment.camera)  # type: ignore[arg-type]
        self.requestor.send_data(
            f"{segment.camera}/review_status", segment.severity.value.upper()
        )

    def _publish_segment_end(
        self,
        segment: PendingReviewSegment,
        prev_data: dict[str, Any],
    ) -> Any:
        """End segment."""
        final_data = segment.get_data(ended=True)
        end_time = final_data[ReviewSegment.end_time.name]
        self.requestor.send_data(UPSERT_REVIEW_SEGMENT, final_data)
        review_update = {
            "type": "end",
            "before": {k: v for k, v in prev_data.items()},
            "after": {k: v for k, v in final_data.items()},
        }
        self.requestor.send_data(
            "reviews",
            json.dumps(review_update),
        )
        self.review_publisher.publish(review_update, segment.camera)  # type: ignore[arg-type]
        self.requestor.send_data(f"{segment.camera}/review_status", "NONE")
        self.active_review_segments[segment.camera] = None
        return end_time

    def _activate_segment(self, segment: PendingReviewSegment) -> None:
        """Make a segment the camera's active one, attaching any state
        classification changes seen just before it started."""
        self.active_review_segments[segment.camera] = segment
        recent = self.recent_classification_state_changes.pop(segment.camera, [])
        segment.classification_state_changes.extend(
            c
            for c in recent
            if c["timestamp"] >= segment.start_time - CLASSIFICATION_STATE_PRE_ROLL
        )

    def handle_classification_state_change(
        self, camera: str, change: dict[str, Any]
    ) -> None:
        """Attach a verified state classification change to the active segment.

        State changes never start, extend, or upgrade a segment. A change seen
        with no active segment is held briefly for a segment starting right
        after it.
        """
        segment = self.active_review_segments.get(camera)

        if segment is None:
            cutoff = change["timestamp"] - CLASSIFICATION_STATE_PRE_ROLL
            self.recent_classification_state_changes[camera] = [
                c
                for c in self.recent_classification_state_changes.get(camera, [])
                if c["timestamp"] >= cutoff
            ] + [change]
            return

        prev_data = segment.get_data(False)
        segment.classification_state_changes.append(change)
        self._publish_segment_update(
            segment, self.config.cameras[camera], None, [], prev_data
        )

    def forcibly_end_segment(self, camera: str) -> Any:
        """Forcibly end the pending segment for a camera."""
        segment = self.active_review_segments.get(camera)
        if segment:
            getattr(self, "active_falling_events", {}).pop(camera, None)
            if self.indefinite_events.get(camera):
                self.indefinite_events[camera] = {}

            now = datetime.datetime.now().timestamp()
            if segment.last_alert_time == sys.maxsize:
                segment.last_alert_time = now

            if segment.last_detection_time == sys.maxsize:
                segment.last_detection_time = now

            prev_data = segment.get_data(False)
            end_time = self._publish_segment_end(segment, prev_data)
            self._publish_pending_detections(segment, None)
            return end_time
        return None

    def _publish_pending_detections(
        self, segment: PendingReviewSegment, ongoing_since: float | None
    ) -> None:
        """Publish the detections held while an ended alert was active.

        A detection with activity after ongoing_since stays open, only the
        latest can. With None every detection is ended, this does not read the
        camera config since a removed camera is no longer in it.
        """
        for pending in segment.pending_detections:
            self._activate_segment(pending)
            self._publish_segment_start(pending)

            if ongoing_since is None or pending.last_detection_time < ongoing_since:
                self._publish_segment_end(pending, pending.get_data(False))

        segment.pending_detections = []

    def get_manual_event_severity(self, camera: str, label: str) -> SeverityEnum | None:
        """Determine the review severity for a manual event label.

        Alert labels take precedence over detection labels, matching how
        tracked objects are categorized. Labels in neither list default to
        alerts so manual events keep their historical severity.
        """
        review_config = self.config.cameras[camera].review

        if review_config.alerts.enabled and label in review_config.alerts.labels:
            return SeverityEnum.alert

        if (
            review_config.detections.enabled
            and review_config.detections.labels is not None
            and label in review_config.detections.labels
        ):
            return SeverityEnum.detection

        if review_config.alerts.enabled:
            return SeverityEnum.alert

        return None

    def _handle_camera_removed(self, camera: str) -> None:
        """Close out a deleted camera's segment so a reused name cannot inherit it."""
        self.forcibly_end_segment(camera)
        self.frame_manager.close_camera(camera)
        self.indefinite_events.pop(camera, None)
        getattr(self, "active_falling_events", {}).pop(camera, None)
        self.recent_classification_state_changes.pop(camera, None)

    def handle_falling_object_event(
        self,
        camera: str,
        frame_name: str,
        frame_time: float,
        info: dict[str, Any],
    ) -> None:
        """Add falling object activity to Review as an alert.

        Falling objects do not use the tracked-object severity labels. They
        always qualify as alerts while alert reviews are enabled, and are
        removed from the active set when their event ends.
        """
        camera_config = self.config.cameras[camera]
        if not camera_config.review.alerts.enabled:
            return

        state = info.get("state")
        event_id = info.get("event_id")
        if not event_id:
            return

        active_events = self.active_falling_events.setdefault(camera, set())
        segment = self.active_review_segments.get(camera)

        if state == "start":
            if segment is None:
                segment = PendingReviewSegment(
                    camera,
                    info.get("start_time", frame_time),
                    SeverityEnum.alert,
                    {event_id: FALLING_OBJECT_LABEL},
                    {},
                    [],
                    set(),
                )
                self._activate_segment(segment)
                self._set_falling_review_frame(
                    segment, camera_config, frame_name, frame_time, info
                )
                self._publish_segment_start(segment)
            else:
                prev_data = segment.get_data(False)
                segment.add_manual_detection(info)
                segment.severity = SeverityEnum.alert
                # An indefinite manual event uses the sentinel to keep its
                # review open. Do not overwrite it with the falling frame time.
                if not self.indefinite_events.get(camera):
                    segment.last_alert_time = frame_time
                self._set_falling_review_frame(
                    segment, camera_config, frame_name, frame_time, info
                )
                self._publish_segment_update(
                    segment, camera_config, None, [], prev_data
                )

            active_events.add(event_id)
            if (
                segment.last_alert_time is not None
                and segment.last_alert_time != sys.maxsize
            ):
                # Keep the alert open across messages queued for the same
                # frame. The matching end message carries the track end time,
                # so no oversized sentinel is needed here.
                segment.last_alert_time = max(segment.last_alert_time, frame_time)
        elif state == "end":
            active_events.discard(event_id)
            if segment is None:
                return

            end_time = float(info.get("end_time", frame_time))
            indefinite = bool(self.indefinite_events.get(camera))
            if not active_events and not indefinite:
                prev_data = segment.get_data(False)
                segment.last_alert_time = max(
                    segment.last_alert_time or end_time, end_time
                )
                segment.last_detection_time = max(segment.last_detection_time, end_time)
                self._publish_segment_end(segment, prev_data)
            elif (
                not indefinite
                and segment.last_alert_time is not None
                and segment.last_alert_time != sys.maxsize
            ):
                segment.last_alert_time = max(segment.last_alert_time, end_time)

    def _set_falling_review_frame(
        self,
        segment: PendingReviewSegment,
        camera_config: CameraConfig,
        frame_name: str,
        frame_time: float,
        info: dict[str, Any],
    ) -> None:
        """Set a review thumbnail from the frame that confirmed the fall."""
        try:
            yuv_frame = self.frame_manager.get(
                frame_name, camera_config.frame_shape_yuv, frame_time
            )
        except FileNotFoundError:
            return

        if yuv_frame is None:
            return

        box = info.get("box")
        if isinstance(box, list) and len(box) == 4:
            segment.update_frame(camera_config, yuv_frame, [{"box": box}])
        else:
            segment.save_full_frame(camera_config, yuv_frame)

    def _track_pending_detection(
        self,
        segment: PendingReviewSegment,
        camera_config: CameraConfig,
        frame_name: str,
        frame_time: float,
        objects: list[dict[str, Any]],
    ) -> None:
        """Hold detection-level activity seen after an alert's last alert
        activity, starting a separate detection when the gap since the previous
        activity exceeds the detection cutoff."""
        pending = segment.pending_detections[-1] if segment.pending_detections else None

        if pending is None or frame_time > (
            pending.last_detection_time + camera_config.review.detections.cutoff_time
        ):
            pending = PendingReviewSegment(
                segment.camera,
                frame_time,
                SeverityEnum.detection,
                {},
                sub_labels={},
                audio=set(),
                zones=[],
            )
            segment.pending_detections.append(pending)

        pending.last_detection_time = frame_time

        for obj in objects:
            pending.add_object(obj, self.config.all_attributes)

        if len(objects) <= pending.frame_active_count:
            return

        yuv_frame = self.frame_manager.get(
            frame_name, camera_config.frame_shape_yuv, frame_time
        )

        if yuv_frame is None:
            logger.debug(f"Failed to get frame {frame_name} from SHM")
            return

        pending.update_frame(camera_config, yuv_frame, objects)

    def update_existing_segment(
        self,
        segment: PendingReviewSegment,
        frame_name: str,
        frame_time: float,
        objects: list[dict[str, Any]],
    ) -> None:
        """Validate if existing review segment should continue."""
        camera_config = self.config.cameras[segment.camera]

        # get active objects + objects loitering in loitering zones
        activity = ActiveObjects(frame_time, camera_config, objects)
        prev_data = segment.get_data(False)
        has_activity = False

        if activity.has_active_objects():
            has_activity = True
            should_update_image = False
            should_update_state = False

            if activity.has_activity_category(SeverityEnum.alert):
                # update current time for last alert activity
                if (
                    segment.last_alert_time is None
                    or frame_time > segment.last_alert_time
                ):
                    segment.last_alert_time = frame_time

                if segment.severity != SeverityEnum.alert:
                    # if segment is not alert category but current activity is
                    # update this segment to be an alert
                    segment.severity = SeverityEnum.alert
                    should_update_state = True
                    should_update_image = True

                # alert activity resumed, so the pending detection activity
                # falls within this alert
                for pending in segment.pending_detections:
                    segment.detections.update(pending.detections)
                    segment.sub_labels.update(pending.sub_labels)

                    for zone in pending.zones:
                        if zone not in segment.zones:
                            segment.zones.append(zone)

                    Path(pending.frame_path).unlink(missing_ok=True)
                    should_update_state = True

                segment.pending_detections = []

            if activity.has_activity_category(SeverityEnum.detection):
                if (
                    segment.last_detection_time is None
                    or frame_time > segment.last_detection_time
                ):
                    segment.last_detection_time = frame_time

            pending_objects: list[dict[str, Any]] = []

            for object in activity.get_all_objects():
                # Alert-level objects should always be added (they extend/upgrade the segment)
                # Detection-level objects should only be added if:
                #   - The segment is a detection segment (matching severity), OR
                #   - The segment is an alert AND the object started before the alert ended
                #     (objects starting after will be in the new detection segment)
                is_alert_object = object in activity.categorized_objects["alerts"]

                if not is_alert_object and segment.severity == SeverityEnum.alert:
                    # This is a detection-level object
                    if (
                        segment.last_alert_time is not None
                        and frame_time > segment.last_alert_time
                    ):
                        pending_objects.append(object)

                    # Only add if it started during the alert's active period
                    if object["start_time"] > segment.last_alert_time:
                        continue

                segment.add_object(object, self.config.all_attributes)

            if pending_objects:
                self._track_pending_detection(
                    segment, camera_config, frame_name, frame_time, pending_objects
                )

            if len(activity.get_all_objects()) > segment.frame_active_count:
                should_update_state = True
                should_update_image = True

            if prev_data["data"]["sub_labels"] != list(segment.sub_labels.values()):
                should_update_state = True

            if should_update_state:
                try:
                    if should_update_image:
                        yuv_frame = self.frame_manager.get(
                            frame_name, camera_config.frame_shape_yuv, frame_time
                        )

                        if yuv_frame is None:
                            logger.debug(f"Failed to get frame {frame_name} from SHM")
                            return
                    else:
                        yuv_frame = None

                    self._publish_segment_update(
                        segment,
                        camera_config,
                        yuv_frame,
                        activity.get_all_objects(),
                        prev_data,
                    )
                except FileNotFoundError:
                    return

        if not has_activity:
            if not segment.has_frame:
                try:
                    yuv_frame = self.frame_manager.get(
                        frame_name, camera_config.frame_shape_yuv, frame_time
                    )

                    if yuv_frame is None:
                        logger.debug(f"Failed to get frame {frame_name} from SHM")
                        return

                    segment.save_full_frame(camera_config, yuv_frame)
                    self._publish_segment_update(
                        segment, camera_config, None, [], prev_data
                    )
                except FileNotFoundError:
                    return

        # detection-level activity must not keep an alert open, it continues
        # in a new detection segment once the alert is cut off
        if (
            segment.severity == SeverityEnum.alert
            and segment.last_alert_time is not None
            and frame_time
            > (segment.last_alert_time + camera_config.review.alerts.cutoff_time)
        ):
            self._publish_segment_end(segment, prev_data)
            self._publish_pending_detections(
                segment, frame_time - camera_config.review.detections.cutoff_time
            )
        elif (
            not has_activity
            and segment.severity == SeverityEnum.detection
            and frame_time
            > (
                segment.last_detection_time
                + camera_config.review.detections.cutoff_time
            )
        ):
            self._publish_segment_end(segment, prev_data)

    def check_if_new_segment(
        self,
        camera: str,
        frame_name: str,
        frame_time: float,
        objects: list[dict[str, Any]],
    ) -> None:
        """Check if a new review segment should be created."""
        camera_config = self.config.cameras[camera]
        activity = ActiveObjects(frame_time, camera_config, objects)

        if activity.has_active_objects():
            detections: dict[str, str] = {}
            sub_labels: dict[str, str] = {}
            zones: list[str] = []
            severity: SeverityEnum | None = None

            # if activity is alert category mark this review as alert
            if severity != SeverityEnum.alert and activity.has_activity_category(
                SeverityEnum.alert
            ):
                severity = SeverityEnum.alert

            # if object is detection label and not already higher severity
            # mark this review as detection
            if not severity and activity.has_activity_category(SeverityEnum.detection):
                severity = SeverityEnum.detection

            for object in activity.get_all_objects():
                if not object["sub_label"]:
                    detections[object["id"]] = object["label"]
                elif object["sub_label"][0] in self.config.all_attributes:
                    detections[object["id"]] = object["sub_label"][0]
                else:
                    detections[object["id"]] = f"{object['label']}-verified"
                    sub_labels[object["id"]] = object["sub_label"][0]

                for zone in object["current_zones"]:
                    if zone not in zones:
                        zones.append(zone)

            if severity:
                new_segment = PendingReviewSegment(
                    camera,
                    frame_time,
                    severity,
                    detections,
                    sub_labels=sub_labels,
                    audio=set(),
                    zones=zones,
                )
                self._activate_segment(new_segment)

                try:
                    yuv_frame = self.frame_manager.get(
                        frame_name, camera_config.frame_shape_yuv, frame_time
                    )

                    if yuv_frame is None:
                        logger.debug(f"Failed to get frame {frame_name} from SHM")
                        return

                    new_segment.update_frame(
                        camera_config, yuv_frame, activity.get_all_objects()
                    )
                    self._publish_segment_start(new_segment)
                except FileNotFoundError:
                    return

    def run(self) -> None:
        while not self.stop_event.is_set():
            # check if there is an updated config
            updated_topics = self.config_subscriber.check_for_updates()

            if "record" in updated_topics:
                for camera in updated_topics["record"]:
                    self.forcibly_end_segment(camera)

            if "enabled" in updated_topics:
                for camera in updated_topics["enabled"]:
                    self.forcibly_end_segment(camera)

            if "remove" in updated_topics:
                for camera in updated_topics["remove"]:
                    self._handle_camera_removed(camera)

            result = self.detection_subscriber.check_for_update(timeout=1)

            if not result:
                continue

            topic, data = result

            if not topic or not data:
                continue

            if topic == DetectionTypeEnum.video.value:
                (
                    camera,
                    frame_name,
                    frame_time,
                    current_tracked_objects,
                    _,
                    _,
                ) = data
            elif topic == DetectionTypeEnum.audio.value:
                (
                    camera,
                    frame_time,
                    _,
                    audio_detections,
                ) = data
            elif (
                topic == DetectionTypeEnum.api.value
                or topic == DetectionTypeEnum.lpr.value
            ):
                (
                    camera,
                    frame_time,
                    manual_info,
                ) = data

                if camera not in self.indefinite_events:
                    self.indefinite_events[camera] = {}
            elif topic == DetectionTypeEnum.classification_state.value:
                (camera, classification_change) = data
            elif topic == DetectionTypeEnum.falling_object.value:
                (
                    camera,
                    frame_name,
                    frame_time,
                    falling_info,
                ) = data
            else:
                continue

            if camera not in self.config.cameras:
                continue

            if (
                not self.config.cameras[camera].enabled
                or not self.config.cameras[camera].record.enabled
            ):
                continue

            if topic == DetectionTypeEnum.classification_state:
                self.handle_classification_state_change(camera, classification_change)
                continue

            if topic == DetectionTypeEnum.falling_object.value:
                self.handle_falling_object_event(
                    camera, frame_name, frame_time, falling_info
                )
                continue

            current_segment = self.active_review_segments.get(camera)

            # Check if the current segment should be processed based on enabled settings
            if current_segment:
                if (
                    current_segment.severity == SeverityEnum.alert
                    and not self.config.cameras[camera].review.alerts.enabled
                ) or (
                    current_segment.severity == SeverityEnum.detection
                    and not self.config.cameras[camera].review.detections.enabled
                ):
                    self.forcibly_end_segment(camera)
                    continue

            # If we reach here, the segment can be processed (if it exists)
            if current_segment is not None:
                if topic == DetectionTypeEnum.video:
                    self.update_existing_segment(
                        current_segment,
                        frame_name,
                        frame_time,
                        current_tracked_objects,
                    )
                elif topic == DetectionTypeEnum.audio and len(audio_detections) > 0:
                    camera_config = self.config.cameras[camera]

                    for audio in audio_detections:
                        if (
                            audio in camera_config.review.alerts.labels
                            and camera_config.review.alerts.enabled
                        ):
                            current_segment.audio.add(audio)
                            current_segment.severity = SeverityEnum.alert
                            current_segment.last_alert_time = frame_time
                        elif (
                            camera_config.review.detections.labels is None
                            or audio in camera_config.review.detections.labels
                        ) and camera_config.review.detections.enabled:
                            current_segment.audio.add(audio)
                            current_segment.last_detection_time = frame_time
                elif topic == DetectionTypeEnum.api or topic == DetectionTypeEnum.lpr:
                    if manual_info["state"] == ManualEventState.complete:
                        current_segment.add_manual_detection(manual_info)
                        if topic == DetectionTypeEnum.api:
                            severity = self.get_manual_event_severity(
                                camera, manual_info["label"]
                            )

                            if severity == SeverityEnum.alert:
                                current_segment.severity = SeverityEnum.alert
                                current_segment.last_alert_time = manual_info[
                                    "end_time"
                                ]
                            elif severity == SeverityEnum.detection:
                                current_segment.last_detection_time = manual_info[
                                    "end_time"
                                ]
                        elif (
                            topic == DetectionTypeEnum.lpr
                            and self.config.cameras[camera].review.detections.enabled
                        ):
                            current_segment.severity = SeverityEnum.detection
                            current_segment.last_alert_time = manual_info["end_time"]
                    elif manual_info["state"] == ManualEventState.start:
                        self.indefinite_events[camera][manual_info["event_id"]] = (
                            manual_info["label"]
                        )
                        current_segment.add_manual_detection(manual_info)
                        if topic == DetectionTypeEnum.api:
                            if (
                                self.get_manual_event_severity(
                                    camera, manual_info["label"]
                                )
                                == SeverityEnum.alert
                            ):
                                current_segment.severity = SeverityEnum.alert
                        elif (
                            topic == DetectionTypeEnum.lpr
                            and self.config.cameras[camera].review.detections.enabled
                        ):
                            current_segment.severity = SeverityEnum.detection

                        # temporarily make it so this event can not end
                        current_segment.last_alert_time = sys.maxsize
                        current_segment.last_detection_time = sys.maxsize
                    elif manual_info["state"] == ManualEventState.end:
                        event_id = manual_info["event_id"]

                        if event_id in self.indefinite_events[camera]:
                            self.indefinite_events[camera].pop(event_id)

                            if len(self.indefinite_events[camera]) == 0:
                                current_segment.last_alert_time = manual_info[
                                    "end_time"
                                ]
                                current_segment.last_detection_time = manual_info[
                                    "end_time"
                                ]
                        else:
                            logger.error(
                                f"Event with ID {event_id} has a set duration and can not be ended manually."
                            )
            else:
                if topic == DetectionTypeEnum.video:
                    if (
                        self.config.cameras[camera].review.alerts.enabled
                        or self.config.cameras[camera].review.detections.enabled
                    ):
                        self.check_if_new_segment(
                            camera,
                            frame_name,
                            frame_time,
                            current_tracked_objects,
                        )
                elif topic == DetectionTypeEnum.audio and len(audio_detections) > 0:
                    severity = None

                    camera_config = self.config.cameras[camera]
                    detections = set()

                    for audio in audio_detections:
                        if (
                            audio in camera_config.review.alerts.labels
                            and camera_config.review.alerts.enabled
                        ):
                            detections.add(audio)
                            severity = SeverityEnum.alert
                        elif (
                            camera_config.review.detections.labels is None
                            or audio in camera_config.review.detections.labels
                        ) and camera_config.review.detections.enabled:
                            detections.add(audio)

                            if not severity:
                                severity = SeverityEnum.detection

                    if severity:
                        self._activate_segment(
                            PendingReviewSegment(
                                camera,
                                frame_time,
                                severity,
                                {},
                                {},
                                [],
                                detections,
                            )
                        )
                elif topic == DetectionTypeEnum.api:
                    # the event's segment has already ended
                    if manual_info["state"] == ManualEventState.end:
                        self.indefinite_events[camera].pop(
                            manual_info["event_id"], None
                        )
                        continue

                    severity = self.get_manual_event_severity(
                        camera, manual_info["label"]
                    )

                    if severity:
                        api_segment = PendingReviewSegment(
                            camera,
                            frame_time,
                            severity,
                            {},
                            {},
                            [],
                            set(),
                        )
                        api_segment.add_manual_detection(manual_info)
                        self._activate_segment(api_segment)

                        if manual_info["state"] == ManualEventState.start:
                            self.indefinite_events[camera][manual_info["event_id"]] = (
                                manual_info["label"]
                            )
                            # temporarily make it so this event can not end
                            api_segment.last_alert_time = sys.maxsize
                            api_segment.last_detection_time = sys.maxsize
                        elif manual_info["state"] == ManualEventState.complete:
                            api_segment.last_alert_time = manual_info["end_time"]
                            api_segment.last_detection_time = manual_info["end_time"]
                    else:
                        logger.warning(
                            f"Manual event API has been called for {camera}, but alerts and detections are disabled. This manual event will not appear as an alert or detection."
                        )
                elif topic == DetectionTypeEnum.lpr:
                    if self.config.cameras[camera].review.detections.enabled:
                        lpr_segment = PendingReviewSegment(
                            camera,
                            frame_time,
                            SeverityEnum.detection,
                            {},
                            {},
                            [],
                            set(),
                        )
                        lpr_segment.add_manual_detection(manual_info)
                        self._activate_segment(lpr_segment)

                        if manual_info["state"] == ManualEventState.start:
                            self.indefinite_events[camera][manual_info["event_id"]] = (
                                manual_info["label"]
                            )
                            # temporarily make it so this event can not end
                            lpr_segment.last_alert_time = sys.maxsize
                            lpr_segment.last_detection_time = sys.maxsize
                        elif manual_info["state"] == ManualEventState.complete:
                            lpr_segment.last_alert_time = manual_info["end_time"]
                            lpr_segment.last_detection_time = manual_info["end_time"]
                    else:
                        logger.warning(
                            f"Dedicated LPR camera API has been called for {camera}, but detections are disabled. LPR events will not appear as a detection."
                        )

        self.config_subscriber.stop()
        self.requestor.stop()
        self.detection_subscriber.stop()
        logger.info("Exiting review maintainer...")
