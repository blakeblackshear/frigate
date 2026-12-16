"""Object classification APIs."""

import asyncio
import datetime
import logging
import os
import random
import shutil
import string
import threading
from typing import Any

import cv2
import numpy as np
from fastapi import APIRouter, Depends, Request, UploadFile
from fastapi.responses import JSONResponse
from peewee import DoesNotExist
from playhouse.shortcuts import model_to_dict

from frigate.api.auth import require_full_camera_access, require_role
from frigate.api.defs.request.classification_body import (
    AudioTranscriptionBody,
    DeleteFaceImagesBody,
    GenerateObjectExamplesBody,
    GenerateStateExamplesBody,
    RenameFaceBody,
)
from frigate.api.defs.response.classification_response import (
    FaceRecognitionResponse,
    FacesResponse,
)
from frigate.api.defs.response.generic_response import GenericResponse
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.config.camera import DetectConfig
from frigate.config.classification import ObjectClassificationType
from frigate.const import CLIPS_DIR, FACE_DIR, MODEL_CACHE_DIR
from frigate.data_processing.real_time.bird import (
    geomodel_week,
    map_classifier_to_geomodel,
    normalize_scientific_name,
)
from frigate.embeddings import EmbeddingsContext
from frigate.models import Event
from frigate.util.classification import (
    collect_object_classification_examples,
    collect_state_classification_examples,
    get_dataset_image_count,
    read_training_metadata,
    write_training_metadata,
)
from frigate.util.file import get_event_snapshot
from frigate.util.path import safe_join, sanitize_path_component

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.classification])

# concurrent collections for one model share its temp and train directories
example_collection_lock = asyncio.Lock()


# the bird geomodel is queried from the API process with a lazily created
# onnxruntime session; predictions are cached per (week, latitude, longitude)
# because the inference only depends on those three values
# reentrant: the query helpers acquire it inside the endpoint again
_geomodel_lock = threading.RLock()
_geomodel_state: dict[str, Any] = {}


def invalid_name_response(value: str) -> JSONResponse:
    """Response for a name that cannot be used as a path component."""
    return JSONResponse(
        content={"success": False, "message": f"Invalid name: {value}"},
        status_code=400,
    )


def _geomodel_query_session(model_path: str):
    """Lazily create (and recreate on file change) an onnxruntime session."""
    import onnxruntime

    mtime = os.path.getmtime(model_path)

    with _geomodel_lock:
        if _geomodel_state.get("mtime") != mtime or "session" not in _geomodel_state:
            _geomodel_state["session"] = onnxruntime.InferenceSession(
                model_path,
                providers=["CPUExecutionProvider"],
            )
            _geomodel_state["mtime"] = mtime
            # file changed, so cached scores from the prior model are stale
            _geomodel_state.pop("key", None)
            _geomodel_state.pop("scores", None)

        return _geomodel_state["session"]


def _geomodel_mapped_species(
    birdmap_path: str, labels_path: str
) -> dict[int, tuple[str, str]]:
    """Classifier names per geomodel species id that a label maps onto.

    The settings panel should only list species the bird classifier can
    actually produce, so ids without a classifier match are hidden. The
    served names are the classifier's scientific and common names because
    those are what events store and what the translation keys cover; the
    geomodel label file often uses a newer taxonomy (for example
    Nannus troglodytes instead of Troglodytes troglodytes).
    """
    mtimes = (os.path.getmtime(birdmap_path), os.path.getmtime(labels_path))

    with _geomodel_lock:
        if _geomodel_state.get("mapped_mtime") == mtimes:
            return _geomodel_state["mapped_species"]

        species_index: dict[str, int] = {}
        common_index: dict[str, int] = {}

        with open(labels_path) as f:
            for line in f:
                columns = line.rstrip("\n").split("\t")

                if len(columns) < 2:
                    continue

                next_id = len(species_index)
                species_index[normalize_scientific_name(columns[1])] = next_id

                if len(columns) >= 3:
                    common_index.setdefault(
                        normalize_scientific_name(columns[2]), next_id
                    )

        scientific_labels: dict[int, str] = {}
        common_labels: dict[int, str] = {}

        with open(birdmap_path) as f:
            for line in f:
                line = line.strip()
                start, end = line.find("("), line.rfind(")")

                if start == -1 or end <= start:
                    continue

                label_id = len(scientific_labels)
                scientific_labels[label_id] = line[:start].strip()
                common_labels[label_id] = line[start + 1 : end].strip()

        mapping = map_classifier_to_geomodel(
            scientific_labels, common_labels, species_index, common_index
        )

        # one entry per geomodel species; prefer the label closest to the
        # geomodel's scientific name and otherwise the simplest one
        mapped: dict[int, tuple[str, str]] = {}
        for label_id in sorted(mapping):
            geomodel_id = mapping[label_id]
            candidate = (
                scientific_labels[label_id],
                common_labels[label_id],
            )
            current = mapped.get(geomodel_id)

            if current is None:
                mapped[geomodel_id] = candidate
                continue

            if len(candidate[0].split()) < len(current[0].split()):
                mapped[geomodel_id] = candidate

        _geomodel_state["mapped_mtime"] = mtimes
        _geomodel_state["mapped_species"] = mapped

        return mapped


