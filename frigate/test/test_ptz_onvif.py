"""Tests for ONVIF state that must not depend on the autotracking config.

Regression coverage for a camera that is initialized while autotracking is off and
has it enabled later, which is the normal wizard flow: set the camera up first,
configure autotracking afterwards. get_camera_status skips its re-init branch when
init is True, so everything it reads must exist whether or not autotracking was
enabled at init time.

Also covers the inverse direction: the ptz movement timestamps must not be written
for a camera that has autotracking off, because nothing clears them back out.
"""

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock

from frigate.camera import PTZMetrics
from frigate.config import FrigateConfig
from frigate.ptz.autotrack import ptz_moving_at_frame_time
from frigate.ptz.onvif import OnvifCommandEnum, OnvifController

CAMERA = "ptz_cam"


def _config(autotracking_enabled: bool) -> FrigateConfig:
    return FrigateConfig(
        **{
            "mqtt": {"enabled": False},
            "cameras": {
                CAMERA: {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"width": 1920, "height": 1080},
                    "zones": {"zone": {"coordinates": "0,0,1,0,1,1,0,1"}},
                    "onvif": {
                        "host": "10.0.0.1",
                        "autotracking": {
                            "enabled": autotracking_enabled,
                            "required_zones": ["zone"],
                        },
                    },
                }
            },
        }
    )


def _make_profile(token: str = "profile_1", has_encoder: bool = True) -> MagicMock:
    profile = MagicMock()
    profile.token = token
    profile.Name = "MainStream"
    profile.VideoEncoderConfiguration = MagicMock() if has_encoder else None
    ptz_config = MagicMock()
    ptz_config.token = "ptz_config_1"
    ptz_config.DefaultContinuousPanTiltVelocitySpace = "space"
    ptz_config.DefaultContinuousZoomVelocitySpace = "space"
    profile.PTZConfiguration = ptz_config
    return profile


def _make_onvif_camera() -> MagicMock:
    """A camera that supports PTZ but nothing optional, so init takes the simplest
    path through the feature detection below."""
    onvif = MagicMock()
    onvif.update_xaddrs = AsyncMock()

    video_source = MagicMock()
    video_source.token = "video_source_1"

    media = MagicMock()
    media.GetProfiles = AsyncMock(return_value=[_make_profile()])
    media.GetVideoSources = AsyncMock(return_value=[video_source])
    onvif.create_media_service = AsyncMock(return_value=media)
    onvif.get_definition = MagicMock(return_value={"ptz": "definition"})

    ptz = MagicMock()
    # create_type is a local WSDL lookup, so tag the result to assert on it later
    ptz.create_type = MagicMock(side_effect=lambda name: MagicMock(request_type=name))
    ptz.GetConfigurationOptions = AsyncMock(side_effect=Exception("not supported"))
    onvif.create_ptz_service = AsyncMock(return_value=ptz)
    onvif.create_imaging_service = AsyncMock(side_effect=Exception("not supported"))
    return onvif


def _make_controller(autotracking_enabled: bool) -> OnvifController:
    """Build a controller without invoking __init__, which would start an event loop
    thread and reach out to the camera."""
    config = _config(autotracking_enabled)
    controller = OnvifController.__new__(OnvifController)
    controller.config = config
    controller.cams = {
        CAMERA: {"onvif": _make_onvif_camera(), "init": False, "presets": {}}
    }
    controller.failed_cams = {}
    controller.ptz_metrics = {CAMERA: MagicMock()}
    return controller


def _make_move_controller(autotracking_enabled: bool) -> OnvifController:
    """Build an already initialized controller for a camera that supports relative
    FOV movement, with real metrics so the timestamp writes can be asserted on."""
    config = _config(autotracking_enabled)
    controller = OnvifController.__new__(OnvifController)
    controller.config = config
    controller.failed_cams = {}

    ptz = MagicMock()
    ptz.RelativeMove = AsyncMock()
    controller.cams = {
        CAMERA: {
            "init": True,
            "active": False,
            "ptz": ptz,
            "features": ["pt", "pt-r-fov"],
            "relative_move_request": MagicMock(),
            "relative_fov_range": {
                "XRange": {"Min": -1.0, "Max": 1.0},
                "YRange": {"Min": -1.0, "Max": 1.0},
            },
        }
    }
    controller.ptz_metrics = {CAMERA: PTZMetrics()}
    return controller


