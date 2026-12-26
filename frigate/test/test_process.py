import multiprocessing as mp
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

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
        def pre_run_setup(process: FrigateProcess, _: LoggerConfig) -> None:
            process.logger = MagicMock()

        # run() is called in this process, so it can't touch what other tests share
        for target, replacement in (
            ("frigate.record.record.RecordingMaintainer", FakeMaintainer),
            ("frigate.review.review.ReviewSegmentMaintainer", FakeMaintainer),
            ("frigate.embeddings.maintainer.EmbeddingMaintainer", FakeMaintainer),
            ("frigate.record.record.SqliteQueueDatabase", MagicMock()),
            ("frigate.embeddings.cv2.setNumThreads", MagicMock()),
            ("frigate.util.process.FrigateProcess.pre_run_setup", pre_run_setup),
            ("threading.excepthook", lambda _: None),
        ):
            target_patch = patch(target, replacement)
            target_patch.start()
            self.addCleanup(target_patch.stop)

        config = SimpleNamespace(
            logger=LoggerConfig(), cameras={}, database=SimpleNamespace(path="")
        )
        self.stop_event = threading.Event()
        self.processes = (
            RecordProcess(config, self.stop_event),
            ReviewProcess(config, self.stop_event),
            EmbeddingProcess(config, None, self.stop_event),
        )

    def test_crashed_maintainer_exits_with_an_error(self) -> None:
        for process in self.processes:
            with self.subTest(process.name):
                with self.assertRaises(SystemExit) as raised:
                    process.run()

                self.assertEqual(raised.exception.code, 1)

    def test_shutdown_exits_cleanly(self) -> None:
        self.stop_event.set()

        for process in self.processes:
            with self.subTest(process.name):
                process.run()


if __name__ == "__main__":
    unittest.main()