@router.get(
    "/classification/bird/geomodel",
    dependencies=[Depends(require_full_camera_access)],
    summary="Get bird species currently accepted by the geomodel",
    description="""Lists the bird species the BirdNET geomodel currently considers
    plausible at the configured latitude and longitude for the current week, sorted
    by predicted occurrence score and restricted to species the bird classifier
    maps onto the geomodel. Requires the bird geomodel to be enabled with a
    configured location; returns an error while the files are still
    downloading.""",
)
def get_geomodel_species(request: Request):
    """Return the classifier-mapped geomodel species that currently pass the filter."""
    config: FrigateConfig = request.app.frigate_config
    geomodel_config = config.classification.bird.geomodel

    if not geomodel_config.enabled or (
        geomodel_config.latitude is None or geomodel_config.longitude is None
    ):
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "message": "Bird geomodel is not enabled or has no configured location.",
            },
        )

    cache_dir = os.path.join(MODEL_CACHE_DIR, "bird")
    model_path = os.path.join(cache_dir, "geomodel.onnx")
    labels_path = os.path.join(cache_dir, "geomodel_labels.txt")
    birdmap_path = os.path.join(cache_dir, "birdmap.txt")

    if not (os.path.exists(model_path) and os.path.exists(labels_path)):
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "message": "Bird geomodel files are not downloaded yet.",
            },
        )

    if not os.path.exists(birdmap_path):
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "message": "Bird classification files are not downloaded yet.",
            },
        )

    week = geomodel_week(datetime.datetime.now().date())

    with _geomodel_lock:
        session = _geomodel_query_session(model_path)
        cache_key = (week, geomodel_config.latitude, geomodel_config.longitude)

        if _geomodel_state.get("key") != cache_key:
            model_input = np.array(
                [[geomodel_config.latitude, geomodel_config.longitude, week]],
                dtype=np.float32,
            )
            scores: np.ndarray = session.run(
                None, {session.get_inputs()[0].name: model_input}
            )[0][0]
            _geomodel_state["key"] = cache_key
            _geomodel_state["scores"] = scores

        scores = _geomodel_state["scores"]

    threshold = geomodel_config.threshold
    mapped = _geomodel_mapped_species(birdmap_path, labels_path)
    species = [
        {
            "name": classifier_name,
            "common_name": classifier_common,
            "score": round(float(scores[geomodel_id]), 4),
        }
        for geomodel_id, (classifier_name, classifier_common) in sorted(mapped.items())
        if scores[geomodel_id] >= threshold
    ]
    species.sort(key=lambda entry: entry["score"], reverse=True)

    return JSONResponse(
        content={"week": week, "threshold": threshold, "species": species}
    )


@router.get(
    "/faces",
    response_model=FacesResponse,
    summary="Get all registered faces",
    description="""Returns a dictionary mapping face names to lists of image filenames.
    Each key represents a registered face name, and the value is a list of image
    files associated with that face. Supported image formats include .webp, .png,
    .jpg, and .jpeg.""",
)
def get_faces():
    face_dict: dict[str, list[str]] = {}

    if not os.path.exists(FACE_DIR):
        return JSONResponse(status_code=200, content={})

    for name in os.listdir(FACE_DIR):
        face_dir = os.path.join(FACE_DIR, name)

        if not os.path.isdir(face_dir):
            continue

        face_dict[name] = []

        for file in filter(
            lambda f: f.lower().endswith((".webp", ".png", ".jpg", ".jpeg")),
            os.listdir(face_dir),
        ):
            face_dict[name].append(file)

    return JSONResponse(status_code=200, content=face_dict)


@router.post(
    "/faces/reprocess",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Reprocess a face training image",
    description="""Reprocesses a face training image to update the prediction.
    Requires face recognition to be enabled in the configuration. The training file
    must exist in the faces/train directory. Returns a success response or an error
    message if face recognition is not enabled or the training file is invalid.""",
)
def reclassify_face(request: Request, body: dict = None):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    json: dict[str, Any] = body or {}
    training_file = safe_join(FACE_DIR, "train", json.get("training_file", ""))

    if not training_file or not os.path.isfile(training_file):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Invalid filename or no file exists: {training_file}",
                }
            ),
            status_code=404,
        )

    context: EmbeddingsContext = request.app.embeddings
    response = context.reprocess_face(training_file)

    if not isinstance(response, dict):
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "Could not process request.",
            },
        )

    return JSONResponse(
        status_code=200 if response.get("success", True) else 400,
        content=response,
    )