class TestOnvifInitRequests(unittest.IsolatedAsyncioTestCase):
    async def test_camera_status_independent_of_autotracking_at_init(self) -> None:
        # the wizard flow: onvif configured first, autotracking enabled later
        for autotracking_enabled in (True, False):
            with self.subTest(autotracking_enabled=autotracking_enabled):
                controller = _make_controller(autotracking_enabled)
                controller.status_locks = {CAMERA: asyncio.Lock()}

                self.assertTrue(await controller._init_onvif(CAMERA))

                status = MagicMock()
                status.MoveStatus.PanTilt = "IDLE"
                status.MoveStatus.Zoom = "IDLE"
                ptz = controller.cams[CAMERA]["ptz"]
                ptz.GetStatus = AsyncMock(return_value=status)

                await controller.get_camera_status(CAMERA)

                ptz.GetStatus.assert_awaited_once_with({"ProfileToken": "profile_1"})
                self.assertFalse(controller.cams[CAMERA]["active"])

    async def test_requests_built_without_contacting_camera(self) -> None:
        # create_type is a local WSDL lookup; cameras that do not implement
        # GetServiceCapabilities must not be asked about it during init
        controller = _make_controller(autotracking_enabled=False)

        await controller._init_onvif(CAMERA)

        ptz = controller.cams[CAMERA]["ptz"]
        ptz.GetServiceCapabilities.assert_not_called()
        ptz.GetStatus.assert_not_called()

    async def test_init_completes_without_video_sources(self) -> None:
        controller = _make_controller(autotracking_enabled=False)
        media = await controller.cams[CAMERA]["onvif"].create_media_service()
        media.GetVideoSources.return_value = []

        self.assertTrue(await controller._init_onvif(CAMERA))
        self.assertIsNone(controller.cams[CAMERA]["video_source_token"])

    async def test_profile_with_encoder_is_preferred_but_not_required(self) -> None:
        # Media1 profiles for H.265 streams have no encoder
        h265 = _make_profile("h265", has_encoder=False)
        h265_sub = _make_profile("h265_sub", has_encoder=False)
        h264 = _make_profile("h264")
        h264_sub = _make_profile("h264_sub")

        for profiles, expected in (
            ([h265, h265_sub], ["h265", "h265_sub"]),
            ([h265, h264, h264_sub], ["h264", "h264_sub", "h265"]),
        ):
            with self.subTest(expected=expected):
                controller = _make_controller(autotracking_enabled=False)
                onvif = controller.cams[CAMERA]["onvif"]
                media = onvif.create_media_service.return_value
                media.GetProfiles.return_value = profiles

                self.assertTrue(await controller._init_onvif(CAMERA))

                cam = controller.cams[CAMERA]
                self.assertEqual(cam["move_request"].ProfileToken, expected[0])
                self.assertEqual([p["token"] for p in cam["profiles"]], expected)

    async def test_configured_profile_does_not_need_an_encoder(self) -> None:
        h264 = _make_profile("h264")
        h265 = _make_profile("h265", has_encoder=False)
        h265.Name = "H265Stream"

        for configured in (h265.token, h265.Name):
            with self.subTest(configured=configured):
                controller = _make_controller(autotracking_enabled=False)
                controller.config.cameras[CAMERA].onvif.profile = configured
                onvif = controller.cams[CAMERA]["onvif"]
                media = onvif.create_media_service.return_value
                media.GetProfiles.return_value = [h264, h265]

                self.assertTrue(await controller._init_onvif(CAMERA))

                move_request = controller.cams[CAMERA]["move_request"]
                self.assertEqual(move_request.ProfileToken, "h265")

    async def test_init_skips_empty_presets(self) -> None:
        # zeep parses an empty Preset element as None
        controller = _make_controller(autotracking_enabled=False)
        ptz = controller.cams[CAMERA]["onvif"].create_ptz_service.return_value
        preset = MagicMock(Name="Preset001")
        preset.__getitem__.side_effect = {"token": "1"}.__getitem__
        ptz.GetPresets = AsyncMock(return_value=[None, preset])

        self.assertTrue(await controller._init_onvif(CAMERA))
        self.assertEqual(controller.cams[CAMERA]["presets"], {"preset001": "1"})

    async def test_fov_movement_requires_reported_position(self) -> None:
        # cameras with StatusPosition="false" omit Position from GetStatus
        for position in (MagicMock(), None):
            with self.subTest(position=position):
                controller = _make_controller(autotracking_enabled=False)
                ptz = controller.cams[CAMERA]["onvif"].create_ptz_service.return_value
                ptz_config = MagicMock()
                ptz_config.Spaces.RelativePanTiltTranslationSpace = [
                    {"URI": "http://www.onvif.org/TranslationSpaceFov"}
                ]
                ptz.GetConfigurationOptions = AsyncMock(return_value=ptz_config)
                ptz.GetStatus = AsyncMock(return_value=MagicMock(Position=position))

                self.assertTrue(await controller._init_onvif(CAMERA))
                self.assertEqual(
                    "pt-r-fov" in controller.cams[CAMERA]["features"],
                    position is not None,
                )


