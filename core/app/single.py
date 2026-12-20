"""One trading core per data folder. Two cores on the same folder (the desktop app and a headless one, say) would
both manage the same trades, so the second one refuses to start. Windows and Linux release the lock by themselves
when the process ends, even after a crash."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_held: list[int] = []  # open for as long as the process lives


class AlreadyRunning(Exception):
    pass


def take(data_dir: Path) -> None:
    fd = os.open(data_dir / "core.lock", os.O_RDWR | os.O_CREAT)
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        raise AlreadyRunning("Trading Companion is already running on this PC with the same data.") from e
    _held.append(fd)


def release() -> None:
    while _held:
        os.close(_held.pop())
