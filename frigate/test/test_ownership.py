"""Tests for runtime ownership helpers."""

import os
import tempfile
import unittest
from unittest.mock import patch

from frigate.util import ownership


class FakePwEntry:
    pw_uid = 1500
    pw_gid = 1500


# The devcontainer image exports FRIGATE_RUN_AS_ROOT, so any test that has to
# reach past the escape-hatch check pins the variable instead of inheriting it.
class TestGetRuntimeIds(unittest.TestCase):
    def setUp(self) -> None:
        ownership.get_runtime_ids.cache_clear()
        # a value cached under this test's patches must not leak into later modules
        self.addCleanup(ownership.get_runtime_ids.cache_clear)

    @patch("frigate.util.ownership.os.geteuid", return_value=1000)
    def test_returns_none_when_not_root(self, _):
        assert ownership.get_runtime_ids() is None

    @patch.dict("os.environ", {"FRIGATE_RUN_AS_ROOT": "true"})
    @patch("frigate.util.ownership.os.geteuid", return_value=0)
    def test_returns_none_with_escape_hatch(self, _):
        assert ownership.get_runtime_ids() is None

    @patch.dict("os.environ", {"FRIGATE_RUN_AS_ROOT": "false"})
    @patch("frigate.util.ownership.pwd.getpwnam", side_effect=KeyError)
    @patch("frigate.util.ownership.os.geteuid", return_value=0)
    def test_returns_none_outside_frigate_image(self, *_):
        assert ownership.get_runtime_ids() is None

    @patch.dict("os.environ", {"FRIGATE_RUN_AS_ROOT": "false"})
    @patch("frigate.util.ownership.pwd.getpwnam", return_value=FakePwEntry())
    @patch("frigate.util.ownership.os.geteuid", return_value=0)
    def test_returns_frigate_ids_as_root(self, *_):
        assert ownership.get_runtime_ids() == (1500, 1500)

    @patch.dict("os.environ", {"FRIGATE_RUN_AS_ROOT": "false"})
    @patch("frigate.util.ownership.pwd.getpwnam", return_value=FakePwEntry())
    @patch("frigate.util.ownership.os.geteuid", return_value=0)
    def test_caches_lookup(self, _geteuid, getpwnam):
        assert ownership.get_runtime_ids() == (1500, 1500)
        assert ownership.get_runtime_ids() == (1500, 1500)
        getpwnam.assert_called_once()


class TestChownToRuntime(unittest.TestCase):
    def setUp(self) -> None:
        ownership.get_runtime_ids.cache_clear()
        # a value cached under this test's patches must not leak into later modules
        self.addCleanup(ownership.get_runtime_ids.cache_clear)

    @patch("frigate.util.ownership.os.chown")
    @patch("frigate.util.ownership.get_runtime_ids", return_value=None)
    def test_noop_when_no_runtime_ids(self, _, chown):
        ownership.chown_to_runtime("/config/test")
        chown.assert_not_called()

    @patch("frigate.util.ownership.os.chown")
    @patch("frigate.util.ownership.get_runtime_ids", return_value=(1500, 1500))
    def test_chowns_to_runtime_ids(self, _, chown):
        ownership.chown_to_runtime("/config/test")
        chown.assert_called_once_with("/config/test", 1500, 1500)

    @patch("frigate.util.ownership.os.chown", side_effect=OSError("ro fs"))
    @patch("frigate.util.ownership.get_runtime_ids", return_value=(1500, 1500))
    def test_swallows_oserror(self, *_):
        ownership.chown_to_runtime("/config/test")  # must not raise


class TestFindUnwritableDatabasePath(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_dir = os.path.join(tmp.name, "db")
        os.mkdir(self.db_dir)
        # restore access so cleanup can remove the tree
        self.addCleanup(os.chmod, self.db_dir, 0o755)
        self.db_path = os.path.join(self.db_dir, "frigate.db")
        self.db_files = (
            self.db_path,
            f"{self.db_path}-wal",
            f"{self.db_path}-shm",
            os.path.join(self.db_dir, "backup.db"),
        )

    def test_writable_directory_without_database(self):
        assert ownership.find_unwritable_database_path(self.db_files) is None

    def test_writable_directory_and_database(self):
        open(self.db_path, "w").close()
        assert ownership.find_unwritable_database_path(self.db_files) is None

    def test_missing_directory(self):
        missing_dir = os.path.join(self.db_dir, "missing")
        db_files = (os.path.join(missing_dir, "frigate.db"),)
        assert ownership.find_unwritable_database_path(db_files) == missing_dir

    @unittest.skipIf(os.geteuid() == 0, "root bypasses permission checks")
    def test_unwritable_directory(self):
        os.chmod(self.db_dir, 0o555)
        assert ownership.find_unwritable_database_path(self.db_files) == self.db_dir

    @unittest.skipIf(os.geteuid() == 0, "root bypasses permission checks")
    def test_unwritable_database(self):
        open(self.db_path, "w").close()
        os.chmod(self.db_path, 0o444)
        assert ownership.find_unwritable_database_path(self.db_files) == self.db_path

    @unittest.skipIf(os.geteuid() == 0, "root bypasses permission checks")
    def test_unwritable_backup(self):
        backup = self.db_files[3]
        open(self.db_path, "w").close()
        open(backup, "w").close()
        os.chmod(backup, 0o444)
        assert ownership.find_unwritable_database_path(self.db_files) == backup


if __name__ == "__main__":
    unittest.main()
