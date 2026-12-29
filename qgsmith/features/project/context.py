# SPDX-License-Identifier: GPL-2.0-or-later

"""Locate and describe a qgsmith project."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tomlkit import parse

from .build_state import BuildState
from .paths import output_path, relative_path


class ProjectNotFoundError(RuntimeError):
    """Raised when no enclosing Python project can be found."""


def validate_package_name(name: str) -> str:
    """Validate the single portable directory name used by plugin outputs."""
    reason = f"Invalid plugin package name: {name!r}"
    try:
        path = output_path(name, "project.name")
    except ValueError as error:
        raise ValueError(reason) from error
    if (
        not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name)
        or path.name != name
    ):
        raise ValueError(reason)
    return name


@dataclass(frozen=True)
class ProjectContext:
    """The project root and the QGIS plugin source directory."""

    root: Path
    name: str
    source_root: Path
    project_settings: dict[str, Any] = field(default_factory=dict)
    qgsmith_settings: dict[str, Any] = field(default_factory=dict)
    has_qgsmith_table: bool = False

    @property
    def package_name(self) -> str:
        """Return the validated plugin directory name for filesystem use."""
        return validate_package_name(self.name)

    def settings(self, section: str) -> dict[str, Any]:
        """Return a qgsmith settings table, validating its type."""
        table = self.qgsmith_settings.get(section, {})
        if not isinstance(table, dict):
            raise ValueError(f"tool.qgsmith.{section} must be a table")
        return table

    def output_directory(self, section: str, default: str) -> Path:
        """Resolve a configured output directory from the project root."""
        path = output_path(
            self.settings(section).get("output", default), f"{section}.output"
        )
        return self.root / path

    def source_exclusions(self) -> list[str]:
        """Return the project-wide exclusion patterns for source discovery."""
        patterns = self.qgsmith_settings.get("exclude-files", [])
        if not isinstance(patterns, list):
            raise ValueError("exclude-files must be a list of relative paths")
        for pattern in patterns:
            relative_path(pattern, "exclude-files")
        return patterns

    def build_receipt(self, directory: Path) -> Path:
        """Return the receipt beside the built package."""
        return BuildState(self.root, directory, self.package_name).receipt

    def is_build_package(self, directory: Path) -> bool:
        """Recognize an earlier output of this project during source scans."""
        return directory != self.source_root and _is_build_package(
            self.root, self.name, directory
        )

    def is_in_build_output(self, path: Path) -> bool:
        """Return whether a file lies under a current or earlier build."""
        current = self.output_directory("build", "build") / self.name
        return any(
            parent != self.source_root
            and (parent == current or self.is_build_package(parent))
            for candidate in {path, path.resolve()}
            for parent in (candidate, *candidate.parents)
            if parent.is_relative_to(self.root)
        )

    @property
    def workspace_source_path(self) -> str:
        if (
            self.source_root == self.root
            and (self.root / "__init__.py").is_file()
        ):
            return "${workspaceFolder}/.."
        if self.source_root.is_relative_to(self.root / "src"):
            return "${workspaceFolder}/src"
        return "${workspaceFolder}"


class ProjectLocator:
    """Locate qgsmith project contexts from a working path."""

    def at(self, directory: Path) -> ProjectContext:
        """Load exactly this project directory, without searching parents."""
        directory = directory.resolve()
        context = self._context_at(directory)
        if context is None:
            raise ProjectNotFoundError(f"No pyproject.toml in {directory}")
        return context

    def discover(self, start_path: Path | None = None) -> ProjectContext:
        """Find the closest parent containing a valid ``pyproject.toml``."""
        current_path = (start_path or Path.cwd()).resolve()
        if current_path.is_file():
            current_path = current_path.parent

        for directory in (current_path, *current_path.parents):
            context = self._context_at(directory)
            if context is not None:
                return context

        raise ProjectNotFoundError(
            "No pyproject.toml found in the current directory or its parents"
        )

    def _context_at(self, directory: Path) -> ProjectContext | None:
        pyproject_path = directory / "pyproject.toml"
        if not pyproject_path.is_file():
            return None
        data = parse(pyproject_path.read_text(encoding="utf-8"))
        project = data.get("project")
        if not isinstance(project, dict) or not isinstance(
            project.get("name"), str
        ):
            raise ProjectNotFoundError(
                f"{pyproject_path} has no [project].name"
            )
        name = project["name"]
        tool = data.get("tool")
        qgsmith = tool.get("qgsmith") if isinstance(tool, dict) else None
        settings = dict(qgsmith) if isinstance(qgsmith, dict) else {}
        source_root = self._source_root(directory, name, settings)
        return ProjectContext(
            root=directory,
            name=name,
            source_root=source_root,
            project_settings=dict(project),
            qgsmith_settings=settings,
            has_qgsmith_table=isinstance(qgsmith, dict),
        )

    @staticmethod
    def _source_root(root: Path, name: str, settings: dict) -> Path:
        build = settings.get("build", {})
        if not isinstance(build, dict):
            raise ValueError("tool.qgsmith.build must be a table")
        if "source" in build:
            source = root / relative_path(build["source"], "build.source")
            if source.resolve() != source or (
                source.exists() and not source.is_dir()
            ):
                raise ValueError(f"Invalid build.source directory: {source}")
            return source

        package = re.sub(r"[-.]", "_", name)
        candidates = [
            parent / candidate
            for parent in (root, root / "src")
            for candidate in dict.fromkeys((package, name))
            if candidate
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", candidate)
        ]
        matches = [
            path
            for path in dict.fromkeys((*candidates, root / "src", root))
            if path.resolve() == path
            and (path / "__init__.py").is_file()
            and not _is_build_package(root, name, path)
        ]
        if len(matches) > 1:
            choices = ", ".join(
                str(path.relative_to(root)) for path in matches
            )
            raise ValueError(
                f"Multiple Python packages: {choices}; set build.source"
            )
        if matches:
            return matches[0]
        # Configuration commands also work before plugin files exist.
        for candidate in (*reversed(candidates), root / "src"):
            if candidate.is_dir() and not _is_build_package(
                root, name, candidate
            ):
                return candidate
        return root


def _is_build_package(root: Path, name: str, directory: Path) -> bool:
    return (
        directory != root
        and directory.name == name
        and BuildState(root, directory.parent, name).recognized()
    )
