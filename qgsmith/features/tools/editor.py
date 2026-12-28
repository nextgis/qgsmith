"""Editor-neutral Python configuration derived from a QGIS environment."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from shlex import quote
from typing import TYPE_CHECKING

from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter

if TYPE_CHECKING:
    from pathlib import Path

    from qgsmith.features.project.context import ProjectContext


@dataclass(frozen=True)
class PythonEditorConfiguration:
    """Python interpreter and analysis paths shared by editor integrations."""

    interpreter_path: str
    extra_paths: tuple[str, ...]


class QgisPythonEditorConfigurationFactory:
    """Build editor-neutral Python configuration for a QGIS runtime."""

    def __init__(
        self, project: ProjectContext, writer: AtomicTextWriter | None = None
    ):
        self._project = project
        self._writer = writer or AtomicTextWriter()

    def create(
        self, environment: QgisEnvironment
    ) -> PythonEditorConfiguration:
        """Create Python settings usable by any supported editor adapter."""
        return PythonEditorConfiguration(
            interpreter_path=self._interpreter_path(
                environment.python_command
            ),
            extra_paths=(
                self._project.workspace_source_path,
                str(environment.standard_plugins_path.parent),
            ),
        )

    def _interpreter_path(self, command: QgisCommand) -> str:
        if not command.arguments:
            return str(command.executable)
        command_key = sha256(
            "\0".join(command.invocation()).encode("utf-8")
        ).hexdigest()[:12]
        if os.name == "nt":
            wrapper_path = (
                self._project.root / ".qgsmith" / f"python-{command_key}.cmd"
            )
            command_line = subprocess.list2cmdline(command.invocation())
            self._write_wrapper(
                wrapper_path, f"@echo off\n{command_line} %*\n"
            )
            return str(wrapper_path)

        wrapper_path = (
            self._project.root / ".qgsmith" / f"python-{command_key}.sh"
        )
        command_line = " ".join(quote(part) for part in command.invocation())
        self._write_wrapper(
            wrapper_path, f'#!/bin/sh\nexec {command_line} "$@"\n'
        )
        if wrapper_path.stat().st_mode & 0o777 != 0o755:
            wrapper_path.chmod(0o755)
        return str(wrapper_path)

    def _write_wrapper(self, path: Path, content: str) -> None:
        expected = content.replace("\n", os.linesep).encode("utf-8")
        if (
            path.is_symlink()
            or not path.is_file()
            or path.read_bytes() != expected
        ):
            self._writer.write(path, content)
