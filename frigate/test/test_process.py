import multiprocessing as mp
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import frigate.__main__ as frigate_main
import frigate.log
from frigate.config import FrigateConfig
from frigate.config.logger import LoggerConfig
from frigate.embeddings import EmbeddingProcess
from frigate.record.record import RecordProcess
from frigate.review.review import ReviewProcess
from frigate.util.process import FrigateProcess

ENV_KEY = "FRIGATE_TEST_PROCESS_ENV"


class EnvReportingProcess(FrigateProcess):
    def __init__(self, stop_event, result_queue):
        super().__init__(stop_event, 0, name="env_reporter", daemon=True)
        self.result_queue = result_queue

    def run(self) -> None:
        self.pre_run_setup()
        self.result_queue.put(os.environ.get(ENV_KEY))


def _run_main_and_report(result_queue) -> None:
    """Run frigate's main() with the config load and app faked out.

    Runs in a fresh interpreter so no earlier test has started the forkserver.
    """
    mp.set_start_method("forkserver", force=True)

    def load(**kwargs):
        os.environ[ENV_KEY] = "applied"
        return SimpleNamespace()

    def setup_logging(manager):
        frigate.log.log_listener = SimpleNamespace(queue=manager.Queue())

    class FakeApp:
        def __init__(self, config, manager, stop_event):
            self.stop_event = stop_event

        def start(self):
            child_queue = mp.Queue()
            process = EnvReportingProcess(self.stop_event, child_queue)
            process.start()
            result_queue.put(child_queue.get(timeout=30))
            process.join(timeout=10)

    try:
        with (
            patch.object(sys, "argv", ["frigate"]),
            patch.object(FrigateConfig, "load", load),
            patch("frigate.__main__.setup_logging", setup_logging),
            patch("frigate.__main__.FrigateApp", FakeApp),
        ):
            frigate_main.main()
    except Exception as err:
        result_queue.put(f"error: {err!r}")


class TestWorkerEnvironment(unittest.TestCase):
    def test_env_applied_by_config_load_reaches_worker_processes(self):
        ctx = mp.get_context("spawn")
        result_queue = ctx.Queue()
        runner = ctx.Process(target=_run_main_and_report, args=(result_queue,))
        runner.start()

        try:
            self.assertEqual(result_queue.get(timeout=60), "applied")
        finally:
            runner.join(timeout=10)

            if runner.is_alive():
                runner.terminate()
                runner.join()


class FakeMaintainer(threading.Thread):
    """Crashes unless a shutdown was requested."""

    def __init__(self, *args: Any) -> None:
        super().__init__(name="fake_maintainer")
        self.stop_event = args[-1]

    def run(self) -> None:
        if not self.stop_event.is_set():
            raise RuntimeError("crash")


class TestMaintainerExitCode(unittest.TestCase):
    """The watchdog only restarts a process that exits with an error."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = SimpleNamespace(
            logger=LoggerConfig(),
            cameras={},
            database=SimpleNamespace(path=os.path.join(folder.name, "test.db")),
        )

        # the processes are forked, so they inherit these
        for target, replacement in (
            ("frigate.record.record.RecordingMaintainer", FakeMaintainer),
            ("frigate.review.review.ReviewSegmentMaintainer", FakeMaintainer),
            ("frigate.embeddings.maintainer.EmbeddingMaintainer", FakeMaintainer),
            ("frigate.log.log_listener", SimpleNamespace(queue=mp.Queue())),
            ("threading.excepthook", lambda _: None),
        ):
            target_patch = patch(target, replacement)
            target_patch.start()
            self.addCleanup(target_patch.stop)

    def _exit_codes(self, stop_event: Any) -> dict[str, int | None]:
        processes = {
            "recording": RecordProcess(self.config, stop_event),
            "review": ReviewProcess(self.config, stop_event),
            "embeddings": EmbeddingProcess(self.config, None, stop_event),
        }

        for process in processes.values():
            process.start()

        for process in processes.values():
            process.join(20)

        return {name: process.exitcode for name, process in processes.items()}

    def test_crashed_maintainer_exits_with_an_error(self) -> None:
        self.assertEqual(
            self._exit_codes(mp.Event()),
            {"recording": 1, "review": 1, "embeddings": 1},
        )

    def test_shutdown_exits_cleanly(self) -> None:
        stop_event = mp.Event()
        stop_event.set()

        self.assertEqual(
            self._exit_codes(stop_event),
            {"recording": 0, "review": 0, "embeddings": 0},
        )


if __name__ == "__main__":
    unittest.main()