@router.post(
    "/faces/train/{name}/classify",
    response_model=GenericResponse,
    summary="Classify and save a face training image",
    description="""Adds a training image to a specific face name for face recognition.
    Accepts either a training file from the train directory or an event_id to extract
    the face from. The image is saved to the face's directory and the face classifier
    is cleared to incorporate the new training data. Returns a success message with
    the new filename or an error if face recognition is not enabled, the file/event
    is invalid, or the face cannot be extracted.""",
)
def train_face(request: Request, name: str, body: dict = None):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    json: dict[str, Any] = body or {}
    training_file_name = json.get("training_file", "")
    training_file = (
        safe_join(FACE_DIR, "train", training_file_name) if training_file_name else None
    )
    event_id = json.get("event_id")

    if not training_file_name and not event_id:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "A training file or event_id must be passed.",
                }
            ),
            status_code=400,
        )

    if training_file_name and (
        training_file is None or not os.path.isfile(training_file)
    ):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Invalid filename or no file exists: {training_file_name}",
                }
            ),
            status_code=404,
        )

    sanitized_name = sanitize_path_component(name)
    new_file_folder = safe_join(FACE_DIR, name)

    if sanitized_name is None or new_file_folder is None:
        return invalid_name_response(name)

    new_name = f"{sanitized_name}-{datetime.datetime.now().timestamp()}.webp"

    os.makedirs(new_file_folder, exist_ok=True)

    if training_file_name:
        shutil.move(training_file, os.path.join(new_file_folder, new_name))
    else:
        try:
            event: Event = Event.get(Event.id == event_id)
        except DoesNotExist:
            return JSONResponse(
                content=(
                    {
                        "success": False,
                        "message": f"Invalid event_id or no event exists: {event_id}",
                    }
                ),
                status_code=404,
            )

        attributes = (event.data or {}).get("attributes") or []
        snapshot = get_event_snapshot(event) if attributes else None
        success = False

        if snapshot is not None:
            face_box = attributes[0]["box"]
            detect_config: DetectConfig = request.app.frigate_config.cameras[
                event.camera
            ].detect

            # crop onto the face box minus the bounding box itself
            x1 = int(face_box[0] * detect_config.width) + 2
            y1 = int(face_box[1] * detect_config.height) + 2
            x2 = x1 + int(face_box[2] * detect_config.width) - 4
            y2 = y1 + int(face_box[3] * detect_config.height) - 4
            face = snapshot[y1:y2, x1:x2]

            if face.size > 0:
                try:
                    success = cv2.imwrite(os.path.join(new_file_folder, new_name), face)
                except cv2.error:
                    logger.exception("Failed to save face image for %s", event_id)

        if not success:
            return JSONResponse(
                content=(
                    {
                        "success": False,
                        "message": "Invalid face box or no face exists",
                    }
                ),
                status_code=404,
            )

    context: EmbeddingsContext = request.app.embeddings
    context.clear_face_classifier()

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": f"Successfully saved {training_file_name} as {new_name}.",
            }
        ),
        status_code=200,
    )


@router.post(
    "/faces/{name}/create",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Create a new face name",
    description="""Creates a new folder for a face name in the faces directory.
    This is used to organize face training images. The face name is sanitized and
    spaces are replaced with underscores. Returns a success message or an error if
    face recognition is not enabled.""",
)
async def create_face(request: Request, name: str):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    face_folder = safe_join(FACE_DIR, name.replace(" ", "_"))

    if face_folder is None:
        return invalid_name_response(name)

    os.makedirs(face_folder, exist_ok=True)
    return JSONResponse(
        status_code=200,
        content={"success": False, "message": "Successfully created face folder."},
    )


@router.post(
    "/faces/{name}/register",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Register a face image",
    description="""Registers a face image for a specific face name by uploading an image file.
    The uploaded image is processed and added to the face recognition system. Returns a
    success response with details about the registration, or an error if face recognition
    is not enabled or the image cannot be processed.""",
)
def register_face(request: Request, name: str, file: UploadFile):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    if sanitize_path_component(name) is None:
        return invalid_name_response(name)

    context: EmbeddingsContext = request.app.embeddings
    result = None if context is None else context.register_face(name, file.file.read())

    if not isinstance(result, dict):
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "Could not process request. Try restarting Frigate.",
            },
        )

    return JSONResponse(
        status_code=200 if result.get("success", True) else 400,
        content=result,
    )


