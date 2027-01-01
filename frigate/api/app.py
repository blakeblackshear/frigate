"""Main api runner."""

import asyncio
import copy
import logging
import os
import platform
import traceback
import urllib
from datetime import datetime, timedelta
from functools import reduce
from io import StringIO
from typing import Any

import aiofiles
import ruamel.yaml
from fastapi import APIRouter, Body, Path, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.params import Depends
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from filelock import FileLock, Timeout
from markupsafe import escape
from peewee import SQL, fn, operator
from pydantic import ValidationError

from frigate.api.auth import (
    _get_stream_owner_cameras,
    allow_any_authenticated,
    allow_public,
    get_allowed_cameras_for_filter,
    require_role,
)
from frigate.api.config_util import (
    publish_camera_section_updates,
    swap_runtime_config,
)
from frigate.api.defs.query.app_query_parameters import AppTimelineHourlyQueryParameters
from frigate.api.defs.request.app_body import (
    AppConfigSetBody,
    GenAIProbeBody,
    MediaSyncBody,
)
from frigate.api.defs.tags import Tags
from frigate.api.plus_util import plus_rate_limited_response
from frigate.config import FrigateConfig, GenAIConfig, GenAIProviderEnum
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from frigate.const import REDACTED_CREDENTIAL_SENTINEL, REPLAY_CAMERA_PREFIX
from frigate.ffmpeg_presets import FFMPEG_HWACCEL_VAAPI, _gpu_selector
from frigate.genai import PROVIDERS, load_providers
from frigate.jobs.media_sync import (
    get_current_media_sync_job,
    get_media_sync_job_by_id,
    start_media_sync_job,
)
from frigate.models import Event, Timeline
from frigate.plus import PlusKeyStatus, PlusRateLimitError, load_plus_model_info
from frigate.stats.prometheus import get_metrics, update_metrics
from frigate.types import JobStatusTypesEnum
from frigate.util.builtin import (
    clean_camera_user_pass,
    deep_merge,
    flatten_config_data,
    is_masked_camera_path,
    load_labels,
    process_config_query_string,
    scope_stats_for_non_admin,
    split_config_key_path,
    update_yaml_file_bulk,
)
from frigate.util.config import (
    apply_section_update,
    find_config_file,
    redact_credential,
)
from frigate.util.env import candidate_env_vars, substitute_frigate_vars
from frigate.util.live_streams import (
    generated_transcode_streams,
    sync_transcode_streams,
)
from frigate.util.media import RECORDINGS_UNAVAILABLE_MESSAGE, recordings_available
from frigate.util.object_names import get_categorized_object_names
from frigate.util.schema import get_config_schema
from frigate.util.services import (
    Go2rtcStreamIssue,
    find_restricted_go2rtc_exec_changes,
    find_restricted_go2rtc_stream_changes,
    get_nvidia_driver_info,
    process_logs,
    restart_frigate,
    vainfo_hwaccel,
)
from frigate.util.time import get_tz_modifiers
from frigate.version import VERSION

logger = logging.getLogger(__name__)


router = APIRouter(tags=[Tags.app])

# Short timeout for the /genai/probe path. The probe is interactive — fail
# fast on hung providers rather than holding an API worker thread.
_PROBE_TIMEOUT_SECONDS = 10
# Outer cap that returns control to the caller even if the underlying sync
# HTTP call ignores its timeout. The sync work continues in the background
# thread; only the response is bounded.
_PROBE_OUTER_TIMEOUT_SECONDS = 15


