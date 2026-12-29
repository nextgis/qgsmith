# SPDX-License-Identifier: GPL-2.0-or-later

import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from qgsmith.infrastructure.filesystem.atomic import Replacement, commit_files
from qgsmith.infrastructure.filesystem.locking import file_lock

from .artifact_receipt import regular_file
from .paths import relative_path


class EditableTargets:
    """Keep project-local link targets protected independently of profiles.

    Pins are monotonic: failed or removed installations may leave a pin.
    Clean never follows the installation destination to decide whether to
    drop one. Serialize publication and clean with the same project lock.
    """

    def __init__(self, project: Path):
        self._project = project
        self._state = project / ".qgsmith" / "editable-targets.json"
        self._lock = self._state.with_suffix(".lock")

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Exclude clean during link publication and target revalidation."""
        self._check_path()
        self._state.parent.mkdir(exist_ok=True)
        try:
            regular_file(self._lock)
        except FileNotFoundError:
            pass
        with file_lock(self._lock):
            yield

    def read(self) -> set[Path]:
        """Return protected paths; invalid state cannot authorize deletion."""
        _, targets = self._read()
        local = {self._project / path for path in targets}
        return local | {path.resolve() for path in local}

    def pin(self, sources: Iterable[Path]) -> None:
        """Revalidate and protect link targets before publishing an install.

        Hold the project lock. If clean removed a source since the build,
        strict resolution fails before any staged links are published.
        """
        original, targets = self._read()
        paths = set(sources)
        paths.update(path.resolve(strict=True) for path in tuple(paths))
        added = {
            path.relative_to(self._project)
            for path in paths
            if path.is_relative_to(self._project)
        }
        if added <= targets:
            return
        data = {
            "version": 1,
            "targets": sorted(p.as_posix() for p in targets | added),
        }
        contents = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        commit_files([Replacement(self._state, original, contents)])

    def _check_path(self) -> None:
        if self._state.resolve() != self._state:
            raise ValueError(f"Unsafe editable targets state: {self._state}")

    def _read(self) -> tuple[bytes | None, set[Path]]:
        self._check_path()
        try:
            contents = regular_file(self._state)
        except FileNotFoundError:
            return None, set()
        record = json.loads(contents)
        if (
            not isinstance(record, dict)
            or record.get("version") != 1
            or not isinstance(record.get("targets"), list)
        ):
            raise ValueError(f"Invalid editable targets state: {self._state}")
        targets = {
            relative_path(item, "editable target")
            for item in record["targets"]
        }
        if Path() in targets:
            raise ValueError(f"Invalid editable targets state: {self._state}")
        return contents, targets
