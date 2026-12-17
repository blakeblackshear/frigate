"""Helpers for aligning created files with the non-root runtime user."""

import functools
import logging
import os
import pwd

logger = logging.getLogger(__name__)

RUNTIME_USER = "frigate"


@functools.lru_cache(maxsize=1)
def get_runtime_ids() -> tuple[int, int] | None:
    """Return (uid, gid) that services run as, or None when chown is not applicable.

    None when: not root (docker --user, so the host already mapped us),
    FRIGATE_RUN_AS_ROOT=true (escape hatch must not mutate ownership),
    or outside the Frigate container image (no frigate user).
    The result is cached for the process lifetime because the runtime user
    cannot change after boot.
    """
    if os.geteuid() != 0:
        return None

    if os.environ.get("FRIGATE_RUN_AS_ROOT", "false") == "true":
        return None

    try:
        user = pwd.getpwnam(RUNTIME_USER)
    except KeyError:
        return None

    return (user.pw_uid, user.pw_gid)


def chown_to_runtime(path: str) -> None:
    """Best-effort chown of path to the runtime user."""
    ids = get_runtime_ids()

    if ids is None:
        return

    try:
        os.chown(path, *ids)
    except OSError as err:
        logger.warning(f"Unable to set ownership of {path}: {err}")


def find_unwritable_database_path(db_files: tuple[str, ...]) -> str | None:
    """Return the database directory or file the current user can't write, if any.

    db_files starts with the database itself. SQLite creates its -wal and -shm
    files next to it, so the directory has to be writable too.
    """
    db_dir = os.path.dirname(os.path.abspath(db_files[0]))

    if not os.access(db_dir, os.W_OK | os.X_OK):
        return db_dir

    for path in db_files:
        if os.path.exists(path) and not os.access(path, os.R_OK | os.W_OK):
            return path

    return None