@router.get(
    "/", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def is_healthy():
    return "Frigate is running. Alive and healthy!"


@router.get("/config/schema.json", dependencies=[Depends(allow_public())])
def config_schema(request: Request):
    return JSONResponse(content=get_config_schema(FrigateConfig))


@router.get(
    "/version", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def version():
    return VERSION


@router.get("/stats", dependencies=[Depends(allow_any_authenticated())])
def stats(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    stats_data = request.app.stats_emitter.get_latest_stats()

    if request.headers.get("remote-role") == "admin":
        return JSONResponse(content=stats_data)

    return JSONResponse(
        content=scope_stats_for_non_admin(stats_data, set(allowed_cameras))
    )


@router.get("/stats/history", dependencies=[Depends(require_role(["admin"]))])
def stats_history(request: Request, keys: str = None):
    if keys:
        keys = keys.split(",")

    return JSONResponse(content=request.app.stats_emitter.get_stats_history(keys))


@router.get("/metrics", dependencies=[Depends(require_role(["admin"]))])
def metrics(request: Request):
    """Expose Prometheus metrics endpoint and update metrics with latest stats"""
    # Retrieve the latest statistics and update the Prometheus metrics
    stats = request.app.stats_emitter.get_latest_stats()
    # query DB for count of events by camera, label
    # Materialize the rows; the collector is shared across request threads and a
    # lazy query would step one sqlite cursor from two threads.
    event_counts: list[dict[str, Any]] = list(
        Event.select(Event.camera, Event.label, fn.Count())
        .group_by(Event.camera, Event.label)
        .dicts()
    )

    update_metrics(stats=stats, event_counts=event_counts)
    content, content_type = get_metrics()
    return Response(content=content, media_type=content_type)


@router.get(
    "/genai/models",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List available GenAI models",
    description="Returns available models for each configured GenAI provider.",
)
def genai_models(request: Request):
    return JSONResponse(content=request.app.genai_manager.list_models())


@router.get(
    "/genai/roles",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get the model assigned to each GenAI role",
    description=(
        "Returns the selected model and its context size for each configured "
        "GenAI role. Reads only what the client saved when it initialized, so "
        "the provider is not queried for its model list."
    ),
)
def genai_roles(request: Request):
    return JSONResponse(content=request.app.genai_manager.role_info())


@router.post(
    "/genai/probe",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Probe a GenAI provider without saving config",
    description=(
        "Builds a transient client from the request body and returns its "
        "available models. Used to validate provider credentials in the UI "
        "before saving the configuration."
    ),
)
async def genai_probe(request: Request, body: GenAIProbeBody):
    load_providers()

    provider_cls = PROVIDERS.get(body.provider)
    if not provider_cls:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Unknown provider"},
        )

    api_key = body.api_key
    if api_key == REDACTED_CREDENTIAL_SENTINEL:
        saved_cfg = (
            request.app.frigate_config.genai.get(body.name) if body.name else None
        )
        api_key = saved_cfg.api_key if saved_cfg else None

    # The OpenAI-compatible SDKs accept "timeout" as a constructor kwarg via
    # provider_options; other plugins use GenAIClient.timeout passed below.
    # Don't inject timeout for Gemini — its HttpOptions interprets the value
    # in milliseconds and would clash with the plugin's own default.
    probe_provider_options: dict[str, Any] = dict(body.provider_options or {})
    if body.provider in (GenAIProviderEnum.openai, GenAIProviderEnum.azure_openai):
        probe_provider_options.setdefault("timeout", _PROBE_TIMEOUT_SECONDS)

    try:
        transient_cfg = GenAIConfig(
            provider=body.provider,
            api_key=api_key,
            base_url=body.base_url,
            provider_options=probe_provider_options,
            # model is required by the schema but irrelevant for listing.
            model="probe",
            roles=[],
        )
    except ValidationError:
        logger.exception("GenAI probe: invalid configuration")
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Invalid provider configuration"},
        )

    try:
        client = provider_cls(
            transient_cfg,
            timeout=_PROBE_TIMEOUT_SECONDS,
            validate_model=False,
        )
    except Exception:
        logger.exception("GenAI probe: failed to construct client")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to connect to provider",
            },
        )

    try:
        models = await asyncio.wait_for(
            asyncio.to_thread(client.list_models),
            timeout=_PROBE_OUTER_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return JSONResponse(
            content={"success": False, "message": "Probe timed out"},
        )
    except Exception:
        logger.exception("GenAI probe: list_models failed")
        return JSONResponse(
            content={"success": False, "message": "Provider returned no models"},
        )

    if not models:
        return JSONResponse(
            content={
                "success": False,
                "message": (
                    "No models returned. Check the API key, base URL, and "
                    "that the provider is reachable."
                ),
            },
        )

    return JSONResponse(content={"success": True, "models": models})


@router.get("/config", dependencies=[Depends(allow_any_authenticated())])
def config(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    config_obj: FrigateConfig = request.app.frigate_config
    config: dict[str, dict[str, Any]] = config_obj.model_dump(
        mode="json", warnings="none", exclude_none=True
    )

    # only return cameras the caller's role can access
    allowed_set = set(allowed_cameras)
    full_camera_access = set(config_obj.cameras).issubset(allowed_set)
    config["cameras"] = {
        name: camera
        for name, camera in config["cameras"].items()
        if name in allowed_set
    }

    is_admin = request.headers.get("remote-role") == "admin"

    # hide environment_vars, the notification email and ffmpeg args (which
    # can carry auth headers) from non-admin users
    if not is_admin:
        config.pop("environment_vars", None)
        redact_credential(config["notifications"], "email")
        _drop_ffmpeg_args(config.get("ffmpeg", {}))

    # redact mqtt credentials
    redact_credential(config["mqtt"], "password")

    # redact proxy secret
    redact_credential(config["proxy"], "auth_secret")

    # redact genai api keys; base_url and provider_options can carry proxy auth
    for _genai_name, genai_cfg in config.get("genai", {}).items():
        if isinstance(genai_cfg, dict):
            redact_credential(genai_cfg, "api_key")

            if not is_admin:
                genai_cfg.pop("base_url", None)
                genai_cfg.pop("provider_options", None)

    for camera_name, camera in request.app.frigate_config.cameras.items():
        if camera_name not in allowed_set:
            continue

        camera_dict = config["cameras"][camera_name]

        # redact onvif credentials
        onvif_dict = camera_dict.get("onvif", {})
        if onvif_dict:
            redact_credential(onvif_dict, "password")

        # clean paths
        for input in camera_dict.get("ffmpeg", {}).get("inputs", []):
            input["path"] = clean_camera_user_pass(input["path"])

        # add clean ffmpeg_cmds
        camera_dict["ffmpeg_cmds"] = copy.deepcopy(camera.ffmpeg_cmds)
        for cmd in camera_dict["ffmpeg_cmds"]:
            cmd["cmd"] = clean_camera_user_pass(" ".join(cmd["cmd"]))

        camera_dict["detect_resolution_source"] = camera.detect_resolution_source

        # masking misses vendor-specific credentials in paths and args, and the
        # non-admin UI never reads them
        if not is_admin:
            ffmpeg = camera_dict.get("ffmpeg", {})
            _drop_ffmpeg_args(ffmpeg)

            for input in ffmpeg.get("inputs", []):
                input["path"] = ""
                _drop_ffmpeg_args(input)

            camera_dict["ffmpeg_cmds"] = []
            camera_dict.pop("webui_url", None)

        # ensure that zones are relative
        for zone_name, zone in config_obj.cameras[camera_name].zones.items():
            camera_dict["zones"][zone_name]["color"] = zone.color

        # Re-dump profile overrides with exclude_unset so that only
        # explicitly-set fields are returned (not Pydantic defaults).
        # Without this, the frontend merges defaults (e.g. threshold=30)
        # over the camera's actual base values (e.g. threshold=20).
        if camera.profiles:
            for profile_name, profile_config in camera.profiles.items():
                profile_dict = profile_config.model_dump(
                    mode="json", warnings="none", exclude_unset=True
                )
                camera_dict.setdefault("profiles", {})[profile_name] = profile_dict

                if not is_admin:
                    redact_credential(profile_dict.get("notifications") or {}, "email")

        # When a profile is active, the top-level camera sections contain
        # profile-merged (effective) values.  Include the original base
        # configs so the frontend settings can display them separately.
        if (
            config_obj.active_profile is not None
            and request.app.profile_manager is not None
        ):
            base_sections = request.app.profile_manager.get_base_configs_for_api(
                camera_name
            )
            if base_sections:
                # copy so redaction below can't alter the profile manager's cache
                camera_dict["base_config"] = copy.deepcopy(base_sections)

        # cameras inherit the global notification email
        if not is_admin:
            redact_credential(camera_dict["notifications"], "email")
            redact_credential(
                camera_dict.get("base_config", {}).get("notifications", {}), "email"
            )

    # remove go2rtc stream passwords
    go2rtc: dict[str, Any] = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc.get("streams", {}).items():
        # restricted roles only see streams used by their cameras
        if (
            not full_camera_access
            and not _get_stream_owner_cameras(request, stream_name) & allowed_set
        ):
            config["go2rtc"]["streams"].pop(stream_name, None)
            continue

        if stream is None:
            continue
        if isinstance(stream, str):
            cleaned = clean_camera_user_pass(stream)
        else:
            cleaned = []

            for item in stream:
                cleaned.append(clean_camera_user_pass(item))

        config["go2rtc"]["streams"][stream_name] = cleaned

    _redact_go2rtc_credentials(config["go2rtc"])

    if not is_admin:
        # go2rtc allows arbitrary extra keys, so non-admins get only what the
        # UI reads: stream names, and webrtc, whose ice_servers credentials
        # the browser needs
        config["go2rtc"] = {
            "streams": {name: [] for name in config["go2rtc"].get("streams", {})},
            "webrtc": config["go2rtc"].get("webrtc", {}),
        }

    config["plus"] = {"enabled": request.app.frigate_config.plus_api.is_active()}

    for index, model in enumerate(config_obj.models):
        model_dict = config["models"][index]
        model_dict["colormap"] = model.colormap
        model_dict["all_attributes"] = model.all_attributes
        model_dict["non_logo_attributes"] = model.non_logo_attributes
        model_dict["labelmap"] = model.merged_labelmap

        # report the configured reference rather than the resolved cache path,
        # so saving the config back doesn't lose the Frigate+ model
        if model.plus_id:
            model_dict["path"] = f"plus://{model.plus_id}"

        if not config["plus"]["enabled"]:
            continue

        # Add model plus data if plus is enabled
        model_dict["plus"] = None

        if model.path:
            model_dict["plus"] = load_plus_model_info(os.path.basename(model.path))

    return JSONResponse(content=config)


def _drop_ffmpeg_args(ffmpeg: dict[str, Any]) -> None:
    for key in ("global_args", "input_args", "output_args"):
        ffmpeg.pop(key, None)


def _redact_go2rtc_credentials(go2rtc: dict[str, Any]) -> None:
    """Redact go2rtc secrets outside of stream URLs, in place."""
    for section in ("rtsp", "api", "mqtt"):
        if isinstance(go2rtc.get(section), dict):
            redact_credential(go2rtc[section], "username")
            redact_credential(go2rtc[section], "password")

    if isinstance(go2rtc.get("ngrok"), dict):
        redact_credential(go2rtc["ngrok"], "command")

    if isinstance(go2rtc.get("homekit"), dict):
        for accessory in go2rtc["homekit"].values():
            if isinstance(accessory, dict):
                for key in ("pin", "device_private", "pairings"):
                    redact_credential(accessory, key)

    # publish destinations carry stream keys in the URL path
    if isinstance(go2rtc.get("publish"), dict):
        for name in list(go2rtc["publish"]):
            redact_credential(go2rtc["publish"], name)


@router.get("/profiles", dependencies=[Depends(allow_any_authenticated())])
def get_profiles(request: Request):
    """List all available profiles and the currently active profile."""
    profile_manager = request.app.profile_manager
    return JSONResponse(content=profile_manager.get_profile_info())


@router.get("/profile/active", dependencies=[Depends(allow_any_authenticated())])
def get_active_profile(request: Request):
    """Get the currently active profile."""
    config_obj: FrigateConfig = request.app.frigate_config
    return JSONResponse(content={"active_profile": config_obj.active_profile})


@router.get("/ffmpeg/presets", dependencies=[Depends(allow_any_authenticated())])
def ffmpeg_presets():
    """Return available ffmpeg preset keys for config UI usage."""
    machine = platform.machine().lower()
    is_arm64 = machine in ("aarch64", "arm64", "armv8", "armv7l")

    if is_arm64:
        hwaccel_presets = [
            "preset-rpi-64-h264",
            "preset-rpi-64-h265",
            "preset-apple-silicon-h264",
            "preset-apple-silicon-h265",
            "preset-jetson-h264",
            "preset-jetson-h265",
            "preset-rkmpp",
            "preset-vaapi",
        ]
    else:
        hwaccel_presets = [
            "preset-vaapi",
            "preset-intel-qsv-h264",
            "preset-intel-qsv-h265",
            "preset-nvidia",
        ]

    input_presets = [
        "preset-http-jpeg-generic",
        "preset-http-mjpeg-generic",
        "preset-http-reolink",
        "preset-rtmp-generic",
        "preset-rtsp-generic",
        "preset-rtsp-restream",
        "preset-rtsp-restream-low-latency",
        "preset-rtsp-udp",
        "preset-rtsp-blue-iris",
    ]
    record_output_presets = [
        "preset-record-generic",
        "preset-record-generic-audio-copy",
        "preset-record-generic-audio-aac",
        "preset-record-mjpeg",
        "preset-record-jpeg",
        "preset-record-ubiquiti",
    ]

    return JSONResponse(
        content={
            "hwaccel_args": hwaccel_presets,
            "input_args": input_presets,
            "output_args": {
                "record": record_output_presets,
                "detect": [],
            },
        }
    )


@router.get("/config/raw_paths", dependencies=[Depends(require_role(["admin"]))])
def config_raw_paths(request: Request):
    """Admin-only endpoint that returns camera paths and go2rtc streams without credential masking."""
    config_obj: FrigateConfig = request.app.frigate_config

    raw_paths = {"cameras": {}, "go2rtc": {"streams": {}}}

    # Extract raw camera ffmpeg input paths
    for camera_name, camera in config_obj.cameras.items():
        raw_paths["cameras"][camera_name] = {
            "ffmpeg": {
                "inputs": [
                    {"path": input.path, "roles": input.roles}
                    for input in camera.ffmpeg.inputs
                ]
            }
        }

    # Extract raw go2rtc stream URLs
    go2rtc_config = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc_config.get("streams", {}).items():
        if stream is None:
            continue
        raw_paths["go2rtc"]["streams"][stream_name] = stream

    return JSONResponse(content=raw_paths)


@router.get("/config/raw", dependencies=[Depends(require_role(["admin"]))])
def config_raw():
    config_file = find_config_file()

    if not os.path.isfile(config_file):
        return JSONResponse(
            content=({"success": False, "message": "Could not find file"}),
            status_code=404,
        )

    with open(config_file) as f:
        raw_config = f.read()
        f.close()

        return JSONResponse(
            content=raw_config, media_type="text/plain", status_code=200
        )


def _go2rtc_config(raw_config: str) -> tuple[dict[str, Any], Any]:
    """Load the go2rtc section and environment_vars with the same loader Frigate
    and go2rtc startup use.

    Raises ruamel.yaml.YAMLError when the config cannot be parsed.
    """
    loaded = ruamel.yaml.YAML().load(raw_config)
    if not isinstance(loaded, dict):
        return {}, None

    go2rtc = loaded.get("go2rtc")
    return go2rtc if isinstance(go2rtc, dict) else {}, loaded.get("environment_vars")


def _restricted_go2rtc_response(
    old_raw_config: str, new_raw_config: str
) -> JSONResponse | None:
    """Reject config changes that add restricted go2rtc sources or options.

    The same sources are rejected by PUT /go2rtc/streams, and go2rtc would
    otherwise load them from the saved config on the next restart.
    """
    try:
        new_go2rtc, new_env_vars = _go2rtc_config(new_raw_config)
    except ruamel.yaml.YAMLError:
        logger.warning("Rejected config change that could not be parsed")
        return JSONResponse(
            content={"success": False, "message": "Unable to parse config"},
            status_code=400,
        )

    try:
        old_go2rtc, _ = _go2rtc_config(old_raw_config)
    except ruamel.yaml.YAMLError:
        # with no readable saved config, every source is treated as new
        old_go2rtc = {}

    issues = find_restricted_go2rtc_stream_changes(
        old_go2rtc.get("streams"), new_go2rtc.get("streams"), new_env_vars
    )
    exec_keys = find_restricted_go2rtc_exec_changes(old_go2rtc, new_go2rtc)
    if not issues and not exec_keys:
        return None

    messages = []
    if exec_keys:
        messages.append(f"Restricted go2rtc option: {', '.join(exec_keys)}")
    for issue, label in (
        (Go2rtcStreamIssue.restricted, "Restricted go2rtc stream source in"),
        (Go2rtcStreamIssue.unknown_variable, "Unknown variable in go2rtc stream"),
        (
            Go2rtcStreamIssue.invalid_placeholder,
            "Invalid variable placeholder in go2rtc stream",
        ),
        (Go2rtcStreamIssue.invalid_name, "Invalid go2rtc stream name"),
    ):
        names = [name for name, found in issues.items() if found == issue]
        if names:
            messages.append(f"{label}: {', '.join(names)}")

    logger.warning("Rejected config change: %s", "; ".join(messages))
    return JSONResponse(
        content={"success": False, "message": "; ".join(messages)},
        status_code=400,
    )


@router.post("/config/save", dependencies=[Depends(require_role(["admin"]))])
def config_save(save_option: str, body: Any = Body(media_type="text/plain")):
    new_config = body.decode()
    if not new_config:
        return JSONResponse(
            content=(
                {"success": False, "message": "Config with body param is required"}
            ),
            status_code=400,
        )

    # Validate the config schema
    try:
        # Use ruamel to parse and preserve line numbers
        yaml_config = ruamel.yaml.YAML()
        yaml_config.preserve_quotes = True
        full_config = yaml_config.load(StringIO(new_config))

        FrigateConfig.parse_yaml(new_config)

    except ValidationError as e:
        error_message = []

        for error in e.errors():
            error_path = error["loc"]
            current = full_config
            line_number = "Unknown"
            last_line_number = "Unknown"

            try:
                for i, part in enumerate(error_path):
                    key = int(part) if part.isdigit() else part

                    if isinstance(current, ruamel.yaml.comments.CommentedMap):
                        current = current[key]
                    elif isinstance(current, list):
                        current = current[key]

                    if hasattr(current, "lc"):
                        last_line_number = current.lc.line

                    if i == len(error_path) - 1:
                        if hasattr(current, "lc"):
                            line_number = current.lc.line
                        else:
                            line_number = last_line_number

            except Exception:
                line_number = "Unable to determine"

            error_message.append(
                f"Line {line_number}: {' -> '.join(map(str, error_path))} - {error.get('msg', error.get('type', 'Unknown'))}"
            )

        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Your configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n"
                    + "\n".join(error_message),
                }
            ),
            status_code=400,
        )

    except Exception:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"\nYour configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n{escape(str(traceback.format_exc()))}",
                }
            ),
            status_code=400,
        )

    config_file = find_config_file()

    try:
        with open(config_file) as f:
            old_raw_config = f.read()
    except OSError:
        old_raw_config = ""

    restricted_response = _restricted_go2rtc_response(old_raw_config, new_config)
    if restricted_response is not None:
        return restricted_response

    # Save the config to file
    try:
        with open(config_file, "w") as f:
            f.write(new_config)
            f.close()
    except Exception:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Could not write config file, be sure that Frigate has write permission on the config file.",
                }
            ),
            status_code=400,
        )

    if save_option == "restart":
        try:
            restart_frigate()
        except Exception as e:
            logging.error(f"Error restarting Frigate: {e}")
            return JSONResponse(
                content=(
                    {
                        "success": True,
                        "message": "Config successfully saved, unable to restart Frigate",
                    }
                ),
                status_code=200,
            )

        return JSONResponse(
            content=(
                {
                    "success": True,
                    "message": "Config successfully saved, restarting (this can take up to one minute)...",
                }
            ),
            status_code=200,
        )
    else:
        return JSONResponse(
            content=({"success": True, "message": "Config successfully saved."}),
            status_code=200,
        )


