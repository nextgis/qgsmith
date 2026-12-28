import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Lock a persistent file; the OS releases it when the process exits."""
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"Unsafe build lock: {path}")
    if path.is_dir():
        raise ValueError(
            f"Legacy build lock has no owner information: {path}; "
            "verify no older qgsmith process is running before moving it"
        )
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f"Build output is locked: {path}") from error
        yield