@router.post(
    "/faces/recognize",
    response_model=FaceRecognitionResponse,
    summary="Recognize a face from an uploaded image",
    description="""Recognizes a face from an uploaded image file by comparing it against
    registered faces in the system. Returns the recognized face name and confidence score,
    or an error if face recognition is not enabled or the image cannot be processed.""",
)
def recognize_face(request: Request, file: UploadFile):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    context: EmbeddingsContext = request.app.embeddings
    result = context.recognize_face(file.file.read())

    if not isinstance(result, dict):
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "message": "Could not process request. Try restarting Frigate.",
            },
        )

    return JSONResponse(
        status_code=200 if result.get("success", True) else 400,
        content=result,
    )


@router.post(
    "/faces/{name}/reclassify",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Reclassify a face image to a different name",
    description="""Moves a single face image from one person's folder to another.
    The image is moved and renamed, and the face classifier is cleared to
    incorporate the change. Returns a success message or an error if the
    image or target name is invalid.""",
)
def reclassify_face_image(request: Request, name: str, body: dict = None):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    json: dict[str, Any] = body or {}
    image_id = sanitize_path_component(json.get("id", ""))
    new_name = sanitize_path_component(json.get("new_name", ""))

    if not image_id or not new_name:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Both 'id' and 'new_name' are required.",
                }
            ),
            status_code=400,
        )

    if new_name == name:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "New name must differ from the current name.",
                }
            ),
            status_code=400,
        )

    source_folder = safe_join(FACE_DIR, name)
    target_folder = safe_join(FACE_DIR, new_name)

    if source_folder is None or target_folder is None:
        return invalid_name_response(name)

    source_file = os.path.join(source_folder, image_id)

    if not os.path.isfile(source_file):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Image not found: {image_id}",
                }
            ),
            status_code=404,
        )

    target_filename = f"{new_name}-{datetime.datetime.now().timestamp()}.webp"

    os.makedirs(target_folder, exist_ok=True)
    shutil.move(source_file, os.path.join(target_folder, target_filename))

    # Clean up empty source folder
    if os.path.exists(source_folder) and not os.listdir(source_folder):
        os.rmdir(source_folder)

    context: EmbeddingsContext = request.app.embeddings
    context.clear_face_classifier()

    return JSONResponse(
        content=({"success": True, "message": "Successfully reclassified face."}),
        status_code=200,
    )


@router.post(
    "/faces/{name}/delete",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete face images",
    description="""Deletes specific face images for a given face name. The image IDs must belong
    to the specified face folder. To delete an entire face folder, all image IDs in that
    folder must be sent. Returns a success message or an error if face recognition is not enabled.""",
)
def deregister_faces(request: Request, name: str, body: DeleteFaceImagesBody):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    sanitized_name = sanitize_path_component(name)

    if sanitized_name is None:
        return invalid_name_response(name)

    sanitized_ids = [
        component
        for component in map(sanitize_path_component, body.ids)
        if component is not None
    ]

    context: EmbeddingsContext = request.app.embeddings
    context.delete_face_ids(sanitized_name, sanitized_ids)
    return JSONResponse(
        content=({"success": True, "message": "Successfully deleted faces."}),
        status_code=200,
    )


@router.put(
    "/faces/{old_name}/rename",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Rename a face name",
    description="""Renames a face name in the system. The old name must exist and the new
    name must be valid. Returns a success message or an error if face recognition is not enabled.""",
)
def rename_face(request: Request, old_name: str, body: RenameFaceBody):
    if not request.app.frigate_config.face_recognition.enabled:
        return JSONResponse(
            status_code=400,
            content={"message": "Face recognition is not enabled.", "success": False},
        )

    context: EmbeddingsContext = request.app.embeddings
    try:
        context.rename_face(old_name, body.new_name)
        return JSONResponse(
            content={
                "success": True,
                "message": f"Successfully renamed face to {body.new_name}.",
            },
            status_code=200,
        )
    except ValueError as e:
        logger.error(e)
        return JSONResponse(
            status_code=400,
            content={
                "message": "Error renaming face. Check Frigate logs.",
                "success": False,
            },
        )