def _restore_masked_camera_paths(
    config_data: dict, saved: dict, shown_env_vars: dict[str, str]
) -> str | None:
    """Substitute incoming masked camera paths with the saved ones.

    The /config response masks ffmpeg input credentials, so the settings UI
    sends the masked path back when sibling fields (e.g. hwaccel_args) are
    edited. Each masked path is matched to the saved input that masks to the
    same value, with roles breaking a tie, so deleting or reordering inputs
    keeps each path's own credentials. Saved paths resolve with
    `shown_env_vars`, the block the running config and /config used. The saved
    path is restored as written, keeping any {FRIGATE_*} placeholder. Mutates
    `config_data` in place and returns an error message when a masked path has
    no single match.
    """
    cameras = config_data.get("cameras")
    if not isinstance(cameras, dict):
        return None

    saved_cameras = saved.get("cameras")
    if not isinstance(saved_cameras, dict):
        saved_cameras = {}

    for camera_name, camera_data in cameras.items():
        if not isinstance(camera_data, dict):
            continue
        inputs = camera_data.get("ffmpeg", {}).get("inputs")
        if not isinstance(inputs, list):
            continue

        saved_camera = saved_cameras.get(camera_name)
        saved_ffmpeg = (
            saved_camera.get("ffmpeg") if isinstance(saved_camera, dict) else None
        )
        saved_inputs = [
            inp
            for inp in (
                saved_ffmpeg.get("inputs") if isinstance(saved_ffmpeg, dict) else None
            )
            or []
            if isinstance(inp, dict) and isinstance(inp.get("path"), str)
        ]

        for index, input_obj in enumerate(inputs):
            if not isinstance(input_obj, dict):
                continue
            path = input_obj.get("path")
            if not isinstance(path, str) or not is_masked_camera_path(path):
                continue
            with candidate_env_vars(shown_env_vars):
                candidates = [
                    inp
                    for inp in saved_inputs
                    if clean_camera_user_pass(_resolve_frigate_vars(inp["path"]))
                    == path
                ]
            if len({inp["path"] for inp in candidates}) > 1:
                candidates = [
                    inp
                    for inp in candidates
                    if inp.get("roles") == input_obj.get("roles")
                ]
            real_paths = {inp["path"] for inp in candidates}
            if len(real_paths) != 1:
                return (
                    f"Input {index} of camera {camera_name} has masked credentials "
                    "that could not be matched; resend it with real credentials"
                )
            input_obj["path"] = real_paths.pop()

    return None


