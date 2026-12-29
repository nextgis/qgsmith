# SPDX-License-Identifier: GPL-2.0-or-later

import os
import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def settings_lock(path: Path) -> Iterator[None]:
    """Use the exclusive lock file shared by Qt's INI settings writers.

    Publish the PID, executable name and host as QLockFile does so Qt can
    identify a live owner. This writer fails fast on an existing lock and
    leaves stale-lock recovery to Qt.
    """
    lock = path.with_name(path.name + ".lock")
    identity = _lock_identity()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(lock, flags, 0o666)
    except FileExistsError as error:
        raise ValueError(
            f"QGIS settings are locked: {lock}; try again."
        ) from error
    with os.fdopen(descriptor, "wb") as stream:
        owner = os.fstat(stream.fileno())
        try:
            stream.write(identity)
            stream.flush()
            yield
        finally:
            try:
                stream.close()
            finally:
                _release(lock, owner)


def _release(lock: Path, owner: os.stat_result) -> None:
    try:
        if os.path.samestat(owner, lock.lstat()):
            lock.unlink()
    except FileNotFoundError:
        pass


def _lock_identity() -> bytes:
    executable = Path(sys.executable).resolve().name
    fields = (
        str(os.getpid()),
        executable,
        socket.gethostname(),
        _linux_id("/etc/machine-id"),
        _linux_id("/proc/sys/kernel/random/boot_id"),
    )
    return ("\n".join(fields) + "\n").encode("utf-8")


def _linux_id(path: str) -> str:
    if sys.platform == "linux":
        try:
            return Path(path).read_text(encoding="ascii").strip()
        except OSError:
            pass
    return ""
