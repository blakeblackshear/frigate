"""Post processor for review items to get descriptions."""

import copy
import datetime
import logging
import math
import os
import shutil
import threading
from pathlib import Path
from typing import Any, cast

import cv2
from peewee import DoesNotExist
from playhouse.shortcuts import model_to_dict
from titlecase import titlecase

from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.comms.inter_process import InterProcessRequestor
from frigate.config import FrigateConfig
from frigate.config.camera import CameraConfig
from frigate.config.camera.camera import CameraTypeEnum
from frigate.config.camera.review import (
    GenAIReviewConfig,
    ImageSourceEnum,
    ReviewFrameModeEnum,
)
from frigate.const import (
    ATTRIBUTE_LABEL_DISPLAY_MAP,
    CACHE_DIR,
    CLIPS_DIR,
    STREAM_TYPE_MAIN,
    UPDATE_REVIEW_DESCRIPTION,
)
from frigate.data_processing.types import PostProcessDataEnum
from frigate.genai import GenAIClient
from frigate.genai.manager import GenAIClientManager
from frigate.models import Event, Recordings, ReviewSegment
from frigate.output.preview import is_camera_preview_frame
from frigate.util.builtin import EventsPerSecond, InferenceSpeed
from frigate.util.image import get_image_from_recording
from frigate.util.recording_coverage import recording_overlap

from ..post.api import PostProcessorApi
from ..types import DataProcessorMetrics
from .review_annotations import build_frame_captions, describe_classification_change

logger = logging.getLogger(__name__)

RECORDING_BUFFER_EXTENSION_PERCENT = 0.10
MIN_RECORDING_DURATION = 10
MAX_IMAGE_TOKENS = 24000
MAX_FRAMES_PER_SECOND = 1
MAX_ANNOTATED_FRAMES = 28