def _resolve_frigate_vars(value: str) -> str:
    """Resolve {FRIGATE_*} placeholders the way /config shows them."""
    try:
        return substitute_frigate_vars(value)
    except ValueError:
        return value


def _saved_config_from_memory(config: FrigateConfig) -> dict[str, Any]:
    """Shape the in-memory camera inputs like the saved YAML."""
    return {
        "cameras": {
            name: {
                "ffmpeg": {
                    "inputs": [
                        {"path": inp.path, "roles": [role.value for role in inp.roles]}
                        for inp in camera.ffmpeg.inputs
                    ]
                }
            }
            for name, camera in config.cameras.items()
        },
    }


def _config_data_to_updates(
    config_data: dict, saved: dict[str, Any], running: FrigateConfig
) -> tuple[dict[str, Any], str | None]:
    """Flatten a /config/set payload after restoring masked credentials.

    `saved` is the config the masked values were taken from. Returns the flat
    updates, or an error message when a masked value can't be restored.
    """
    error = _restore_masked_camera_paths(config_data, saved, running.environment_vars)
    if error:
        return {}, error

    updates = flatten_config_data(config_data)
    # Convert None values to empty strings for deletion (e.g., when deleting masks)
    updates = {k: ("" if v is None else v) for k, v in updates.items()}
    # Drop sentinel-valued fields so untouched credential placeholders don't
    # clobber the saved YAML value.
    updates = {k: v for k, v in updates.items() if v != REDACTED_CREDENTIAL_SENTINEL}

    error = _find_masked_update(updates)
    if error:
        return {}, error

    return updates, None


