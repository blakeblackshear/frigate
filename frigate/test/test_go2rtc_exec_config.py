"""Tests for the go2rtc exec-related options applied at startup."""

import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ruamel.yaml import YAML

from frigate.ffmpeg_presets import FPS_VFR_PARAM
from frigate.util.services import (
    apply_go2rtc_ffmpeg_config,
    is_restricted_go2rtc_api_source,
    is_restricted_go2rtc_source,
)

FFMPEG_PATH = "/usr/lib/ffmpeg/7.0/bin/ffmpeg"


class TestBirdseyeRestream(unittest.TestCase):
    def _restream_command(self, preset: str = "") -> str:
        script = (
            Path(__file__).resolve().parents[2]
            / "docker/main/rootfs/usr/local/go2rtc/create_config.py"
        )
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.yml"
            config.write_text(
                f"birdseye:\n  restream: true\nffmpeg:\n  hwaccel_args: '{preset}'\n"
            )
            output = Path(directory) / "go2rtc.yaml"
            # Redirect the startup script's exclusive create away from /dev/shm.
            open_file = os.open

            def open_output(path, flags, mode):
                assert path == "/dev/shm/go2rtc.yaml"
                return open_file(output, flags, mode)

            with (
                patch.dict(os.environ, CONFIG_FILE=str(config)),
                patch("os.open", side_effect=open_output),
                patch(
                    "frigate.ffmpeg_presets._gpu_selector.get_gpu_arg",
                    return_value="/dev/dri/renderD128",
                ),
            ):
                runpy.run_path(str(script))

            return YAML(typ="safe").load(output)["streams"]["birdseye"]

    def test_restream_timestamps_and_keyframes(self):
        input_args, output_args = self._restream_command().split(" -i ")
        assert "-use_wallclock_as_timestamps 1" in input_args
        assert "-framerate 10" in input_args
        assert "-r " not in input_args
        assert FPS_VFR_PARAM in output_args
        assert "-force_key_frames expr:gte(t,n_forced*10)" in output_args
        assert output_args.endswith("-f rtsp {output}")

    def test_forced_idr_options(self):
        for preset, option in (
            ("preset-intel-qsv-h264", "-forced_idr"),
            ("preset-intel-qsv-h265", "-forced_idr"),
            ("preset-nvidia", "-forced-idr"),
            ("preset-nvidia-h264", "-forced-idr"),
            ("preset-nvidia-h265", "-forced-idr"),
            ("preset-vaapi", None),
            ("", None),
        ):
            with self.subTest(preset=preset):
                _, output_args = self._restream_command(preset).split(" -i ")
                assert "-force_key_frames expr:gte(t,n_forced*10)" in output_args
                assert ("-forced_idr 1" in output_args) == (option == "-forced_idr")
                assert ("-forced-idr 1" in output_args) == (option == "-forced-idr")


class TestApplyGo2rtcFfmpegConfig(unittest.TestCase):
    def setUp(self):
        # the override is snapshotted from the environment at import time
        exec_patch = patch("frigate.util.services._GO2RTC_ARBITRARY_EXEC_ENV", None)
        exec_patch.start()
        self.addCleanup(exec_patch.stop)

    def test_sets_bin_when_missing(self):
        config = {}
        assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == []
        assert config["ffmpeg"] == {"bin": FFMPEG_PATH}

    def test_limits_exec_and_echo_to_ffmpeg(self):
        config = {}
        apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH)
        assert config["exec"] == {"allow_paths": [FFMPEG_PATH]}
        assert config["echo"] == {"allow_paths": [FFMPEG_PATH]}

    def test_forces_exec_allowlist_override(self):
        config = {"exec": {"allow_paths": ["/bin/bash"]}, "echo": {}}
        assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == ["exec", "echo"]
        assert config["exec"] == {"allow_paths": [FFMPEG_PATH]}
        assert config["echo"] == {"allow_paths": [FFMPEG_PATH]}

    def test_forces_bin_override(self):
        config = {"ffmpeg": {"bin": "/bin/sh", "global": "-c 'id' x"}}
        assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == ["ffmpeg.bin"]
        assert config["ffmpeg"]["bin"] == FFMPEG_PATH

    def test_keeps_saved_templates(self):
        config = {"ffmpeg": {"global": "-vaapi_device /dev/dri/renderD128"}}
        assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == []
        assert config["ffmpeg"]["global"] == "-vaapi_device /dev/dri/renderD128"

    def test_disables_ngrok(self):
        config = {"ngrok": {"command": "/bin/sh -c id"}}
        assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == ["ngrok"]
        assert config["ngrok"] == {"command": ""}

    def test_allows_bin_and_ngrok_when_override_set(self):
        config = {
            "ffmpeg": {"bin": "/usr/bin/ffmpeg"},
            "ngrok": {"command": "ngrok tcp 8555"},
        }
        with patch("frigate.util.services._GO2RTC_ARBITRARY_EXEC_ENV", "true"):
            assert apply_go2rtc_ffmpeg_config(config, FFMPEG_PATH) == []
        assert config["ffmpeg"]["bin"] == "/usr/bin/ffmpeg"
        assert config["ngrok"] == {"command": "ngrok tcp 8555"}
        assert "exec" not in config
        assert "echo" not in config


class TestRestrictedGo2rtcVarExpansion(unittest.TestCase):
    """go2rtc expands `${VAR:default}` over the raw config before parsing, and
    the default can name an exec source, so a `${` source is restricted."""

    def setUp(self):
        exec_patch = patch(
            "frigate.util.services.is_go2rtc_arbitrary_exec_allowed",
            return_value=False,
        )
        self.mock_exec_allowed = exec_patch.start()
        self.addCleanup(exec_patch.stop)

    def test_var_expansion_source_is_restricted(self):
        for source in (
            "${NOPE:exec:touch /tmp/x}",
            "rtsp://host/${CAM}",
            "  ${NOPE:exec:id}",
        ):
            self.assertTrue(is_restricted_go2rtc_source(source), source)
            self.assertTrue(is_restricted_go2rtc_api_source(source), source)

    def test_plain_sources_are_not_restricted(self):
        for source in (
            "rtsp://user:pass@host/stream",
            "ffmpeg:front#video=h264#height=720",
        ):
            self.assertFalse(is_restricted_go2rtc_source(source), source)
            self.assertFalse(is_restricted_go2rtc_api_source(source), source)

    def test_var_expansion_allowed_when_override_set(self):
        self.mock_exec_allowed.return_value = True
        self.assertFalse(is_restricted_go2rtc_source("${NOPE:exec:id}"))


if __name__ == "__main__":
    unittest.main()