@router.put(
    "/lpr/reprocess",
    summary="Reprocess a license plate",
    description="""Reprocesses a license plate image to update the plate.
    Requires license plate recognition to be enabled in the configuration. The event_id
    must exist in the database. Returns a success message or an error if license plate
    recognition is not enabled or the event_id is invalid.""",
)
def reprocess_license_plate(request: Request, event_id: str):
    if not request.app.frigate_config.lpr.enabled:
        message = "License plate recognition is not enabled."
        logger.error(message)
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": message,
                }
            ),
            status_code=400,
        )

    try:
        event = Event.get(Event.id == event_id)
    except DoesNotExist:
        message = f"Event {event_id} not found"
        logger.error(message)
        return JSONResponse(
            content=({"success": False, "message": message}), status_code=404
        )

    context: EmbeddingsContext = request.app.embeddings
    response = context.reprocess_plate(model_to_dict(event))

    return JSONResponse(
        content=response,
        status_code=200,
    )


@router.put(
    "/reindex",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Reindex embeddings",
    description="""Reindexes the embeddings for all tracked objects.
    Requires semantic search to be enabled in the configuration. Returns a success message or an error if semantic search is not enabled.""",
)
def reindex_embeddings(request: Request):
    if not request.app.frigate_config.semantic_search.enabled:
        message = (
            "Cannot reindex tracked object embeddings, Semantic Search is not enabled."
        )
        logger.error(message)
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": message,
                }
            ),
            status_code=400,
        )

    context: EmbeddingsContext = request.app.embeddings
    response = context.reindex_embeddings()

    if response == "started":
        return JSONResponse(
            content={
                "success": True,
                "message": "Embeddings reindexing has started.",
            },
            status_code=202,  # 202 Accepted
        )
    elif response == "in_progress":
        return JSONResponse(
            content={
                "success": False,
                "message": "Embeddings reindexing is already in progress.",
            },
            status_code=409,  # 409 Conflict
        )
    else:
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to start reindexing.",
            },
            status_code=500,
        )


@router.put(
    "/audio/transcribe",
    response_model=GenericResponse,
    summary="Transcribe audio",
    description="""Transcribes audio from a specific event.
    Requires audio transcription to be enabled in the configuration. The event_id
    must exist in the database. Returns a success message or an error if audio transcription is not enabled or the event_id is invalid.""",
)
def transcribe_audio(request: Request, body: AudioTranscriptionBody):
    event_id = body.event_id

    try:
        event = Event.get(Event.id == event_id)
    except DoesNotExist:
        message = f"Event {event_id} not found"
        logger.error(message)
        return JSONResponse(
            content=({"success": False, "message": message}), status_code=404
        )

    if not request.app.frigate_config.cameras[event.camera].audio_transcription.enabled:
        message = f"Audio transcription is not enabled for {event.camera}."
        logger.error(message)
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": message,
                }
            ),
            status_code=400,
        )

    context: EmbeddingsContext = request.app.embeddings
    response = context.transcribe_audio(model_to_dict(event))

    if response == "started":
        return JSONResponse(
            content={
                "success": True,
                "message": "Audio transcription has started.",
            },
            status_code=202,  # 202 Accepted
        )
    elif response == "in_progress":
        return JSONResponse(
            content={
                "success": False,
                "message": "Audio transcription for a speech event is currently in progress. Try again later.",
            },
            status_code=409,  # 409 Conflict
        )
    else:
        logger.debug(f"Failed to transcribe audio, response: {response}")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to transcribe audio.",
            },
            status_code=500,
        )


# custom classification training


@router.get(
    "/classification/{name}/dataset",
    summary="Get classification dataset",
    description="""Gets the dataset for a specific classification model.
    The name must exist in the classification models. Returns a success message or an error if the name is invalid.""",
)
def get_classification_dataset(name: str):
    dataset_dict: dict[str, list[str]] = {}

    sanitized_name = sanitize_path_component(name)
    dataset_dir = safe_join(CLIPS_DIR, name, "dataset")

    if sanitized_name is None or dataset_dir is None:
        return invalid_name_response(name)

    if not os.path.exists(dataset_dir):
        return JSONResponse(
            status_code=200, content={"categories": {}, "training_metadata": None}
        )

    for category_name in os.listdir(dataset_dir):
        category_dir = os.path.join(dataset_dir, category_name)

        if not os.path.isdir(category_dir):
            continue

        dataset_dict[category_name] = []

        for file in filter(
            lambda f: f.lower().endswith((".webp", ".png", ".jpg", ".jpeg")),
            os.listdir(category_dir),
        ):
            dataset_dict[category_name].append(file)

    # Get training metadata
    metadata = read_training_metadata(sanitized_name)
    current_image_count = get_dataset_image_count(sanitized_name)

    if metadata is None:
        training_metadata = {
            "has_trained": False,
            "last_training_date": None,
            "last_training_image_count": 0,
            "current_image_count": current_image_count,
            "new_images_count": current_image_count,
            "dataset_changed": current_image_count > 0,
        }
    else:
        last_training_count = metadata.get("last_training_image_count", 0)
        # Dataset has changed if count is different (either added or deleted images)
        dataset_changed = current_image_count != last_training_count
        # Only show positive count for new images (ignore deletions in the count display)
        new_images_count = max(0, current_image_count - last_training_count)
        training_metadata = {
            "has_trained": True,
            "last_training_date": metadata.get("last_training_date"),
            "last_training_image_count": last_training_count,
            "current_image_count": current_image_count,
            "new_images_count": new_images_count,
            "dataset_changed": dataset_changed,
        }

    return JSONResponse(
        status_code=200,
        content={
            "categories": dataset_dict,
            "training_metadata": training_metadata,
        },
    )