class ReviewDescriptionProcessor(PostProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        requestor: InterProcessRequestor,
        metrics: DataProcessorMetrics,
        genai_manager: GenAIClientManager,
    ):
        super().__init__(config, metrics, None)
        self.requestor = requestor
        self.metrics = metrics
        self.genai_manager = genai_manager
        self.review_desc_speed = InferenceSpeed(self.metrics.review_desc_speed)
        self.review_desc_dps = EventsPerSecond()
        self.review_desc_dps.start()

        # one review's ffmpeg extraction at a time, as on the maintainer loop
        self._frame_extraction_lock = threading.Lock()

    def calculate_frame_count(
        self,
        camera: str,
        duration: float,
        image_source: ImageSourceEnum = ImageSourceEnum.preview,
        height: int = 480,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> int:
        """Calculate optimal number of frames based on event duration, context size,
        image source, and resolution.

        Per-image token cost is asked of the GenAI provider so providers that know
        their model's true cost (e.g. llama.cpp can probe the loaded mmproj) can
        diverge from the default ~1-token-per-1250-pixels heuristic. The frame
        budget is bounded by:
          - remaining context window after prompt + response reservations
          - a fixed MAX_IMAGE_TOKENS ceiling
          - MAX_FRAMES_PER_SECOND x duration, to avoid drowning short events in
            near-duplicate frames where the model latches onto the redundant middle
            and skips the start/end action
          - MAX_ANNOTATED_FRAMES in annotated mode, where the tracking notes
            already carry the sequence
        """
        client = self.genai_manager.description_client

        if client is None:
            return 3

        context_size = client.get_context_size()
        camera_config = self.config.cameras[camera]

        detect_width = camera_config.detect.width
        detect_height = camera_config.detect.height

        if not detect_width or not detect_height:
            aspect_ratio = 16 / 9
        else:
            aspect_ratio = detect_width / detect_height

        if image_source == ImageSourceEnum.recordings:
            if aspect_ratio >= 1:
                # Landscape or square: constrain height
                width = int(height * aspect_ratio)
            else:
                # Portrait: constrain width
                width = height
                height = int(width / aspect_ratio)
        else:
            if aspect_ratio >= 1:
                # Landscape or square: constrain height
                target_height = 180
                width = int(target_height * aspect_ratio)
                height = target_height
            else:
                # Portrait: constrain width
                target_width = 180
                width = target_width
                height = int(target_width / aspect_ratio)

        tokens_per_image = client.estimate_image_tokens(width, height)
        prompt_tokens = 3800
        response_tokens = 300
        context_budget = context_size - prompt_tokens - response_tokens
        image_token_budget = min(context_budget, MAX_IMAGE_TOKENS)
        max_frames_by_tokens = int(image_token_budget / tokens_per_image)
        max_frames_by_duration = int(duration * MAX_FRAMES_PER_SECOND)
        max_frames = min(max_frames_by_tokens, max_frames_by_duration)

        if frame_mode == ReviewFrameModeEnum.annotated_frames:
            max_frames = min(max_frames, MAX_ANNOTATED_FRAMES)

        return max(max_frames, 3)

    def process_data(
        self, data: dict[str, Any], data_type: PostProcessDataEnum
    ) -> None:
        self.metrics.review_desc_dps.value = self.review_desc_dps.eps()

        if data_type != PostProcessDataEnum.review:
            return

        if self.genai_manager.description_client is None:
            return

        camera = data["after"]["camera"]
        camera_config = self.config.cameras.get(camera)

        if camera_config is None:
            return

        if camera_config.type == CameraTypeEnum.falling_object:
            return

        if not camera_config.review.genai.enabled:
            return

        id = data["after"]["id"]

        if data["type"] == "new" or data["type"] == "update":
            return
        else:
            final_data = data["after"]

            if (
                final_data["severity"] == "alert"
                and not camera_config.review.genai.alerts
            ):
                return
            elif (
                final_data["severity"] == "detection"
                and not camera_config.review.genai.detections
            ):
                return

            threading.Thread(
                target=self._describe_finished_review,
                name=f"review_description_{id}",
                daemon=True,
                args=(
                    camera_config,
                    final_data,
                    camera_config.review.genai.image_source,
                ),
            ).start()

    def _describe_finished_review(
        self,
        camera_config: CameraConfig,
        final_data: dict[str, Any],
        image_source: ImageSourceEnum,
        preview_fallback: bool = True,
        named_objects: list[tuple[str, str]] | None = None,
    ) -> None:
        """Gather frames for a finished review item and start its description.

        Runs off the maintainer loop since recording frames shell out to ffmpeg
        once per frame.
        """
        camera = final_data["camera"]
        id = final_data["id"]
        genai_config = camera_config.review.genai
        frames: list[tuple[bytes, float]] = []

        if image_source == ImageSourceEnum.recordings:
            buffer_extension = get_recording_buffer_extension(
                final_data["end_time"] - final_data["start_time"]
            )
            with self._frame_extraction_lock:
                frames = self.get_recording_frames(
                    camera,
                    final_data["start_time"] - buffer_extension,
                    final_data["end_time"] + buffer_extension,
                    height=480,  # Use 480p for good balance between quality and token usage
                    frame_mode=genai_config.frame_mode,
                )

            if frames:
                if genai_config.debug_save_thumbnails:
                    self.save_debug_recording_frames(id, frames)
            elif not preview_fallback:
                logger.error("No recording frames are available for review item %s", id)
                return
            else:
                logger.warning(
                    "No recording frames found for %s, falling back to preview frames",
                    camera,
                )

        if not frames:
            frames = self.get_preview_frames_as_bytes(
                camera,
                final_data["start_time"],
                final_data["end_time"],
                final_data["thumb_path"],
                id,
                genai_config.debug_save_thumbnails,
                genai_config.frame_mode,
            )

        self.start_analysis(camera_config, final_data, frames, named_objects)

    def handle_request(self, topic: str, request_data: dict[str, Any]) -> str | None:
        if topic == EmbeddingsRequestEnum.regenerate_review_description.value:
            review_id = request_data["review_id"]
            logger.debug("Found GenAI Review description request for %s", review_id)

            # frame extraction shells out to ffmpeg once per frame, so run the
            # whole thing off the maintainer loop and answer the caller now
            threading.Thread(
                target=self.regenerate_description,
                name=f"regenerate_review_description_{review_id}",
                daemon=True,
                args=(review_id,),
            ).start()
            return "started"
        elif topic == EmbeddingsRequestEnum.summarize_review.value:
            start_ts = request_data["start_ts"]
            end_ts = request_data["end_ts"]
            logger.debug(
                f"Found GenAI Review Summary request for {start_ts} to {end_ts}"
            )

            # Query all review segments with camera and time information
            segments: list[dict[str, Any]] = [
                {
                    "camera": r["camera"].replace("_", " ").title(),
                    "start_time": r["start_time"],
                    "end_time": r["end_time"],
                    "metadata": r["data"]["metadata"],
                    "state_changes": [
                        describe_classification_change(change)
                        for change in sorted_classification_state_changes(r["data"])
                    ],
                }
                for r in (
                    ReviewSegment.select(
                        ReviewSegment.camera,
                        ReviewSegment.start_time,
                        ReviewSegment.end_time,
                        ReviewSegment.data,
                    )
                    .where(
                        (ReviewSegment.data["metadata"].is_null(False))
                        & (ReviewSegment.start_time < end_ts)
                        & (ReviewSegment.end_time > start_ts)
                    )
                    .order_by(ReviewSegment.start_time.asc())
                    .dicts()
                    .iterator()
                )
            ]

            if len(segments) == 0:
                logger.debug("No review items with metadata found during time period")
                return "No activity was found during this time period."

            # Identify primary items (important items that need review)
            primary_segments = [
                seg
                for seg in segments
                if seg["metadata"].get("potential_threat_level", 0) > 0
                or seg["metadata"].get("other_concerns")
            ]

            if not primary_segments:
                return "No concerns were found during this time period."

            # Build hierarchical structure: each primary event with its contextual items
            events_with_context = []

            for primary_seg in primary_segments:
                # Start building the primary event structure
                primary_item = copy.deepcopy(primary_seg["metadata"])
                primary_item["camera"] = primary_seg["camera"]
                primary_item["start_time"] = primary_seg["start_time"]
                primary_item["end_time"] = primary_seg["end_time"]

                if primary_seg["state_changes"]:
                    primary_item["state_changes"] = primary_seg["state_changes"]

                # Find overlapping contextual items from other cameras
                primary_start = primary_seg["start_time"]
                primary_end = primary_seg["end_time"]
                primary_camera = primary_seg["camera"]
                contextual_items = []
                seen_contextual_cameras = set()

                for seg in segments:
                    seg_camera = seg["camera"]

                    if seg_camera == primary_camera:
                        continue

                    if seg in primary_segments:
                        continue

                    seg_start = seg["start_time"]
                    seg_end = seg["end_time"]

                    if seg_start < primary_end and primary_start < seg_end:
                        # Avoid duplicates if same camera has multiple overlapping
                        # segments. One with state changes is kept as its own item
                        # so each change stays within its item's time range.
                        if (
                            seg_camera in seen_contextual_cameras
                            and not seg["state_changes"]
                        ):
                            continue

                        contextual_item = copy.deepcopy(seg["metadata"])
                        contextual_item["camera"] = seg_camera
                        contextual_item["start_time"] = seg_start
                        contextual_item["end_time"] = seg_end

                        if seg["state_changes"]:
                            contextual_item["state_changes"] = seg["state_changes"]

                        contextual_items.append(contextual_item)
                        seen_contextual_cameras.add(seg_camera)

                # Add context array to primary item
                primary_item["context"] = contextual_items
                events_with_context.append(primary_item)

            total_context_items = sum(
                len(event.get("context", [])) for event in events_with_context
            )
            logger.debug(
                f"Summary includes {len(events_with_context)} primary events with "
                f"{total_context_items} total contextual items"
            )

            if self.config.review.genai.debug_save_thumbnails:
                Path(
                    os.path.join(CLIPS_DIR, "genai-requests", f"{start_ts}-{end_ts}")
                ).mkdir(parents=True, exist_ok=True)

            client = self.genai_manager.description_client

            if client is None:
                return None

            return client.generate_review_summary(
                start_ts,
                end_ts,
                events_with_context,
                self.config.review.genai.preferred_language,
                self.config.review.genai.debug_save_thumbnails,
            )
        else:
            return None

    def regenerate_description(self, review_id: str) -> None:
        """Re-run a finished review item through the description process.

        Frames always come from recordings: preview frames only live in the
        cache briefly and are much harder to sample from once they have been
        compressed into a preview clip. Alerts and detections are both accepted
        regardless of the per-camera alerts/detections toggles, since the run
        was asked for explicitly.
        """
        client = self.genai_manager.description_client

        if client is None:
            logger.error("No GenAI provider is assigned the descriptions role")
            return

        try:
            review: ReviewSegment = ReviewSegment.get(ReviewSegment.id == review_id)
        except DoesNotExist:
            logger.error(
                "Review item %s not found for description generation", review_id
            )
            return

        camera_config = self.config.cameras.get(str(review.camera))

        if camera_config is None:
            logger.error("Camera %s no longer exists", review.camera)
            return

        if camera_config.type == CameraTypeEnum.falling_object:
            logger.info(
                "Skipping GenAI review description for falling object camera %s",
                review.camera,
            )
            return

        if not camera_config.review.genai.enabled:
            logger.error(
                "GenAI review descriptions are not enabled for %s", review.camera
            )
            return

        final_data = model_to_dict(review)

        if final_data["end_time"] is None:
            logger.error("Review item %s has not ended yet", review_id)
            return

        self._describe_finished_review(
            camera_config,
            final_data,
            ImageSourceEnum.recordings,
            preview_fallback=False,
            named_objects=get_named_objects(
                final_data["data"].get("detections") or [],
                self.config.all_attributes,
            ),
        )

    def start_analysis(
        self,
        camera_config: CameraConfig,
        final_data: dict[str, Any],
        frames: list[tuple[bytes, float]],
        named_objects: list[tuple[str, str]] | None = None,
    ) -> None:
        """Kick off description generation for a review item in the background."""
        thumbs = [frame for frame, _ in frames]
        captions: list[str] = []

        if (
            camera_config.review.genai.frame_mode
            == ReviewFrameModeEnum.annotated_frames
        ):
            captions = build_frame_captions(
                final_data["data"].get("detections") or [],
                [timestamp for _, timestamp in frames],
                sorted_classification_state_changes(final_data["data"]),
            )

            if not captions:
                logger.debug(
                    "No tracking annotations for review item %s, sending plain frames",
                    final_data["id"],
                )

        self.review_desc_dps.update()
        threading.Thread(
            target=run_analysis,
            args=(
                self.requestor,
                self.genai_manager.description_client,
                self.review_desc_speed,
                camera_config,
                final_data,
                thumbs,
                captions,
                camera_config.review.genai,
                sorted(self.config.all_labels),
                self.config.all_attributes,
                named_objects,
            ),
        ).start()

    def save_debug_recording_frames(
        self, review_id: str, frames: list[tuple[bytes, float]]
    ) -> None:
        """Write the recording frames sent to the provider out for debugging."""
        Path(os.path.join(CLIPS_DIR, "genai-requests", review_id)).mkdir(
            parents=True, exist_ok=True
        )

        for idx, (frame_bytes, _) in enumerate(frames):
            with open(
                os.path.join(CLIPS_DIR, f"genai-requests/{review_id}/{idx}.jpg"),
                "wb",
            ) as f:
                f.write(frame_bytes)

    def get_cache_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[str, float]]:
        """Preview frame paths paired with the time each one was captured."""
        preview_dir = os.path.join(CACHE_DIR, "preview_frames")
        file_start = f"preview_{camera}-"
        start_file = f"{file_start}{start_time}.webp"
        end_file = f"{file_start}{end_time}.webp"

        camera_files = [
            entry.name
            for entry in os.scandir(preview_dir)
            if is_camera_preview_frame(entry.name, camera)
        ]
        camera_files.sort()

        all_frames: list[str] = []

        for file in camera_files:
            if file < start_file:
                if len(all_frames):
                    all_frames[0] = os.path.join(preview_dir, file)
                else:
                    all_frames.append(os.path.join(preview_dir, file))

                continue

            if file > end_file:
                all_frames.append(os.path.join(preview_dir, file))
                break

            all_frames.append(os.path.join(preview_dir, file))

        frame_count = len(all_frames)
        desired_frame_count = self.calculate_frame_count(
            camera,
            duration=end_time - start_time,
            frame_mode=frame_mode,
        )

        def with_timestamp(path: str) -> tuple[str, float]:
            # Preview frames are named preview_<camera>-<timestamp>.webp
            stem = os.path.basename(path).removesuffix(".webp")

            try:
                return (path, float(stem.removeprefix(file_start)))
            except ValueError:
                return (path, start_time)

        if frame_count <= desired_frame_count:
            return [with_timestamp(f) for f in all_frames]

        selected_frames = []
        step_size = (frame_count - 1) / (desired_frame_count - 1)

        for i in range(desired_frame_count):
            index = round(i * step_size)
            selected_frames.append(with_timestamp(all_frames[index]))

        return selected_frames

    def get_recording_frames(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        height: int = 480,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[bytes, float]]:
        """Get frames from recordings paired with the time each was captured."""
        duration = end_time - start_time
        desired_frame_count = self.calculate_frame_count(
            camera, duration, ImageSourceEnum.recordings, height, frame_mode
        )

        # Calculate evenly spaced timestamps throughout the duration
        if desired_frame_count == 1:
            timestamps = [start_time + duration / 2]
        else:
            step = duration / (desired_frame_count - 1)
            timestamps = [start_time + (i * step) for i in range(desired_frame_count)]

        def extract_frame_from_recording(ts: float) -> bytes | None:
            """Extract a single frame from recording at given timestamp."""
            try:
                recording = (
                    Recordings.select(
                        Recordings.path,
                        Recordings.start_time,
                    )
                    .where(recording_overlap(ts, ts))
                    .where(Recordings.camera == camera)
                    .where(Recordings.stream_type == STREAM_TYPE_MAIN)
                    .order_by(Recordings.start_time.desc())
                    .limit(1)
                    .get()
                )

                # start_time is a DateTimeField holding a unix timestamp
                time_in_segment = ts - cast(float, recording.start_time)
                return get_image_from_recording(
                    self.config.ffmpeg,
                    recording.path,
                    time_in_segment,
                    "mjpeg",
                    height=height,
                )
            except DoesNotExist:
                return None

        frames: list[tuple[bytes, float]] = []

        for timestamp in timestamps:
            try:
                # Try to extract frame at exact timestamp
                image_data = extract_frame_from_recording(timestamp)

                if not image_data:
                    # Try with rounded timestamp as fallback
                    rounded_timestamp = math.ceil(timestamp)
                    image_data = extract_frame_from_recording(rounded_timestamp)

                if image_data:
                    frames.append((image_data, timestamp))
                else:
                    logger.warning(
                        f"No recording found for {camera} at timestamp {timestamp}"
                    )
            except Exception as e:
                logger.error(
                    f"Error extracting frame from recording for {camera} at {timestamp}: {e}"
                )
                continue

        return frames

    def get_preview_frames_as_bytes(
        self,
        camera: str,
        start_time: float,
        end_time: float,
        thumb_path_fallback: str,
        review_id: str,
        save_debug: bool,
        frame_mode: ReviewFrameModeEnum = ReviewFrameModeEnum.frames,
    ) -> list[tuple[bytes, float]]:
        """Get preview frames and convert them to JPEG bytes.

        Args:
            camera: Camera name
            start_time: Start timestamp
            end_time: End timestamp
            thumb_path_fallback: Fallback thumbnail path if no preview frames found
            review_id: Review item ID for debug saving
            save_debug: Whether to save debug thumbnails

        Returns:
            List of (JPEG image bytes, capture timestamp) pairs
        """
        frame_paths = self.get_cache_frames(camera, start_time, end_time, frame_mode)
        if not frame_paths:
            frame_paths = [(thumb_path_fallback, start_time)]

        thumbs: list[tuple[bytes, float]] = []
        for idx, (thumb_path, timestamp) in enumerate(frame_paths):
            thumb_data = cv2.imread(thumb_path)

            if thumb_data is None:
                logger.warning(  # type: ignore[unreachable]
                    "Could not read preview frame at %s, skipping", thumb_path
                )
                continue

            ret, jpg = cv2.imencode(
                ".jpg", thumb_data, [int(cv2.IMWRITE_JPEG_QUALITY), 100]
            )
            if ret:
                thumbs.append((jpg.tobytes(), timestamp))

            if save_debug:
                Path(os.path.join(CLIPS_DIR, "genai-requests", review_id)).mkdir(
                    parents=True, exist_ok=True
                )
                shutil.copy(
                    thumb_path,
                    os.path.join(CLIPS_DIR, f"genai-requests/{review_id}/{idx}.webp"),
                )

        return thumbs