def _holds_masked_value(value: Any) -> bool:
    if isinstance(value, str):
        return REDACTED_CREDENTIAL_SENTINEL in value or is_masked_camera_path(value)
    if isinstance(value, dict):
        return any(_holds_masked_value(v) for v in value.values())
    if isinstance(value, list):
        return any(_holds_masked_value(v) for v in value)
    return False


def _find_masked_update(updates: dict[str, Any]) -> str | None:
    """Return an error naming the first update that still holds a masked value.

    Runs after the restores so a masked path or redaction sentinel that could
    not be restored is never written over the real credential.
    """
    for key, value in updates.items():
        if _holds_masked_value(value):
            return (
                f"{key} contains masked or saved credentials; "
                "resend it with real values"
            )
    return None


def _config_set_in_memory(request: Request, body: AppConfigSetBody) -> JSONResponse:
    """Apply config changes in-memory only, without writing to YAML.

    Used for temporary config changes like debug replay camera tuning.
    Updates the in-memory Pydantic config and publishes ZMQ updates,
    bypassing YAML parsing entirely.
    """
    try:
        updates = {}
        if body.config_data:
            updates, error = _config_data_to_updates(
                body.config_data,
                _saved_config_from_memory(request.app.frigate_config),
                request.app.frigate_config,
            )
            if error:
                return JSONResponse(
                    content={"success": False, "message": error}, status_code=400
                )

        if not updates:
            return JSONResponse(
                content={"success": False, "message": "No configuration data provided"},
                status_code=400,
            )

        config: FrigateConfig = request.app.frigate_config

        # Group flat key paths into nested per-camera, per-section dicts
        grouped: dict[str, dict[str, dict]] = {}
        for key_path, value in updates.items():
            parts = key_path.split(".")
            if len(parts) < 3 or parts[0] != "cameras":
                continue

            cam, section = parts[1], parts[2]
            grouped.setdefault(cam, {}).setdefault(section, {})

            # Build nested dict from remaining path (e.g. "filters.person.threshold")
            target = grouped[cam][section]
            for part in parts[3:-1]:
                target = target.setdefault(part, {})
            if len(parts) > 3:
                target[parts[-1]] = value
            elif isinstance(value, dict):
                grouped[cam][section] = deep_merge(
                    grouped[cam][section], value, override=True
                )
            else:
                grouped[cam][section] = value

        # Apply each section update
        for cam_name, sections in grouped.items():
            camera_config = config.cameras.get(cam_name)
            if not camera_config:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Camera '{cam_name}' not found",
                    },
                    status_code=400,
                )

            # an unresolvable scene would crash the threads that look up the model
            detect_update = sections.get("detect")
            if isinstance(detect_update, dict) and "scene" in detect_update:
                try:
                    config._resolve_camera_model(cam_name, detect_update["scene"])
                except (TypeError, ValueError):
                    return JSONResponse(
                        content={"success": False, "message": "Invalid detect scene"},
                        status_code=400,
                    )

            for section_name, update in sections.items():
                err = apply_section_update(camera_config, section_name, update)
                if err is not None:
                    return JSONResponse(
                        content={"success": False, "message": err},
                        status_code=400,
                    )

            # the model is resolved again from the scene when the replay
            # camera is recycled by the refresh below
            if "detect" in sections and cam_name.startswith(REPLAY_CAMERA_PREFIX):
                config.drop_camera_model(cam_name)

        # Publish ZMQ updates so processing threads pick up changes
        if body.update_topic and body.update_topic.startswith("config/cameras/"):
            _, _, camera, field = body.update_topic.split("/")
            settings = getattr(config.cameras.get(camera, None), field, None)

            if settings is not None:
                request.app.config_publisher.publish_update(
                    CameraConfigUpdateTopic(CameraConfigUpdateEnum[field], camera),
                    settings,
                )

                # detect resize also republishes motion + objects so other
                # processes pick up the rebuilt masks, and fires refresh so
                # the camera maintainer recycles the camera process to pick
                # up the new ffmpeg cmd / SHM sizing
                if field == "detect":
                    cam_cfg = config.cameras.get(camera)
                    if cam_cfg is not None:
                        if cam_cfg.motion is not None:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.motion, camera
                                ),
                                cam_cfg.motion,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.objects, camera
                            ),
                            cam_cfg.objects,
                        )
                        if cam_cfg.zones:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.zones, camera
                                ),
                                cam_cfg.zones,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.refresh, camera
                            ),
                            cam_cfg,
                        )

        return JSONResponse(
            content={"success": True, "message": "Config applied in-memory"},
            status_code=200,
        )
    except Exception as e:
        logger.error(f"Error applying config in-memory: {e}")
        return JSONResponse(
            content={"success": False, "message": "Error applying config"},
            status_code=500,
        )


def _config_path_exists(data: Any, key_path: str) -> bool:
    """Return whether a dotted config path is present in parsed yaml."""
    for key in split_config_key_path(key_path):
        if not isinstance(data, dict) or key not in data:
            return False

        data = data[key]

    return True