@router.get(
    "/classification/attributes",
    dependencies=[Depends(require_full_camera_access)],
    summary="Get custom classification attributes",
    description="""Returns custom classification attributes for a given object type.
    Only includes models with classification_type set to 'attribute'.
    By default returns a flat sorted list of all attribute labels.
    If group_by_model is true, returns attributes grouped by model name.""",
)
def get_custom_attributes(
    request: Request, object_type: str = None, group_by_model: bool = False
):
    models_with_attributes = {}

    for (
        model_key,
        model_config,
    ) in request.app.frigate_config.classification.custom.items():
        if (
            not model_config.enabled
            or not model_config.object_config
            or model_config.object_config.classification_type
            != ObjectClassificationType.attribute
        ):
            continue

        model_objects = getattr(model_config.object_config, "objects", []) or []
        if object_type is not None and object_type not in model_objects:
            continue

        dataset_dir = safe_join(CLIPS_DIR, model_key, "dataset")
        if dataset_dir is None or not os.path.exists(dataset_dir):
            continue

        attributes = []
        for category_name in os.listdir(dataset_dir):
            category_dir = os.path.join(dataset_dir, category_name)
            if os.path.isdir(category_dir) and category_name != "none":
                attributes.append(category_name)

        if attributes:
            model_name = model_config.name or model_key
            models_with_attributes[model_name] = sorted(attributes)

    if group_by_model:
        return JSONResponse(content=models_with_attributes)
    else:
        # Flatten to a unique sorted list
        all_attributes = set()
        for attributes in models_with_attributes.values():
            all_attributes.update(attributes)
        return JSONResponse(content=sorted(list(all_attributes)))


@router.get(
    "/classification/{name}/train",
    summary="Get classification train images",
    description="""Gets the train images for a specific classification model.
    The name must exist in the classification models. Returns a success message or an error if the name is invalid.""",
)
def get_classification_images(name: str):
    train_dir = safe_join(CLIPS_DIR, name, "train")

    if train_dir is None:
        return invalid_name_response(name)

    if not os.path.exists(train_dir):
        return JSONResponse(status_code=200, content=[])

    return JSONResponse(
        status_code=200,
        content=list(
            filter(
                lambda f: f.lower().endswith((".webp", ".png", ".jpg", ".jpeg")),
                os.listdir(train_dir),
            )
        ),
    )


@router.post(
    "/classification/{name}/train",
    response_model=GenericResponse,
    summary="Train a classification model",
    description="""Trains a specific classification model.
    The name must exist in the classification models. Returns a success message or an error if the name is invalid.""",
)
async def train_configured_model(request: Request, name: str):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    context: EmbeddingsContext = request.app.embeddings
    context.start_classification_training(name)
    return JSONResponse(
        content={"success": True, "message": "Started classification model training."},
        status_code=200,
    )


@router.post(
    "/classification/{name}/dataset/{category}/delete",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete classification dataset images",
    description="""Deletes specific dataset images for a given classification model and category.
    The image IDs must belong to the specified category. Returns a success message or an error if the name or category is invalid.""",
)
def delete_classification_dataset_images(
    request: Request, name: str, category: str, body: dict = None
):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    json: dict[str, Any] = body or {}
    list_of_ids = json.get("ids", "")
    sanitized_name = sanitize_path_component(name)
    folder = safe_join(CLIPS_DIR, name, "dataset", category)

    if sanitized_name is None or folder is None:
        return invalid_name_response(name)

    deleted_count = 0
    for id in list_of_ids:
        file_path = safe_join(folder, id)

        if file_path and os.path.isfile(file_path):
            os.unlink(file_path)
            deleted_count += 1

    if os.path.exists(folder) and not os.listdir(folder) and category.lower() != "none":
        os.rmdir(folder)

    # Update training metadata to reflect deleted images
    # This ensures the dataset is marked as changed after deletion
    # (even if the total count happens to be the same after adding and deleting)
    if deleted_count > 0:
        metadata = read_training_metadata(sanitized_name)
        if metadata:
            last_count = metadata.get("last_training_image_count", 0)
            updated_count = max(0, last_count - deleted_count)
            write_training_metadata(sanitized_name, updated_count)

    return JSONResponse(
        content=({"success": True, "message": "Successfully deleted images."}),
        status_code=200,
    )


