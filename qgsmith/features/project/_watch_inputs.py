# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from stat import S_IFDIR, S_IFMT

from tomlkit.exceptions import TOMLKitError

from qgsmith.features.build._asset_globs import AssetGlobs
from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.forms.compiler import form_targets, runtime_directory
from qgsmith.features.i18n.config import project_config
from qgsmith.features.i18n.setup import FILES, RECEIPT
from qgsmith.features.resources.compiler import qrc_watch_paths

from .build_state import BuildState
from .context import ProjectContext, ProjectLocator, ProjectNotFoundError
from .paths import matches, relative_path

_IGNORED_DIRECTORIES = {".git", ".venv", "venv", "__pycache__", ".qgsmith"}
_SOURCE_SUFFIXES = {".py", ".ui"}
_CONFIG_ERRORS = (ValueError, OSError, TOMLKitError, ProjectNotFoundError)


@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    mode: int
    size: int
    modified: int
    changed: int

    @classmethod
    def at(cls, path: Path) -> "FileStamp | None":
        try:
            info = path.stat()
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return None
        mode = S_IFMT(info.st_mode)
        # Children have their own stamps. Only track the directory identity.
        if mode == S_IFDIR:
            return cls(info.st_dev, info.st_ino, mode, 0, 0, 0)
        return cls(
            info.st_dev,
            info.st_ino,
            mode,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )


