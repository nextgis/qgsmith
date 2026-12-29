# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections.abc import Callable, Iterator
from fnmatch import fnmatchcase
from glob import has_magic
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISDIR, S_ISREG

from qgsmith.features.project.artifact_receipt import (
    ArtifactReceipt,
    regular_file,
)
from qgsmith.features.project.build_state import BuildState
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import matches

EXCLUDED_DIRECTORIES = {".git", ".venv", "venv", "__pycache__", ".qgsmith"}


class AssetGlobs:
    """Expand build asset patterns without descending into links or outputs."""

    def __init__(
        self,
        project: ProjectContext,
        output: Path | None,
        *,
        ignored: Callable[[Path], bool] | None = None,
    ):
        self._project = project
        self._ignored = ignored
        self._exclusions = project.source_exclusions()
        build = project.output_directory("build", "build")
        states = {build, Path(os.path.abspath(output)) if output else build}
        self._packages = {root / project.name for root in states} - {
            project.source_root
        }
        directories = states | {project.root / "build", project.root / "dist"}
        try:
            directories.add(project.output_directory("package", "dist"))
        except ValueError:
            pass  # The build can run without valid packaging settings.
        self._directories = {
            path
            for path in directories
            if not project.source_root.is_relative_to(path)
        }
        state = BuildState(project.root, build, project.name)
        self._excluded_names = EXCLUDED_DIRECTORIES | {
            state.receipt.name,
            state.receipt.with_suffix(".lock").name,
            state.pending.name,
        }
        self._pending_prefix = f"{state.pending.name}."

    @staticmethod
    def base(pattern: Path) -> Path:
        """Return the prefix before the first component containing magic."""
        for index, part in enumerate(pattern.parts):
            if has_magic(part):
                return Path(*pattern.parts[:index])
        return pattern

    def files(self, pattern: Path) -> list[Path]:
        """Return regular file matches in stable order; allow no matches."""
        parts = pattern.parts
        pending = [(self._project.root, 0)]
        seen: set[tuple[Path, int]] = set()
        files = set()
        while pending:
            path, index = pending.pop()
            if (path, index) in seen:
                continue
            seen.add((path, index))
            if index == len(parts):
                if self._is_file(path):
                    files.add(path)
            elif self._is_directory(path):
                pending.extend(self._steps(path, parts[index], index))
        return sorted(files)

    def _steps(
        self, directory: Path, part: str, index: int
    ) -> Iterator[tuple[Path, int]]:
        if part == "**":
            yield directory, index + 1
            for path in directory.iterdir():
                if not path.name.startswith("."):
                    yield path, index
                    yield path, index + 1
        elif has_magic(part):
            for path in directory.iterdir():
                if path.name.startswith(".") and not part.startswith("."):
                    continue
                if fnmatchcase(path.name, part):
                    yield path, index + 1
        else:
            yield directory / part, index + 1

    def _mode(self, path: Path) -> int:
        if (
            path in self._directories
            or path in self._packages
            or path.name in self._excluded_names
            or path.name.startswith((self._pending_prefix, ".qgsmith+"))
            or (self._ignored is not None and self._ignored(path))
        ):
            return 0
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return 0
        if (
            getattr(info, "st_file_attributes", 0)
            & FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return 0
        if S_ISREG(info.st_mode) and info.st_nlink != 1:
            return 0
        return info.st_mode

    def _is_directory(self, path: Path) -> bool:
        return (
            S_ISDIR(self._mode(path))
            and not self._project.is_build_package(path)
            and not (path / "pyvenv.cfg").is_file()
        )

    def _is_file(self, path: Path) -> bool:
        return (
            S_ISREG(self._mode(path))
            and path.suffix != ".pyc"
            and not matches(
                path.relative_to(self._project.root).as_posix(),
                self._exclusions,
            )
            and not self._is_archive(path)
        )

    def _is_archive(self, path: Path) -> bool:
        if path.suffix != ".zip":
            return False
        root = self._project.root
        for state in (None, root / ".qgsmith" / "archives"):
            receipt = ArtifactReceipt(
                root, path.parent, self._project.name, state
            )
            try:
                data = regular_file(receipt.archive_receipt(path))
                records = receipt.read(data)
            except (ValueError, OSError):
                continue
            if records.keys() == {Path(path.name)}:
                return True
        return False