class TestManualRelativeMoveMetrics(unittest.IsolatedAsyncioTestCase):
    """A manual move from the UI (click to move, drag to zoom) sends move_relative
    for any camera that advertises pt-r-fov, autotracking or not."""

    async def test_metrics_untouched_when_autotracking_disabled(self) -> None:
        # only camera_maintenance polls get_camera_status, and only for autotracking
        # cameras, so a manual move that starts the clock here is never stopped
        controller = _make_move_controller(autotracking_enabled=False)
        metrics = controller.ptz_metrics[CAMERA]
        metrics.frame_time.value = 1000.0

        await controller._move_relative(CAMERA, 0.25, -0.25, 0, 1)

        controller.cams[CAMERA]["ptz"].RelativeMove.assert_awaited_once()
        self.assertEqual(metrics.start_time.value, 0)
        self.assertEqual(metrics.stop_time.value, 0)
        self.assertTrue(metrics.motor_stopped.is_set())

    async def test_detection_regions_not_suppressed_after_manual_move(self) -> None:
        # the symptom of the bug: object detection stops entirely because motion
        # boxes are never promoted to detection regions again
        controller = _make_move_controller(autotracking_enabled=False)
        metrics = controller.ptz_metrics[CAMERA]
        metrics.frame_time.value = 1000.0

        await controller._move_relative(CAMERA, 0.25, -0.25, 0, 1)

        for later_frame_time in (1001.0, 1060.0, 4600.0):
            with self.subTest(frame_time=later_frame_time):
                self.assertFalse(
                    ptz_moving_at_frame_time(
                        later_frame_time,
                        metrics.start_time.value,
                        metrics.stop_time.value,
                    )
                )

    async def test_failed_move_does_not_raise(self) -> None:
        # an exception here ends the autotracker's move queue consumer for good
        controller = _make_move_controller(autotracking_enabled=True)
        controller.cams[CAMERA]["ptz"].RelativeMove.side_effect = TimeoutError

        await controller._move_relative(CAMERA, 0.25, -0.25, 0, 1)

        self.assertFalse(controller.cams[CAMERA]["active"])

    async def test_failed_preset_and_zoom_moves_do_not_raise(self) -> None:
        # camera_maintenance and the move queue consumer end on an exception
        controller = _make_move_controller(autotracking_enabled=True)
        cam = controller.cams[CAMERA]
        cam["features"] += ["zoom", "zoom-a"]
        cam["presets"] = {"home": "token_1"}
        cam["move_request"] = MagicMock()
        cam["absolute_zoom_range"] = {"XRange": {"Min": 0.0, "Max": 1.0}}
        cam["ptz"].GotoPreset = AsyncMock(side_effect=TimeoutError)
        cam["ptz"].ContinuousMove = AsyncMock(side_effect=TimeoutError)
        cam["ptz"].AbsoluteMove = AsyncMock(side_effect=TimeoutError)

        moves = {
            "preset": (
                controller._move_to_preset(CAMERA, "home"),
                cam["ptz"].GotoPreset,
            ),
            "zoom": (
                controller._zoom(CAMERA, OnvifCommandEnum.zoom_in),
                cam["ptz"].ContinuousMove,
            ),
            "zoom_absolute": (
                controller._zoom_absolute(CAMERA, 0.5, 1),
                cam["ptz"].AbsoluteMove,
            ),
        }

        for name, (move, request) in moves.items():
            with self.subTest(move=name):
                await move
                request.assert_awaited_once()
                self.assertFalse(cam["active"])

    async def test_metrics_written_when_autotracking_enabled(self) -> None:
        # get_camera_status resets stop_time once the camera reports IDLE, so the
        # autotracking path keeps its motion estimation timestamps
        controller = _make_move_controller(autotracking_enabled=True)
        metrics = controller.ptz_metrics[CAMERA]
        metrics.frame_time.value = 1000.0

        await controller._move_relative(CAMERA, 0.25, -0.25, 0, 1)

        self.assertEqual(metrics.start_time.value, 1000.0)
        self.assertEqual(metrics.stop_time.value, 0)
        self.assertFalse(metrics.motor_stopped.is_set())
        self.assertTrue(
            ptz_moving_at_frame_time(
                1001.0, metrics.start_time.value, metrics.stop_time.value
            )
        )


class TestOnvifClose(unittest.TestCase):
    """close() must release everything on the loop, since whatever it leaves is
    garbage collected during interpreter shutdown, where the resulting warnings
    fail to log and fill the shutdown output with logging errors."""

    def setUp(self) -> None:
        self.controller = _make_controller(autotracking_enabled=False)
        self.onvif = self.controller.cams[CAMERA]["onvif"]
        self.onvif.close = AsyncMock()
        self.controller.config_subscriber = MagicMock()
        self.controller.loop = asyncio.new_event_loop()
        self.controller.loop_thread = threading.Thread(
            target=self.controller._run_event_loop, daemon=True
        )
        self.controller.loop_thread.start()
        self.addCleanup(self.controller.loop.close)

    def test_close_closes_camera_sessions(self) -> None:
        self.controller.close()

        self.onvif.close.assert_awaited_once()

    def test_close_cancels_tasks_left_on_the_loop(self) -> None:
        async def forever() -> None:
            while True:
                await asyncio.sleep(1)

        poll = asyncio.run_coroutine_threadsafe(forever(), self.controller.loop)

        self.controller.close()

        self.assertTrue(poll.cancelled())
        self.assertFalse(self.controller.loop_thread.is_alive())


if __name__ == "__main__":
    unittest.main()