def get_recording_buffer_extension(duration: float) -> float:
    """Seconds of padding to add to each side of a review item when pulling
    recording frames, so brief items still carry enough context."""
    buffer_extension = min(5, duration * RECORDING_BUFFER_EXTENSION_PERCENT)

    # Ensure minimum total duration for short review items
    # This provides better context for brief events
    if duration + (2 * buffer_extension) < MIN_RECORDING_DURATION:
        # Expand buffer to reach minimum duration, still respecting max of 5s per side
        buffer_extension = min(5, (MIN_RECORDING_DURATION - duration) / 2)

    return buffer_extension


def sorted_classification_state_changes(
    review_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """A review item's state classification changes in time order."""
    return sorted(
        review_data.get("classification_state_changes") or [],
        key=lambda change: change["timestamp"],
    )


def format_classification_state_changes(
    changes: list[dict[str, Any]], start_time: float, end_time: float
) -> list[str]:
    """Phrase state classification changes with their timing in the activity.

    Changes are attached while the review item is active, which runs past its
    end_time by the review cutoff, and a few seconds before its start.
    """
    lines = []

    for change in changes:
        if change["timestamp"] < start_time:
            when = "just before the activity started"
        elif change["timestamp"] > end_time:
            when = "after the activity ended"
        else:
            when = f"{round(change['timestamp'] - start_time)}s into the activity"

        lines.append(f"{describe_classification_change(change)}, {when}")

    return lines


def get_named_objects(
    detection_ids: list[str], attribute_labels: list[str]
) -> list[tuple[str, str]]:
    """Get the label and sub label of each named tracked object in a review item.

    Editing a sub label after a review item ends rebuilds the stored sub_labels
    without verified_objects, so the stored lists can't be paired by position.
    """
    events = (
        Event.select(Event.label, Event.sub_label)
        .where(Event.id.in_(detection_ids), Event.sub_label.is_null(False))
        .order_by(Event.start_time)
    )

    # attribute sub labels (eg, delivery logos) are not names, which matches
    # how the review maintainer records them
    return [
        (event.label, event.sub_label)
        for event in events
        if event.sub_label and event.sub_label not in attribute_labels
    ]


def run_analysis(
    requestor: InterProcessRequestor,
    genai_client: GenAIClient,
    review_inference_speed: InferenceSpeed,
    camera_config: CameraConfig,
    final_data: dict[str, Any],
    thumbs: list[bytes],
    frame_captions: list[str],
    genai_config: GenAIReviewConfig,
    labelmap_objects: list[str],
    attribute_labels: list[str],
    named_objects: list[tuple[str, str]] | None,
) -> None:
    start = datetime.datetime.now().timestamp()

    # Format zone names using zone config friendly names if available
    formatted_zones = []
    for zone_name in final_data["data"]["zones"]:
        if zone_name in camera_config.zones:
            formatted_zones.append(
                camera_config.zones[zone_name].get_formatted_name(zone_name)
            )

    analytics_data = {
        "id": final_data["id"],
        "camera": camera_config.get_formatted_name(),
        "zones": formatted_zones,
        "start": datetime.datetime.fromtimestamp(final_data["start_time"]).strftime(
            "%A, %I:%M %p"
        ),
        "duration": round(final_data["end_time"] - final_data["start_time"]),
    }

    unified_objects = []

    objects_list = final_data["data"]["objects"]

    if named_objects is None:
        # live review items record a sub label for every verified object
        named_objects = [
            (verified_label.replace("-verified", ""), sub_label)
            for verified_label, sub_label in zip(
                final_data["data"]["verified_objects"],
                final_data["data"]["sub_labels"],
            )
        ]

    for label, sub_label in named_objects:
        object_type = label.replace("_", " ")
        name = titlecase(sub_label.replace("_", " "))
        unified_objects.append(f"{name} ← {object_type}")

    for label in objects_list:
        if "-verified" in label:
            continue
        elif label in labelmap_objects:
            object_type = label.replace("_", " ")

            if label in attribute_labels:
                display_name = ATTRIBUTE_LABEL_DISPLAY_MAP.get(label, object_type)
                unified_objects.append(f"{display_name} (delivery/service)")
            else:
                unified_objects.append(object_type)

    analytics_data["unified_objects"] = unified_objects
    analytics_data["classification_state_changes"] = (
        format_classification_state_changes(
            sorted_classification_state_changes(final_data["data"]),
            final_data["start_time"],
            final_data["end_time"],
        )
    )

    metadata = genai_client.generate_review_description(
        analytics_data,
        thumbs,
        genai_config.additional_concerns,
        genai_config.preferred_language,
        genai_config.debug_save_thumbnails,
        genai_config.activity_context_prompt,
        genai_config.response_style,
        frame_captions,
    )
    review_inference_speed.update(datetime.datetime.now().timestamp() - start)

    if not metadata:
        return None

    prev_data = copy.deepcopy(final_data)
    final_data["data"]["metadata"] = metadata.model_dump()
    requestor.send_data(
        UPDATE_REVIEW_DESCRIPTION,
        {
            "type": "genai",
            "before": {k: v for k, v in prev_data.items()},
            "after": {k: v for k, v in final_data.items()},
        },
    )