@router.put("/config/set", dependencies=[Depends(require_role(["admin"]))])
def config_set(request: Request, body: AppConfigSetBody):
    config_file = find_config_file()

    if body.skip_save:
        return _config_set_in_memory(request, body)

    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            with open(config_file) as f:
                old_raw_config = f.read()

            try:
                updates = {}

                # process query string parameters (takes precedence over body.config_data)
                parsed_url = urllib.parse.urlparse(str(request.url))
                query_string = urllib.parse.parse_qs(
                    parsed_url.query, keep_blank_values=True
                )

                # Filter out empty keys but keep blank values for non-empty keys
                query_string = {k: v for k, v in query_string.items() if k}

                error = None

                if query_string:
                    updates = process_config_query_string(query_string)
                    error = _find_masked_update(updates)
                elif body.config_data:
                    try:
                        saved_config = ruamel.yaml.YAML(typ="safe").load(old_raw_config)
                    except ruamel.yaml.YAMLError:
                        saved_config = None
                    updates, error = _config_data_to_updates(
                        body.config_data,
                        saved_config if isinstance(saved_config, dict) else {},
                        request.app.frigate_config,
                    )

                if error:
                    return JSONResponse(
                        content={"success": False, "message": error},
                        status_code=400,
                    )

                if not updates:
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": "No configuration data provided",
                            }
                        ),
                        status_code=400,
                    )

                # delete replaced paths first so their maps are rewritten in
                # the order sent; update_yaml would otherwise keep old order
                if body.replace_paths:
                    old_yaml = ruamel.yaml.YAML(typ="safe").load(old_raw_config) or {}
                    updates = {
                        **{
                            path: ""
                            for path in body.replace_paths
                            if _config_path_exists(old_yaml, path)
                        },
                        **updates,
                    }

                # apply all updates in a single operation
                update_yaml_file_bulk(config_file, updates)

                # validate the updated config
                with open(config_file) as f:
                    new_raw_config = f.read()

                try:
                    config = FrigateConfig.parse(new_raw_config)
                except ValidationError as e:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    logger.error(
                        f"Config Validation Error:\n\n{str(traceback.format_exc())}"
                    )
                    error_messages = []
                    for err in e.errors():
                        msg = err.get("msg", "")
                        # Strip pydantic "Value error, " prefix for cleaner display
                        if msg.startswith("Value error, "):
                            msg = msg[len("Value error, ") :]
                        error_messages.append(msg)
                    message = (
                        "; ".join(error_messages)
                        if error_messages
                        else "Check logs for error message."
                    )
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": f"Error saving config: {message}",
                            }
                        ),
                        status_code=400,
                    )
                except Exception:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    logger.error(f"\nConfig Error:\n\n{str(traceback.format_exc())}")
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": "Error parsing config. Check logs for error message.",
                            }
                        ),
                        status_code=400,
                    )
                restricted_response = _restricted_go2rtc_response(
                    old_raw_config, new_raw_config
                )
                if restricted_response is not None:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                    return restricted_response
            except Exception as e:
                logging.error(f"Error updating config: {e}")
                return JSONResponse(
                    content=({"success": False, "message": "Error updating config"}),
                    status_code=500,
                )

            # drop runtime overrides for any fields the user just rewrote in
            # yaml so a stale override doesn't silently win after restart
            if request.app.dispatcher is not None:
                request.app.dispatcher.clear_runtime_state_for_yaml_keys(updates.keys())

            go2rtc_synced = True

            if body.requires_restart == 0 or body.update_topic:
                old_config: FrigateConfig = request.app.frigate_config
                swap_runtime_config(request.app, config)
                go2rtc_synced = sync_transcode_streams(
                    generated_transcode_streams(old_config),
                    generated_transcode_streams(config),
                )

                if body.update_topic:
                    if body.update_topic.startswith("config/cameras/"):
                        _, _, camera, field = body.update_topic.split("/")

                        if camera == "*":
                            # Wildcard: fan out update to all cameras
                            enum_value = CameraConfigUpdateEnum[field]
                            for camera_name in config.cameras:
                                settings = config.get_nested_object(
                                    f"config/cameras/{camera_name}/{field}"
                                )
                                request.app.config_publisher.publish_update(
                                    CameraConfigUpdateTopic(enum_value, camera_name),
                                    settings,
                                )
                        else:
                            if field == "add":
                                settings = config.cameras[camera]
                            elif field == "remove":
                                settings = old_config.cameras[camera]
                            else:
                                settings = config.get_nested_object(body.update_topic)

                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum[field], camera
                                ),
                                settings,
                            )
                    else:
                        # Generic handling for global config updates
                        settings = config.get_nested_object(body.update_topic)

                        # Publish None for removal, actual config for add/update
                        request.app.config_publisher.publisher.publish(
                            body.update_topic, settings
                        )

                        # a config/cameras/* topic publishes camera copies, a
                        # global topic the global object. FrigateConfig.parse
                        # folds some global sections down into every camera,
                        # and workers read both objects, so any such section
                        # needs its camera copies sent alongside the global
                        # publish above.
                        if body.update_topic == "config/birdseye":
                            publish_camera_section_updates(
                                request.app, config, CameraConfigUpdateEnum.birdseye
                            )

            return JSONResponse(
                content=(
                    {
                        "success": True,
                        "message": (
                            "Config successfully updated"
                            if body.requires_restart == 0
                            else "Config successfully updated, restart to apply"
                        ),
                        "go2rtc_synced": go2rtc_synced,
                    }
                ),
                status_code=200,
            )
    except Timeout:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Another process is currently updating the config. Please try again in a few seconds.",
                }
            ),
            status_code=503,
        )


@router.get("/vainfo", dependencies=[Depends(allow_any_authenticated())])
def vainfo():
    # Use LibvaGpuSelector to pick an appropriate libva device (if available)
    selected_gpu = ""
    try:
        selected_gpu = _gpu_selector.get_gpu_arg(FFMPEG_HWACCEL_VAAPI, 0) or ""
    except Exception:
        selected_gpu = ""

    # If selected_gpu is empty, pass None to vainfo_hwaccel to run plain `vainfo`.
    vainfo = vainfo_hwaccel(device_name=selected_gpu or None)
    return JSONResponse(
        content={
            "return_code": vainfo.returncode,
            "stderr": (
                vainfo.stderr.decode("unicode_escape").strip()
                if vainfo.returncode != 0
                else ""
            ),
            "stdout": (
                vainfo.stdout.decode("unicode_escape").strip()
                if vainfo.returncode == 0
                else ""
            ),
        }
    )


@router.get("/nvinfo", dependencies=[Depends(allow_any_authenticated())])
def nvinfo():
    return JSONResponse(content=get_nvidia_driver_info())