class WatchInputs:
    """Poll source and declared dependencies, including missing inputs.

    Do not run generators or require successful input validation to observe
    repairs. Keep the last readable configuration while TOML is being edited.
    """

    def __init__(
        self,
        project: ProjectContext,
        output: Path | None,
        log_file: Path | None,
    ):
        self._project = project
        self._config = project.root / "pyproject.toml"
        self._config_stamp = FileStamp.at(self._config)
        self._output = output
        self._log_file = log_file
        self._publication_states: set[BuildState] = set()
        self._remember_outputs()

    def snapshot(self) -> dict[Path, FileStamp | None]:
        config_stamp = FileStamp.at(self._config)
        if self._config_stamp != config_stamp or self._uses_discovery():
            self._refresh(config_stamp)
        declared = {
            Path(os.path.abspath(path)) for path in self._declared_paths()
        }
        recognized = {
            parent
            for path in declared
            for parent in path.parents
            if parent.name == self._project.name
        }
        previous_builds = {
            path for path in recognized if self._project.is_build_package(path)
        }
        return {
            path: FileStamp.at(path)
            for path in {
                self._config,
                *self._source_paths(),
                *declared,
                *self._entrypoints(),
            }
            if not self._is_build_output(path)
            and not self._is_log_file(path)
            and not any(
                path.is_relative_to(build) for build in previous_builds
            )
        }

    def _uses_discovery(self) -> bool:
        build = self._project.qgsmith_settings.get("build", {})
        return isinstance(build, dict) and "source" not in build

    def _entrypoints(self) -> Iterator[Path]:
        project = self._project
        yield project.source_root / "__init__.py"
        if self._uses_discovery():
            name = project.name
            names = {name, name.replace("-", "_").replace(".", "_")}
            parents = (project.root, project.root / "src")
            yield from (parent / "__init__.py" for parent in parents)
            yield from (
                parent / name / "__init__.py"
                for parent in parents
                for name in names
                if Path(name).name == name and name not in {".", ".."}
            )

    def _refresh(self, stamp: FileStamp | None) -> None:
        self._config_stamp = stamp
        try:
            self._project = ProjectLocator().at(self._project.root)
        except _CONFIG_ERRORS:
            # Build reports the configuration error after the debounce.
            pass
        else:
            self._remember_outputs()

    def _source_paths(self) -> Iterator[Path]:
        project = self._project
        try:
            exclusions = project.source_exclusions()
        except ValueError:
            exclusions = []
        for folder, directories, filenames in os.walk(project.source_root):
            directory = Path(folder)
            if "pyvenv.cfg" in filenames:
                directories.clear()
                continue
            directories[:] = [
                name
                for name in directories
                if self._source_directory(directory / name)
            ]
            yield from self._source_files(directory, filenames, exclusions)

    def _source_directory(self, path: Path) -> bool:
        return (
            path.name not in _IGNORED_DIRECTORIES
            and not self._is_build_output(path)
            and not self._project.is_build_package(path)
        )

    def _source_files(
        self, directory: Path, names: list[str], exclusions: list[str]
    ) -> Iterator[Path]:
        for name in names:
            path = directory / name
            if path.suffix not in _SOURCE_SUFFIXES and name != RECEIPT:
                continue
            if not matches(
                path.relative_to(self._project.root).as_posix(), exclusions
            ):
                yield path

    def _declared_paths(self) -> Iterator[Path]:
        yield from self._asset_paths()
        yield from self._form_paths()
        yield from self._resource_paths()
        yield from self._catalog_paths()

    def _form_paths(self) -> Iterator[Path]:
        project = self._project
        try:
            compiled = {
                form
                for target, form in form_targets(
                    project, self._output, warn=False
                )
                if target.suffix == ".py"
            }
        except (ValueError, OSError):
            compiled = set()  # Build reports invalid settings.
        for path in self._patterns(project.qgsmith_settings.get("forms")):
            yield path
            if path in compiled:
                yield from self._form_dependencies(path)

    def _asset_paths(self) -> Iterator[Path]:
        project = self._project
        build = project.qgsmith_settings.get("build", {})
        files = build.get("files", []) if isinstance(build, dict) else []
        yield from self._build_files(files)
        for key in ("readme", "license"):
            value = project.project_settings.get(key)
            if isinstance(value, dict):
                yield from self._literal(value.get("file"))
            elif key == "readme":
                yield from self._literal(value)
        yield from self._metadata_paths()
        yield from self._literal(project.qgsmith_settings.get("icon"))

    def _build_files(self, files: object) -> Iterator[Path]:
        if not isinstance(files, list):
            return
        try:
            globs = AssetGlobs(
                self._project, self._output, ignored=self._is_build_output
            )
        except ValueError:
            globs = None  # Literal inputs are still useful for recovery.
        for entry in files:
            if not isinstance(entry, dict):
                continue
            try:
                yield from self._build_file_paths(entry.get("source"), globs)
            except (ValueError, OSError):
                pass  # Keep watching the other inputs when a pattern fails.

    def _build_file_paths(
        self, value: object, globs: AssetGlobs | None
    ) -> Iterator[Path]:
        source = relative_path(value, "build.files.source")
        if not source.parts:
            return
        if AssetGlobs.base(source) == source:
            yield self._project.root / source
        elif globs is not None:
            yield from globs.files(source)

    def _metadata_paths(self) -> Iterator[Path]:
        settings = self._project.qgsmith_settings
        locales = settings.get("locales", {})
        groups = locales.values() if isinstance(locales, dict) else ()
        for group in (settings, *groups):
            if isinstance(group, dict):
                for key in ("about", "changelog"):
                    value = group.get(key)
                    if isinstance(value, dict):
                        yield from self._literal(value.get("file"))

    def _resource_paths(self) -> Iterator[Path]:
        resources = self._project.qgsmith_settings.get("resources")
        for path in self._patterns(resources):
            yield path
            if path.suffix == ".qrc" and path.is_file():
                yield from self._qrc_paths(path)
        entries = (
            resources.get("collections")
            if isinstance(resources, dict)
            else None
        )
        if isinstance(entries, list):
            for entry in entries:
                yield from self._patterns(entry)
                if isinstance(entry, dict):
                    yield from self._literal(entry.get("base"))

    @staticmethod
    def _qrc_paths(path: Path) -> Iterator[Path]:
        try:
            yield from qrc_watch_paths(path)
        except (ValueError, OSError):
            pass  # The build reports invalid QRCs; keep watching the XML.

    def _form_dependencies(self, path: Path) -> Iterator[Path]:
        try:
            yield from PluginBuilder.form_references(path)
        except (ValueError, OSError):
            pass
        try:
            directory, _ = runtime_directory(self._project, path)
        except ValueError:
            return
        yield from (directory / name for name in (*FILES, RECEIPT))

    def _catalog_paths(self) -> Iterator[Path]:
        try:
            config = project_config(self._project)
        except ValueError:
            return
        for domain in config.domains.values():
            for pattern, _ in domain.patterns:
                yield from self._glob(pattern)

    def _literal(self, value: object) -> Iterator[Path]:
        try:
            relative = relative_path(value, "watch input")
        except ValueError:
            return
        if relative.parts:
            yield self._project.root / relative

    def _patterns(self, settings: object) -> Iterator[Path]:
        files = settings.get("files") if isinstance(settings, dict) else None
        if isinstance(files, list):
            for pattern in files:
                yield from self._glob(pattern)

    def _glob(self, pattern: object) -> Iterator[Path]:
        try:
            relative = relative_path(pattern, "watch pattern")
            if relative.parts:
                yield from self._project.root.glob(relative.as_posix())
        except ValueError:
            # Some pathlib versions reject non-component ** patterns.
            # Leave diagnostics to the build and continue watching TOML.
            pass

    def _is_log_file(self, path: Path) -> bool:
        return self._log_file is not None and path.resolve() == self._log_file

    def _remember_outputs(self) -> None:
        project = self._project
        try:
            root = project.output_directory("build", "build")
            package = project.package_name
        except ValueError:
            return
        for directory in {root, self._output or root}:
            self._publication_states.add(
                BuildState(project.root, directory, package)
            )

    def _is_build_output(self, path: Path) -> bool:
        return any(
            self._publication_path(path, state)
            for state in self._publication_states
        )

    def _publication_path(self, path: Path, state: BuildState) -> bool:
        if not path.is_relative_to(state.root) or path == state.root:
            return False
        head = path.relative_to(state.root).parts[0]
        if head == state.package:
            return state.root / head != self._project.source_root
        return head in {
            state.receipt.name,
            state.receipt.with_suffix(".lock").name,
            state.pending.name,
        } or head.startswith(f"{state.pending.name}.")