@router.post(
    "/classification/{name}/dataset/{category}/reclassify",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Reclassify a dataset image to a different category",
    description="""Moves a single dataset image from one category to another.
    The image is re-saved as PNG in the target category and removed from the source.""",
)
def reclassify_classification_image(
    request: Request, name: str, category: str, body: dict = None
):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    json: dict[str, Any] = body or {}
    image_id = sanitize_path_component(json.get("id", ""))
    new_category = sanitize_path_component(json.get("new_category", ""))

    if not image_id or not new_category:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Both 'id' and 'new_category' are required.",
                }
            ),
            status_code=400,
        )

    if new_category == category:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "New category must differ from the current category.",
                }
            ),
            status_code=400,
        )

    sanitized_name = sanitize_path_component(name)
    source_folder = safe_join(CLIPS_DIR, name, "dataset", category)
    target_folder = safe_join(CLIPS_DIR, name, "dataset", new_category)

    if sanitized_name is None or source_folder is None or target_folder is None:
        return invalid_name_response(name)

    source_file = os.path.join(source_folder, image_id)

    if not os.path.isfile(source_file):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Image not found: {image_id}",
                }
            ),
            status_code=404,
        )

    random_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    timestamp = datetime.datetime.now().timestamp()
    new_name = f"{new_category}-{timestamp}-{random_id}.png"

    os.makedirs(target_folder, exist_ok=True)

    img = cv2.imread(source_file)
    cv2.imwrite(os.path.join(target_folder, new_name), img)
    os.unlink(source_file)

    # Clean up empty source folder (unless it is "none")
    if (
        os.path.exists(source_folder)
        and not os.listdir(source_folder)
        and category.lower() != "none"
    ):
        os.rmdir(source_folder)

    # Mark dataset as changed so UI knows retraining is needed
    write_training_metadata(sanitized_name, 0)

    return JSONResponse(
        content=({"success": True, "message": "Successfully reclassified image."}),
        status_code=200,
    )


@router.put(
    "/classification/{name}/dataset/{old_category}/rename",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Rename a classification category",
    description="""Renames a classification category for a given classification model.
    The old category must exist and the new name must be valid. Returns a success message or an error if the name is invalid.""",
)
def rename_classification_category(
    request: Request, name: str, old_category: str, body: dict = None
):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    json: dict[str, Any] = body or {}
    new_category = sanitize_path_component(json.get("new_category", ""))

    if not new_category:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "New category name is required.",
                }
            ),
            status_code=400,
        )

    sanitized_name = sanitize_path_component(name)
    old_folder = safe_join(CLIPS_DIR, name, "dataset", old_category)
    new_folder = safe_join(CLIPS_DIR, name, "dataset", new_category)

    if sanitized_name is None or old_folder is None or new_folder is None:
        return invalid_name_response(name)

    if not os.path.exists(old_folder):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Category {old_category} does not exist.",
                }
            ),
            status_code=404,
        )

    if os.path.exists(new_folder):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Category {new_category} already exists.",
                }
            ),
            status_code=400,
        )

    try:
        os.rename(old_folder, new_folder)

        # Mark dataset as ready to train by resetting training metadata
        # This ensures the dataset is marked as changed after renaming
        write_training_metadata(sanitized_name, 0)

        return JSONResponse(
            content=(
                {
                    "success": True,
                    "message": f"Successfully renamed category to {new_category}.",
                }
            ),
            status_code=200,
        )
    except Exception as e:
        logger.error(f"Error renaming category: {e}")
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Failed to rename category",
                }
            ),
            status_code=500,
        )


@router.post(
    "/classification/{name}/dataset/categorize",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Categorize a classification image",
    description="""Categorizes a specific classification image for a given classification model and category.
    The image must exist in the specified category. Returns a success message or an error if the name or category is invalid.""",
)
def categorize_classification_image(request: Request, name: str, body: dict = None):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    json: dict[str, Any] = body or {}
    category = sanitize_path_component(json.get("category", ""))
    training_file_name = json.get("training_file", "")
    training_file = (
        safe_join(CLIPS_DIR, name, "train", training_file_name)
        if training_file_name
        else None
    )

    if category is None:
        return invalid_name_response(json.get("category", ""))

    if training_file_name and (
        training_file is None or not os.path.isfile(training_file)
    ):
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"Invalid filename or no file exists: {training_file_name}",
                }
            ),
            status_code=404,
        )

    random_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    timestamp = datetime.datetime.now().timestamp()
    new_name = f"{category}-{timestamp}-{random_id}.png"
    new_file_folder = safe_join(CLIPS_DIR, name, "dataset", category)

    if new_file_folder is None:
        return invalid_name_response(name)

    os.makedirs(new_file_folder, exist_ok=True)

    # use opencv because webp images can not be used to train
    img = cv2.imread(training_file)
    cv2.imwrite(os.path.join(new_file_folder, new_name), img)
    os.unlink(training_file)

    return JSONResponse(
        content=({"success": True, "message": "Successfully categorized image."}),
        status_code=200,
    )