@router.get(
    "/logs/{service}",
    tags=[Tags.logs],
    dependencies=[Depends(require_role(["admin"]))],
)
async def logs(
    service: str = Path(json_schema_extra={"enum": ["frigate", "nginx", "go2rtc"]}),
    download: str | None = None,
    stream: bool | None = False,
    start: int | None = 0,
    end: int | None = None,
):
    """Get logs for the requested service (frigate/nginx/go2rtc)"""

    def download_logs(service_location: str):
        try:
            file = open(service_location)
            contents = file.read()
            file.close()
            return JSONResponse(jsonable_encoder(contents))
        except FileNotFoundError as e:
            logger.error(e)
            return JSONResponse(
                content={"success": False, "message": "Could not find log file"},
                status_code=500,
            )

    async def stream_logs(file_path: str):
        """Asynchronously stream log lines."""
        buffer = ""
        try:
            async with aiofiles.open(file_path) as file:
                await file.seek(0, 2)
                while True:
                    line = await file.readline()
                    if line:
                        buffer += line
                        # Process logs only when there are enough lines in the buffer
                        if "\n" in buffer:
                            _, processed_lines = process_logs(buffer, service)
                            buffer = ""
                            for processed_line in processed_lines:
                                yield f"{processed_line}\n"
                    else:
                        await asyncio.sleep(0.1)
        except FileNotFoundError:
            yield "Log file not found.\n"

    log_locations = {
        "frigate": "/dev/shm/logs/frigate/current",
        "go2rtc": "/dev/shm/logs/go2rtc/current",
        "nginx": "/dev/shm/logs/nginx/current",
    }
    service_location = log_locations.get(service)

    if not service_location:
        return JSONResponse(
            content={"success": False, "message": "Not a valid service"},
            status_code=404,
        )

    if download:
        return download_logs(service_location)

    if stream:
        # unbuffered so nginx gzip flushes each chunk instead of holding a full block
        return StreamingResponse(
            stream_logs(service_location),
            media_type="text/plain",
            headers={"X-Accel-Buffering": "no"},
        )

    # For full logs initially
    try:
        async with aiofiles.open(service_location) as file:
            contents = await file.read()

        total_lines, log_lines = process_logs(contents, service, start, end)
        return JSONResponse(
            content={"totalLines": total_lines, "lines": log_lines},
            status_code=200,
        )
    except FileNotFoundError as e:
        logger.error(e)
        return JSONResponse(
            content={"success": False, "message": "Could not find log file"},
            status_code=500,
        )


@router.post("/restart", dependencies=[Depends(require_role(["admin"]))])
def restart():
    try:
        restart_frigate()
    except Exception as e:
        logging.error(f"Error restarting Frigate: {e}")
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Unable to restart Frigate.",
                }
            ),
            status_code=500,
        )

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": "Restarting (this can take up to one minute)...",
            }
        ),
        status_code=200,
    )


@router.post(
    "/media/sync",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Start media sync job",
    description="""Start an asynchronous media sync job to find and (optionally) remove orphaned media files.
    Returns 202 with job details when queued, 409 if a job is already running, or 400 if the recordings storage is unavailable.""",
)
def sync_media(body: MediaSyncBody = Body(...)):
    """Start async media sync job - remove orphaned files.

    Syncs specified media types: event snapshots, event thumbnails, review thumbnails,
    previews, exports, and/or recordings. Job runs in background; use /media/sync/current
    or /media/sync/status/{job_id} to check status.

    Args:
        body: MediaSyncBody with dry_run flag and media_types list.
              media_types can include: 'all', 'event_snapshots', 'event_thumbnails',
              'review_thumbnails', 'previews', 'exports', 'recordings'

    Returns:
        202 Accepted with job_id, 409 Conflict if job already running, or 400 if
        the recordings storage is unavailable.
    """
    if not recordings_available():
        return JSONResponse(
            content={"error": RECORDINGS_UNAVAILABLE_MESSAGE},
            status_code=400,
        )

    job_id = start_media_sync_job(
        dry_run=body.dry_run,
        media_types=body.media_types,
        force=body.force,
        verbose=body.verbose,
    )

    if job_id is None:
        # A job is already running
        current = get_current_media_sync_job()
        return JSONResponse(
            content={
                "error": "A media sync job is already running",
                "current_job_id": current.id if current else None,
            },
            status_code=409,
        )

    return JSONResponse(
        content={
            "job": {
                "job_type": "media_sync",
                "status": JobStatusTypesEnum.queued,
                "id": job_id,
            }
        },
        status_code=202,
    )


@router.get(
    "/media/sync/current",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get current media sync job",
    description="""Retrieve the current running media sync job, if any. Returns the job details
    or null when no job is active.""",
)
def get_media_sync_current():
    """Get the current running media sync job, if any."""
    job = get_current_media_sync_job()

    if job is None:
        return JSONResponse(content={"job": None}, status_code=200)

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get(
    "/media/sync/status/{job_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get media sync job status",
    description="""Get status and results for the specified media sync job id. Returns 200 with
    job details including results, or 404 if the job is not found.""",
)
def get_media_sync_status(job_id: str):
    """Get the status of a specific media sync job."""
    job = get_media_sync_job_by_id(job_id)

    if job is None:
        return JSONResponse(
            content={"error": "Job not found"},
            status_code=404,
        )

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get("/labels", dependencies=[Depends(allow_any_authenticated())])
def get_labels(
    camera: str = "",
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        if camera:
            if camera not in allowed_cameras:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Access denied to camera '{camera}'",
                    },
                    status_code=403,
                )
            events = Event.select(Event.label).where(Event.camera == camera).distinct()
        else:
            events = (
                Event.select(Event.label)
                .where(Event.camera << allowed_cameras)
                .distinct()
            )
    except Exception as e:
        logger.error(e)
        return JSONResponse(
            content=({"success": False, "message": "Failed to get labels"}),
            status_code=404,
        )

    labels = sorted([e.label for e in events])
    return JSONResponse(content=labels)


