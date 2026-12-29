# SPDX-License-Identifier: GPL-2.0-or-later

"""Generate only qgsmith-owned VS Code configuration values."""

from __future__ import annotations

import os
from collections.abc import Iterator
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter
from qgsmith.infrastructure.jsonc import JsoncDocument

from .editor import (
    PythonEditorConfiguration,
    PythonWrapper,
    QgisPythonEditorConfigurationFactory,
)

if TYPE_CHECKING:
    from qgsmith.features.project.context import ProjectContext
    from qgsmith.features.qgis.models import QgisEnvironment

ATTACH_CONFIGURATION_NAME = "qgsmith: Attach QGIS"
MANAGED_EXTRA_PATHS_KEY = "qgsmith.managedPythonAnalysisPaths"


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
        self,
        python_configuration: PythonEditorConfiguration,
        wrapper: PythonWrapper | None = None,
    ) -> tuple[Path, Path]:
        """Apply managed settings and an optional wrapper as one group."""
        changes = self.changes(python_configuration)
        modes: dict[Path, int] = {}
        if wrapper is not None and wrapper.needs_write():
            changes += ((wrapper.path, wrapper.content),)
            if wrapper.mode is not None:
                modes[wrapper.path] = wrapper.mode
        self._writer.write_many(changes, modes=modes)
        return self._settings.path, self._launch.path

    def configure(
        self,
        factory: QgisPythonEditorConfigurationFactory,
        environment: QgisEnvironment,
    ) -> tuple[Path, Path]:
        """Configure VS Code and roll back file updates if a write fails."""
        configuration, wrapper = factory.plan(environment)
        return self.update(configuration, wrapper)

    def changes(
        self, python_configuration: PythonEditorConfiguration
    ) -> tuple[tuple[Path, str], ...]:
        """Return only files that would change, preserving equivalent JSONC."""
        return tuple(self._documents(python_configuration))

    def _documents(
        self, configuration: PythonEditorConfiguration
    ) -> Iterator[tuple[Path, str]]:
        documents = (
            (
                self._settings,
                partial(
                    self._update_settings, python_configuration=configuration
                ),
            ),
            (self._launch, self._update_launch),
        )
        for document, update in documents:
            if document.path.resolve() != document.path:
                raise ValueError(
                    f"Unsafe VS Code configuration: {document.path}"
                )
            original = document.read()
            desired = deepcopy(original)
            update(desired)
            if original != desired:
                yield document.path, document.render(desired)

    def configured(self) -> bool:
        """Validate the managed JSONC settings and the QGIS attach entry."""
        settings, launch = self._settings.read(), self._launch.read()
        interpreter = settings.get("python.defaultInterpreterPath")
        if (
            not isinstance(interpreter, str)
            or not interpreter
            or not Path(interpreter).is_file()
        ):
            return False
        if os.name != "nt" and not os.access(interpreter, os.X_OK):
            return False
        managed = settings.get(MANAGED_EXTRA_PATHS_KEY, [])
        if not isinstance(managed, list) or not all(
            isinstance(path, str) for path in managed
        ):
            raise ValueError(
                f"Invalid {MANAGED_EXTRA_PATHS_KEY} in settings.json"
            )
        copied_settings, copied_launch = dict(settings), dict(launch)
        if isinstance(launch.get("configurations"), list):
            copied_launch["configurations"] = list(launch["configurations"])
        self._update_settings(
            copied_settings,
            PythonEditorConfiguration(
                interpreter,
                tuple(managed),
            ),
        )
        self._update_launch(copied_launch)
        return (
            self._project.workspace_source_path in managed
            and copied_settings == settings
            and copied_launch == launch
        )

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
