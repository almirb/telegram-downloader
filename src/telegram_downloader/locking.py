"""Directory lock: prevents two runs from writing to the same files."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import IO

LOCK_FILENAME = ".downloader.lock"


class OutputLockedError(RuntimeError):
    """Another run is already downloading into this folder."""


if os.name == "nt":
    import msvcrt

    def _try_lock(handle: IO[bytes]) -> bool:
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(handle: IO[bytes]) -> None:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:
    import fcntl

    def _try_lock(handle: IO[bytes]) -> bool:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(handle: IO[bytes]) -> None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


@contextmanager
def lock_output_dir(output_dir: Path):
    """Claim exclusive use of the folder. The OS releases the lock if the process dies."""
    lock_path = output_dir / LOCK_FILENAME
    handle = open(lock_path, "a+b")
    handle.seek(0)

    if not _try_lock(handle):
        handle.close()
        raise OutputLockedError(
            f"A download is already running in {output_dir}.\n"
            "Two runs in the same folder corrupt each other's .part files. "
            "Wait for the first one to finish, or pick another folder with --output."
        )

    try:
        yield
    finally:
        _unlock(handle)
        handle.close()
