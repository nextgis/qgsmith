"""Generate only qgsmith-owned VS Code configuration values."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter
from qgsmith.infrastructure.jsonc import JsoncDocument

from .editor import PythonEditorConfiguration

if TYPE_CHECKING:
    from qgsmith.features.project.context import ProjectContext

ATTACH_CONFIGURATION_NAME = "qgsmith: Attach QGIS"
MANAGED_EXTRA_PATHS_KEY = "qgsmith.managedPythonAnalysisPaths"


class QgisEnvironmentSelector:
    """Select one cached runtime through an explicit or interactive choice."""

    def __init__(
        self,
        environments: tuple[QgisEnvironment, ...],
        isatty: Callable[[], bool] | None = None,
        prompt: Callable[[str], str] | None = None,
    ):
        self._environments = environments
        self._isatty = isatty or sys.stdin.isatty
        self._prompt = prompt or input

    def select(self, selection: str | None = None) -> QgisEnvironment:
        """Select one environment, prompting only with an available TTY."""
        if not self._environments:
            raise RuntimeError(
                "No validated QGIS environments found; "
                "run `qgsmith qgis detect` first"
            )
        if selection is not None:
            return self._select_explicit(selection)
        if len(self._environments) == 1:
            return self._environments[0]
        if not self._isatty():
            raise RuntimeError(
                "Multiple QGIS environments found; pass --environment "
                "with its 1-based number"
            )
        choices = "\n".join(
            f"{index}: {environment.version} "
            f"({environment.command.executable})"
            for index, environment in enumerate(self._environments, start=1)
        )
        try:
            return self._select_explicit(
                self._prompt(
                    f"Select a QGIS environment:\n{choices}\nNumber: "
                )
            )
        except EOFError as error:
            raise RuntimeError(
                "Could not select a QGIS environment"
            ) from error

    def _select_explicit(self, selection: str) -> QgisEnvironment:
        if selection.isdecimal():
            index = int(selection) - 1
            if 0 <= index < len(self._environments):
                return self._environments[index]
        selection_path = self._normalize_path(selection)
        for environment in self._environments:
            if selection_path == self._normalize_path(
                str(environment.command.executable)
            ):
                return environment
        raise RuntimeError(f"No cached QGIS environment matches '{selection}'")

    @staticmethod
    def _normalize_path(value: str) -> str:
        """Compare paths regardless of separator and case on Windows."""
        try:
            return str(Path(value).resolve())
        except OSError:
            return value


class VscodeConfigurator:
    """Own qgsmith's managed VS Code settings and launch entry."""

    def __init__(
        self, project: ProjectContext, writer: AtomicTextWriter | None = None
    ):
        self._project = project
        self._writer = writer or AtomicTextWriter()
        vscode_directory = project.root / ".vscode"
        self._settings = JsoncDocument(
            vscode_directory / "settings.json", self._writer
        )
        self._launch = JsoncDocument(
            vscode_directory / "launch.json", self._writer
        )

    def update(
        self, python_configuration: PythonEditorConfiguration
    ) -> tuple[Path, Path]:
        """Update qgsmith-managed settings and launch configuration."""
        settings = self._settings.read()
        launch = self._launch.read()
        self._update_settings(settings, python_configuration)
        self._update_launch(launch)
        settings_content = self._settings.render(settings)
        launch_content = self._launch.render(launch)
        self._writer.write_many(
            (
                (self._settings.path, settings_content),
                (self._launch.path, launch_content),
            )
        )
        return self._settings.path, self._launch.path

    def _update_settings(
        self,
        settings: dict[str, object],
        python_configuration: PythonEditorConfiguration,
    ) -> None:
        existing_paths = settings.get("python.analysis.extraPaths", [])
        if not isinstance(existing_paths, list) or not all(
            isinstance(item, str) for item in existing_paths
        ):
            raise ValueError(
                "The 'python.analysis.extraPaths' value in settings.json "
                "must be a list of strings"
            )
        managed_paths = settings.get(MANAGED_EXTRA_PATHS_KEY, [])
        if not isinstance(managed_paths, list) or not all(
            isinstance(item, str) for item in managed_paths
        ):
            raise ValueError(
                f"The '{MANAGED_EXTRA_PATHS_KEY}' value in settings.json "
                "must be a list of strings"
            )
        user_paths = [
            path for path in existing_paths if path not in managed_paths
        ]
        settings["python.defaultInterpreterPath"] = (
            python_configuration.interpreter_path
        )
        settings["python.analysis.extraPaths"] = list(
            dict.fromkeys([*user_paths, *python_configuration.extra_paths])
        )
        settings[MANAGED_EXTRA_PATHS_KEY] = list(
            python_configuration.extra_paths
        )

    @staticmethod
    def _update_launch(launch: dict[str, object]) -> None:
        configurations = launch.get("configurations")
        if configurations is None:
            configurations = []
            launch["configurations"] = configurations
        if not isinstance(configurations, list):
            raise ValueError(
                "The 'configurations' value in launch.json must be a list"
            )
        qgsmith_configuration: dict[str, object] = {
            "name": ATTACH_CONFIGURATION_NAME,
            "type": "debugpy",
            "request": "attach",
            "connect": {"host": "localhost", "port": 5678},
        }
        existing_index = next(
            (
                index
                for index, configuration in enumerate(configurations)
                if isinstance(configuration, dict)
                and configuration.get("name") == ATTACH_CONFIGURATION_NAME
            ),
            None,
        )
        if existing_index is None:
            configurations.append(qgsmith_configuration)
        else:
            configurations[existing_index] = qgsmith_configuration