@router.post(
    "/classification/{name}/dataset/{category}/create",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Create an empty classification category folder",
    description="""Creates an empty folder for a classification category.
    This is used to create folders for categories that don't have images yet.
    Returns a success message or an error if the name is invalid.""",
)
def create_classification_category(request: Request, name: str, category: str):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    category_folder = safe_join(CLIPS_DIR, name, "dataset", category)

    if category_folder is None:
        return invalid_name_response(category)

    os.makedirs(category_folder, exist_ok=True)

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": f"Successfully created category folder: {category}",
            }
        ),
        status_code=200,
    )


@router.post(
    "/classification/{name}/train/delete",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete classification train images",
    description="""Deletes specific train images for a given classification model.
    The image IDs must belong to the specified train folder. Returns a success message or an error if the name is invalid.""",
)
def delete_classification_train_images(request: Request, name: str, body: dict = None):
    config: FrigateConfig = request.app.frigate_config

    if name not in config.classification.custom:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"{name} is not a known classification model.",
                }
            ),
            status_code=404,
        )

    json: dict[str, Any] = body or {}
    list_of_ids = json.get("ids", "")
    folder = safe_join(CLIPS_DIR, name, "train")

    if folder is None:
        return invalid_name_response(name)

    for id in list_of_ids:
        file_path = safe_join(folder, id)

        if file_path and os.path.isfile(file_path):
            os.unlink(file_path)

    return JSONResponse(
        content=({"success": True, "message": "Successfully deleted images."}),
        status_code=200,
    )


@router.post(
    "/classification/generate_examples/state",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Generate state classification examples",
)
async def generate_state_examples(request: Request, body: GenerateStateExamplesBody):
    """Generate examples for state classification."""
    model_name = sanitize_path_component(body.model_name)

    if model_name is None:
        return invalid_name_response(body.model_name)

    cameras_normalized = {
        camera_name: tuple(crop)
        for camera_name, crop in body.cameras.items()
        if camera_name in request.app.frigate_config.cameras
    }

    async with example_collection_lock:
        await asyncio.to_thread(
            collect_state_classification_examples, model_name, cameras_normalized
        )

    return JSONResponse(
        content={"success": True, "message": "Example generation completed"},
        status_code=200,
    )


@router.post(
    "/classification/generate_examples/object",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Generate object classification examples",
)
async def generate_object_examples(request: Request, body: GenerateObjectExamplesBody):
    """Generate examples for object classification."""
    model_name = sanitize_path_component(body.model_name)

    if model_name is None:
        return invalid_name_response(body.model_name)

    async with example_collection_lock:
        await asyncio.to_thread(
            collect_object_classification_examples, model_name, body.label
        )

    return JSONResponse(
        content={"success": True, "message": "Example generation completed"},
        status_code=200,
    )


@router.delete(
    "/classification/{name}",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete a classification model",
    description="""Deletes a specific classification model and all its associated data.
    Works even if the model is not in the config (e.g., partially created during wizard).
    Returns a success message.""",
)
def delete_classification_model(request: Request, name: str):
    # This endpoint intentionally accepts models that are not in the config, so
    # there is no allow list to fall back on. Both paths below are recursive
    # deletes, so an unusable name has to be rejected outright.
    data_dir = safe_join(CLIPS_DIR, name)
    model_dir = safe_join(MODEL_CACHE_DIR, name)

    if data_dir is None or model_dir is None:
        return invalid_name_response(name)

    # Delete the classification model's data directory in clips
    if os.path.exists(data_dir):
        try:
            shutil.rmtree(data_dir)
            logger.info(f"Deleted classification data directory for {name}")
        except Exception as e:
            logger.debug(f"Failed to delete data directory for {name}: {e}")

    # Delete the classification model's files in model_cache
    if os.path.exists(model_dir):
        try:
            shutil.rmtree(model_dir)
            logger.info(f"Deleted classification model directory for {name}")
        except Exception as e:
            logger.debug(f"Failed to delete model directory for {name}: {e}")

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": f"Successfully deleted classification model {name}.",
            }
        ),
        status_code=200,
    )
