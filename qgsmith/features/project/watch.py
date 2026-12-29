# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from xml.etree.ElementTree import ParseError

from tomlkit.exceptions import TOMLKitError

from qgsmith.features.build.builder import BuildError
from qgsmith.features.build.output import BuildDirectory

from ._watch_inputs import WatchInputs
from .context import ProjectContext, ProjectLocator, ProjectNotFoundError
from .metadata import MetadataError

_BUILD_ERRORS = (
    BuildError,
    MetadataError,
    OSError,
    ParseError,
    ProjectNotFoundError,
    TOMLKitError,
    ValueError,
)
_CONFIG_ERRORS = (OSError, ProjectNotFoundError, TOMLKitError, ValueError)


@dataclass(frozen=True)
class WatchCycle:
    """Report one attempted build and the changes that triggered it."""

    changes: tuple[Path, ...]
    package: Path | None = None
    error: str | None = None


class ProjectWatch:
    """Run the shared build first and after each settled group of edits.

    Iterate until interrupted; build failures are reported as cycles so a
    corrected input can trigger recovery. No GUI process is owned here.
    The active diagnostic log is ignored by polling and rejected as an input.
    """

    def __init__(
        self,
        project: ProjectContext,
        output: Path | None = None,
        *,
        log_file: Path | None = None,
    ):
        self._root = project.root
        self._output = output
        self._log_file = log_file.resolve() if log_file is not None else None
        self._inputs = WatchInputs(project, output, self._log_file)

    def changes(self) -> Iterator[tuple[Path, ...]]:
        """Yield the initial trigger, then changes after 350 ms of quiet."""
        previous = self._inputs.snapshot()
        yield ()
        pending: set[Path] = set()
        deadline = 0.0
        while True:
            sleep(0.1)
            current = self._inputs.snapshot()
            delta = current.items() ^ previous.items()
            if delta:
                pending.update(path for path, _ in delta)
                deadline = monotonic() + 0.35
            elif pending and monotonic() >= deadline:
                yield tuple(sorted(pending))
                pending.clear()
            previous = current

    def build(self, changes: tuple[Path, ...]) -> WatchCycle:
        """Re-read project configuration, then publish the current payload."""
        try:
            project = ProjectLocator().at(self._root)
        except _CONFIG_ERRORS as error:
            path = self._root / "pyproject.toml"
            return WatchCycle(changes, error=f"{path}: {error}")
        try:
            _, root = BuildDirectory(project, self._output).build(
                check_inputs=self._check_log_input if self._log_file else None
            )
        except _BUILD_ERRORS as error:
            return WatchCycle(changes, error=str(error))
        return WatchCycle(changes, package=root / project.package_name)

    def _check_log_input(self, inputs: frozenset[Path]) -> None:
        if any(path.resolve() == self._log_file for path in inputs):
            raise BuildError(
                f"The active watch log is a build input: {self._log_file}. "
                "Remove it from the project inputs."
            )
