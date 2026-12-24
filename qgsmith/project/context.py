"""Locate and describe a qgsmith project."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tomlkit import parse


class ProjectNotFoundError(RuntimeError):
    """Raised when no enclosing Python project can be found."""


@dataclass(frozen=True)
class ProjectContext:
    """The project root and the QGIS plugin source directory."""

    root: Path
    name: str
    source_root: Path
    project_settings: dict[str, Any] = field(default_factory=dict)
    qgsmith_settings: dict[str, Any] = field(default_factory=dict)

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
        source_root = self._source_root(directory, name)
        tool = data.get("tool")
        qgsmith = tool.get("qgsmith") if isinstance(tool, dict) else None
        return ProjectContext(
            root=directory,
            name=name,
            source_root=source_root,
            project_settings=dict(project),
            qgsmith_settings=dict(qgsmith)
            if isinstance(qgsmith, dict)
            else {},
        )

    @staticmethod
    def _source_root(project_root: Path, project_name: str) -> Path:
        for candidate in (
            project_root / "src" / project_name,
            project_root / project_name,
            project_root / "src",
        ):
            if candidate.is_dir():
                return candidate
        return project_root