@router.get("/sub_labels", dependencies=[Depends(allow_any_authenticated())])
def get_sub_labels(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        events = (
            Event.select(Event.sub_label)
            .where(Event.camera << allowed_cameras)
            .distinct()
        )
    except Exception:
        return JSONResponse(
            content=({"success": False, "message": "Failed to get sub_labels"}),
            status_code=404,
        )

    sub_labels = [e.sub_label for e in events]

    if None in sub_labels:
        sub_labels.remove(None)

    if split_joined:
        original_labels = sub_labels.copy()

        for label in original_labels:
            if "," in label:
                sub_labels.remove(label)
                parts = label.split(",")

                for part in parts:
                    if part.strip() not in sub_labels:
                        sub_labels.append(part.strip())

    sub_labels.sort()
    return JSONResponse(content=sub_labels)


@router.get(
    "/categorized_object_names",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get known object names by object type",
    description="""Returns the sub labels and attributes this install can attach,
    grouped by object type. Unlike /sub_labels, which reflects what has already been
    detected, this reads the config and model files, so it covers recognized face
    names, named license plates, custom object classification categories, and the
    detector attributes of tracked objects.""",
)
def categorized_object_names(
    request: Request,
    object_type: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    return JSONResponse(
        content=get_categorized_object_names(
            request.app.frigate_config, allowed_cameras, object_type
        )
    )


@router.get("/audio_labels", dependencies=[Depends(allow_any_authenticated())])
def get_audio_labels(request: Request):
    labels = load_labels("/audio-labelmap.txt", prefill=521)

    # configured overrides group several audio classes under one label, and the
    # detector merges them over the defaults at runtime. Offer them here too, or
    # a grouped label could never be picked in the UI.
    config: FrigateConfig = request.app.frigate_config
    labels.update(config.audio.labelmap)

    for camera in config.cameras.values():
        labels.update(camera.audio.labelmap)

    return JSONResponse(content=labels)


@router.get("/plus/models", dependencies=[Depends(allow_any_authenticated())])
def plusModels(request: Request, filterByCurrentModelDetector: bool = False):
    if not request.app.frigate_config.plus_api.is_active():
        return JSONResponse(
            content=({"success": False, "message": "Frigate+ is not enabled"}),
            status_code=400,
        )

    try:
        models: dict[Any, Any] = request.app.frigate_config.plus_api.get_models()
    except PlusRateLimitError as err:
        return plus_rate_limited_response(err)

    if not models["list"]:
        return JSONResponse(
            content=({"success": False, "message": "No models found"}),
            status_code=400,
        )

    modelList = models["list"]

    config: FrigateConfig = request.app.frigate_config
    primary_model = config.primary_model

    # current model type
    modelType = primary_model.model_type

    # current detectorType for comparing to supportedDetectors
    detectorType = config.devices_for_model(primary_model)[0].detector

    validModels = []

    for model in sorted(
        filter(
            lambda m: (
                not filterByCurrentModelDetector
                or (detectorType in m["supportedDetectors"] and modelType in m["type"])
            ),
            modelList,
        ),
        key=(lambda m: m["trainDate"]),
        reverse=True,
    ):
        validModels.append(model)

    return JSONResponse(content=validModels)


@router.post("/plus/validate", dependencies=[Depends(require_role(["admin"]))])
async def validate_plus_key(request: Request):
    """Validate the configured Frigate+ API key with the Frigate+ server."""
    plus_api = request.app.frigate_config.plus_api
    status = await plus_api.validate_key()
    content: dict[str, Any] = {
        "success": status == PlusKeyStatus.valid,
        "status": status.value,
    }

    if status == PlusKeyStatus.rate_limited:
        content["retry_after"] = plus_api.rate_limit_remaining()

    return JSONResponse(content=content)


@router.get(
    "/recognized_license_plates", dependencies=[Depends(allow_any_authenticated())]
)
def get_recognized_license_plates(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        query = (
            Event.select(
                SQL("json_extract(data, '$.recognized_license_plate') AS plate")
            )
            .where(
                (SQL("json_extract(data, '$.recognized_license_plate') IS NOT NULL"))
                & (Event.camera << allowed_cameras)
            )
            .distinct()
        )
        recognized_license_plates = [row[0] for row in query.tuples()]
    except Exception:
        return JSONResponse(
            content=(
                {"success": False, "message": "Failed to get recognized license plates"}
            ),
            status_code=404,
        )

    if split_joined:
        original_recognized_license_plates = recognized_license_plates.copy()
        for recognized_license_plate in original_recognized_license_plates:
            if recognized_license_plate and "," in recognized_license_plate:
                recognized_license_plates.remove(recognized_license_plate)
                parts = recognized_license_plate.split(",")
                for part in parts:
                    if part.strip() not in recognized_license_plates:
                        recognized_license_plates.append(part.strip())

    recognized_license_plates = list(set(recognized_license_plates))
    recognized_license_plates.sort()
    return JSONResponse(content=recognized_license_plates)


@router.get("/timeline", dependencies=[Depends(allow_any_authenticated())])
def timeline(
    camera: str = "all",
    limit: int = 100,
    source_id: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    clauses = []

    selected_columns = [
        Timeline.timestamp,
        Timeline.camera,
        Timeline.source,
        Timeline.source_id,
        Timeline.class_type,
        Timeline.data,
    ]

    if camera != "all":
        clauses.append(Timeline.camera == camera)

    if source_id:
        source_ids = [sid.strip() for sid in source_id.split(",")]
        if len(source_ids) == 1:
            clauses.append(Timeline.source_id == source_ids[0])
        else:
            clauses.append(Timeline.source_id.in_(source_ids))

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(*selected_columns)
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.asc())
        .limit(limit)
        .dicts()
    )

    return JSONResponse(content=[t for t in timeline])


@router.get("/timeline/hourly", dependencies=[Depends(allow_any_authenticated())])
def hourly_timeline(
    params: AppTimelineHourlyQueryParameters = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Get hourly summary for timeline."""
    cameras = params.cameras
    labels = params.labels
    before = params.before
    after = params.after
    limit = params.limit
    tz_name = params.timezone

    _, minute_modifier, _ = get_tz_modifiers(tz_name)
    minute_offset = int(minute_modifier.split(" ")[0])

    clauses = []

    if cameras != "all":
        camera_list = cameras.split(",")
        clauses.append(Timeline.camera << camera_list)

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if labels != "all":
        label_list = labels.split(",")
        clauses.append(Timeline.data["label"] << label_list)

    if before:
        clauses.append(Timeline.timestamp < before)

    if after:
        clauses.append(Timeline.timestamp > after)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(
            Timeline.camera,
            Timeline.timestamp,
            Timeline.data,
            Timeline.class_type,
            Timeline.source_id,
            Timeline.source,
        )
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.desc())
        .limit(limit)
        .dicts()
        .iterator()
    )

    count = 0
    start = 0
    end = 0
    hours: dict[str, list[dict[str, Any]]] = {}

    for t in timeline:
        if count == 0:
            start = t["timestamp"]
        else:
            end = t["timestamp"]

        count += 1

        hour = (
            datetime.fromtimestamp(t["timestamp"]).replace(
                minute=0, second=0, microsecond=0
            )
            + timedelta(
                minutes=minute_offset,
            )
        ).timestamp()
        if hour not in hours:
            hours[hour] = [t]
        else:
            hours[hour].insert(0, t)

    return JSONResponse(
        content={
            "start": start,
            "end": end,
            "count": count,
            "hours": hours,
        }
    )
