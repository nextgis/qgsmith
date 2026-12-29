# SPDX-License-Identifier: GPL-2.0-or-later

"""Prepare and write a QGIS plugin scaffold."""

import keyword
import os
import re
import shlex
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from tomlkit import string

from qgsmith.features.build.versions import plugin_version, qgis_bounds
from qgsmith.features.project.context import validate_package_name
from qgsmith.features.project.creation.templates import Templates
from qgsmith.features.project.metadata import MetadataError, single_line
from qgsmith.infrastructure.filesystem.text import (
    AtomicTextWriter,
    is_redirecting_entry,
)


class InitError(RuntimeError):
    """Raised when a plugin project cannot be initialized."""


class CreateInputError(InitError):
    """An invalid scaffold option, with its CLI argument or option name."""

    def __init__(self, hint: str, message: str):
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class CreateOptions:
    """Describe the scaffold and its initial project metadata."""

    name: str
    qgis_min_version: str = "3.40"
    qgis_max_version: str = "4.99"
    with_tests: bool = False
    layout: str = "src"
    progress: Callable[[str], None] | None = None
    template: str = "minimal"
    version: str = "0.1.0"
    display_name: str | None = None
    description: str | None = None
    about: str = "TODO: Describe the plugin's main features."
    author: str = "TODO"
    email: str = "todo@example.com"

    @property
    def metadata(self) -> dict[str, str]:
        """Return the resolved metadata, including name-derived defaults."""
        return {
            "version": self.version,
            "display-name": (
                self.name if self.display_name is None else self.display_name
            ),
            "description": (
                f"QGIS plugin {self.name}"
                if self.description is None
                else self.description
            ),
            "about": self.about,
            "author": self.author,
            "email": self.email,
            "requires-qgis": (
                f">={self.qgis_min_version},<={self.qgis_max_version}"
            ),
        }


@dataclass(frozen=True)
class CreationPlan:
    """Hold a rendered scaffold that passed read-only preflight."""

    root: Path
    package_name: str
    source: Path
    files: Mapping[Path, str] = field(repr=False)


