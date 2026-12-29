# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class LockError(ValueError):
    """The operating system did not grant an exclusive lock."""


class UnsafeLockPath(ValueError):
    """The lock path is unresolved or a symbolic link."""


@contextmanager
def file_lock(path: Path, *, existing_only: bool = False) -> Iterator[None]:
    """Acquire an exclusive, nonblocking lock on a persistent file.

    The lock is released when the context ends or the process exits.

    :param existing_only: Require an existing lock file without creating one.
    :raises UnsafeLockPath: If the path is unresolved or a symbolic link.
    :raises IsADirectoryError: If the path names a directory.
    :raises LockError: If the operating system cannot grant the lock.
    :raises OSError: If the file cannot be opened.
    """
    if path.is_symlink() or path.resolve() != path:
        raise UnsafeLockPath(f"Unsafe lock path: {path}")
    if path.is_dir():
        raise IsADirectoryError(f"Lock path is a directory: {path}")
    with path.open("r+b" if existing_only else "a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise LockError(f"File is locked: {path}") from error
        yield
