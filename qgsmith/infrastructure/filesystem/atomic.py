# SPDX-License-Identifier: GPL-2.0-or-later

import os
import stat
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class Replacement:
    """Bind output bytes to an absolute, resolved target and expected state.

    ``original=None`` requires a new file. Equal byte strings make this a
    guard: the batch verifies the file but never replaces it.
    """

    target: Path
    original: bytes | None
    data: bytes

    def verify(self) -> None:
        """Reject symlinks, unresolved paths and changes since preparation.

        :raises ValueError: If the path or observed bytes violate the guard.
        :raises OSError: If the current file cannot be read.
        """
        if self.target.resolve() != self.target or self.target.is_symlink():
            raise ValueError(f"Unsafe output path: {self.target}")
        actual = self.target.read_bytes() if self.target.exists() else None
        if actual != self.original:
            raise ValueError(f"Concurrent change: {self.target}")

    def stage(self, stack: ExitStack) -> Path:
        """Verify and sync a temporary sibling in the existing directory.

        The caller's stack owns cleanup even if staging fails. Preserve the
        existing mode on replacement and check the staged bytes before use.
        """
        self.verify()
        with NamedTemporaryFile(
            dir=self.target.parent, delete=False
        ) as stream:
            path = Path(stream.name)
            stack.callback(path.unlink, missing_ok=True)
            stream.write(self.data)
            stream.flush()
            os.fsync(stream.fileno())
        if self.original is not None:
            path.chmod(stat.S_IMODE(self.target.stat().st_mode))
        if path.read_bytes() != self.data:
            raise ValueError(f"Staging failed: {self.target}")
        return path


class CommitError(ValueError):
    """Report a failure during publication, chaining the original error.

    :ivar updated: Targets already published in order, possibly empty.
        They remain in place; reanalyze the files before retrying.
    """

    def __init__(self, error: Exception, updated: list[Path]):
        self.updated = updated
        paths = ", ".join(map(str, updated))
        super().__init__(
            f"{error}; already updated: {paths}" if paths else str(error)
        )


def commit_files(files: Sequence[Replacement]) -> list[Path]:
    """Stage changes, verify the entire batch, then publish in input order.

    Parent directories must exist. Each changed file is checked again just
    before linking a new target or atomically replacing an existing one.
    Checks do not lock out other writers. The batch has no rollback.

    :return: Published paths, excluding unchanged guards.
    :raises CommitError: On publication or subsequent cleanup failure.
    :raises ValueError: On duplicate paths or failed preflight checks.
    :raises OSError: On staging or preflight failure.
    """
    updated: list[Path] = []
    if len({f.target for f in files}) != len(files):
        raise ValueError("Duplicate output paths")
    try:
        with ExitStack() as stack:
            _publish(files, stack, updated)
    except OSError as error:
        if updated:
            raise CommitError(error, updated) from error
        raise
    return updated


def _publish(
    files: Sequence[Replacement], stack: ExitStack, updated: list[Path]
) -> None:
    staged = [
        (file, file.stage(stack))
        for file in files
        if file.data != file.original
    ]
    for file in files:
        file.verify()
    try:
        for file, path in staged:
            file.verify()
            if file.original is None:
                os.link(path, file.target)
            else:
                os.replace(path, file.target)
            updated.append(file.target)
    except (ValueError, OSError) as error:
        raise CommitError(error, updated) from error