class ProjectInitializer:
    """Create the minimal file set required by a QGIS plugin project.

    The scaffold intentionally omits ``metadata.txt``: QGIS needs it at
    load time, but qgsmith generates it later in ``install`` and ``pack``
    from ``[project]`` and ``[tool.qgsmith]``. This keeps the repository
    free of duplicated version and metadata fields.
    """

    def __init__(self, writer: AtomicTextWriter | None = None):
        self._writer = writer or AtomicTextWriter()

    def initialize(self, root: Path, options: CreateOptions) -> Path:
        """Create a scaffold directly using the supplied options."""
        return self.write(self.plan(root, options), progress=options.progress)

    def plan(self, root: Path, options: CreateOptions) -> CreationPlan:
        """Render all files and detect unsafe paths before any write."""
        package_name = self.source_package_name(options.name)
        if options.layout not in ("flat", "src", "root"):
            raise CreateInputError(
                "--layout", "Unknown layout; choose flat, src or root"
            )
        if options.template not in Templates.PLUGINS:
            raise CreateInputError("--template", "Choose a listed template")
        root = root.absolute()
        # Inspect the supplied path before resolving it, so an explicit
        # destination beneath a symlink cannot redirect writes elsewhere.
        unsafe = self._unsafe_directories({root, *root.parents})
        if unsafe:
            self._raise_conflicts(root, unsafe)
        root = Path(os.path.abspath(root))
        source = {
            "root": root,
            "flat": root / package_name,
            "src": root / "src" / package_name,
        }[options.layout]
        files = self._render_files(root, source, package_name, options)
        plan = CreationPlan(
            root, package_name, source, MappingProxyType(files)
        )
        self._verify(plan)
        return plan

    def write(
        self,
        plan: CreationPlan,
        *,
        progress: Callable[[str], None] | None = None,
    ) -> Path:
        """Write a confirmed plan after rechecking its target paths."""
        if progress is not None:
            for path in sorted(plan.files):
                progress(f"Write {path.relative_to(plan.root)}")
        self._verify(plan)
        with self._writer.confined(plan.root) as writer:
            with writer.lock(".qgsmith-create.lock"):
                self._verify(plan)
                writer.write_many(tuple(plan.files.items()))
        return plan.root

    def _verify(self, plan: CreationPlan) -> None:
        conflicts = self._conflicts(plan.root, plan.files)
        if conflicts:
            self._raise_conflicts(plan.root, conflicts)

    def _render_files(
        self,
        root: Path,
        source: Path,
        package_name: str,
        options: CreateOptions,
    ) -> dict[Path, str]:
        metadata = self._metadata(options)
        plugin = Templates.PLUGINS[options.template]
        # Encode the project ID reversibly in Processing's lowercase alphabet.
        provider_id = f"qgsmith_{options.name.encode('ascii').hex()}"
        package = source.relative_to(root).as_posix()
        import_root = (
            ".."
            if source == root
            else source.parent.relative_to(root).as_posix()
        )
        substitutions = {
            "project_name": options.name,
            "package_name": package_name,
            "provider_id": provider_id,
            "source_path_literal": repr(package),
            "source_files_literal": repr(("__init__.py", *plugin)),
            "requires_qgis_runtime": repr(options.template != "minimal"),
            "source": package,
            "qgis_min_version": options.qgis_min_version,
            "packages": f'["{package}"]',
            "pythonpath": f'["{import_root}"]',
            "display_name_literal": repr(metadata["display-name"]),
            "plugin_flags": (
                "has-processing-provider = true\n"
                if options.template == "processing"
                else ""
            ),
            **{
                key.replace("-", "_"): string(value).as_string()
                for key, value in metadata.items()
            },
        }
        files: dict[Path, str] = {
            root / "pyproject.toml": Templates.PYPROJECT.substitute(
                substitutions
            ),
            root / "README.md": Templates.README.substitute(substitutions),
            root / ".gitignore": Templates.GITIGNORE.substitute(substitutions),
            root / "LICENSE": Templates.LICENSE.substitute(substitutions),
            source / "__init__.py": Templates.PACKAGE_INIT.substitute(
                substitutions
            ),
        }
        files.update(
            {
                source / filename: template.substitute(substitutions)
                for filename, template in plugin.items()
            }
        )
        if options.with_tests:
            tests = root / "tests"
            files[tests / "__init__.py"] = Templates.TESTS_INIT.substitute(
                substitutions
            )
            files[tests / "test_plugin.py"] = Templates.TEST_PLUGIN.substitute(
                substitutions
            )
        return files

    @staticmethod
    def source_package_name(project_name: str) -> str:
        """Derive a valid Python package name from the project name."""
        try:
            validate_package_name(project_name)
        except ValueError as error:
            raise CreateInputError("NAME", str(error)) from error
        package_name = re.sub(r"[^a-zA-Z0-9_]", "_", project_name)
        if not package_name.isidentifier() or keyword.iskeyword(package_name):
            raise CreateInputError(
                "NAME",
                f"Cannot derive a Python package name from {project_name!r}",
            )
        if "." in project_name:
            raise CreateInputError(
                "NAME",
                f"QGIS cannot import a plugin directory with dots. "
                f"Use {package_name!r} instead.",
            )
        return package_name

    @staticmethod
    def _metadata(options: CreateOptions) -> dict[str, str]:
        metadata = options.metadata
        hint = "--qgis-min-version/--qgis-max-version"
        try:
            qgis_bounds(metadata["requires-qgis"])
            hint = "--version"
            plugin_version(metadata["version"])
            for key in ("display-name", "description", "author", "email"):
                hint = f"--{key}"
                metadata[key] = single_line(metadata[key], key)
            if not metadata["about"].strip():
                raise CreateInputError("--about", "Expected non-empty text")
        except MetadataError as error:
            raise CreateInputError(hint, str(error)) from error
        return metadata

    @staticmethod
    def _conflicts(root: Path, files: Mapping[Path, str]) -> dict[Path, str]:
        directories = {root, *root.parents}
        for path in files:
            directories.update(path.parents)
        conflicts = ProjectInitializer._unsafe_directories(directories)
        blocked = tuple(conflicts)
        for path in files:
            if any(path.is_relative_to(parent) for parent in blocked):
                continue
            try:
                original = path.lstat()
            except FileNotFoundError:
                continue
            conflicts[path] = ProjectInitializer._file_conflict(original)
        return conflicts

    @staticmethod
    def _file_conflict(info: os.stat_result) -> str:
        if is_redirecting_entry(info) or not stat.S_ISREG(info.st_mode):
            return "unsafe scaffold file"
        return "already exists"

    @staticmethod
    def _unsafe_directories(directories: set[Path]) -> dict[Path, str]:
        conflicts = {}
        for directory in sorted(
            directories, key=lambda path: (len(path.parts), path)
        ):
            if any(directory.is_relative_to(parent) for parent in conflicts):
                continue
            try:
                info = directory.lstat()
            except FileNotFoundError:
                continue
            if is_redirecting_entry(info) or not stat.S_ISDIR(info.st_mode):
                conflicts[directory] = "unsafe scaffold directory"
        return conflicts

    @staticmethod
    def _raise_conflicts(root: Path, conflicts: dict[Path, str]) -> None:
        details = "\n".join(
            f"  {path}: {reason}" for path, reason in conflicts.items()
        )
        if conflicts.get(root / "pyproject.toml") == "already exists":
            setup = f"qgsmith --project {shlex.quote(str(root))} project setup"
            action = f"To configure this project, run: {setup}"
        else:
            action = "Choose a destination without conflicting paths."
        raise InitError(f"Scaffold conflicts:\n{details}\n{action}")
