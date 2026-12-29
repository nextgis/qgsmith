# SPDX-License-Identifier: GPL-2.0-or-later

"""Editor-neutral Python configuration derived from a QGIS environment."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from hashlib import sha256
from shlex import quote
from stat import S_IMODE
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


@dataclass(frozen=True)
class PythonWrapper:
    """Describe a generated interpreter script and its permissions."""

    path: Path
    content: str
    mode: int | None = None

    def needs_write(self) -> bool:
        """Check whether the wrapper's bytes or permissions must change."""
        path = self.path
        if path.resolve() != path or (path.exists() and not path.is_file()):
            raise ValueError(f"Unsafe QGIS Python wrapper: {path}")
        expected = self.content.replace("\n", os.linesep).encode("utf-8")
        return (
            not path.is_file()
            or path.read_bytes() != expected
            or (
                self.mode is not None
                and S_IMODE(path.stat().st_mode) != self.mode
            )
        )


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
        configuration, wrapper = self.plan(environment)
        if wrapper is not None and wrapper.needs_write():
            self._writer.write_many(
                ((wrapper.path, wrapper.content),),
                modes=(
                    {wrapper.path: wrapper.mode}
                    if wrapper.mode is not None
                    else None
                ),
            )
        return configuration

    def plan(
        self, environment: QgisEnvironment
    ) -> tuple[PythonEditorConfiguration, PythonWrapper | None]:
        """Describe editor settings and a possible wrapper without writing."""
        command = environment.python_command
        wrapper = self._wrapper(command) if command.arguments else None
        return PythonEditorConfiguration(
            interpreter_path=str(
                wrapper.path if wrapper else command.executable
            ),
            extra_paths=(
                self._project.workspace_source_path,
                str(environment.standard_plugins_path.parent),
            ),
        ), wrapper

    def _wrapper(self, command: QgisCommand) -> PythonWrapper:
        command_key = sha256(
            "\0".join(command.invocation()).encode("utf-8")
        ).hexdigest()[:12]
        base = self._project.root / ".qgsmith" / f"python-{command_key}"
        if os.name == "nt":
            command_line = subprocess.list2cmdline(command.invocation())
            return PythonWrapper(
                base.with_suffix(".cmd"), f"@echo off\n{command_line} %*\n"
            )
        command_line = " ".join(quote(part) for part in command.invocation())
        return PythonWrapper(
            base.with_suffix(".sh"),
            f'#!/bin/sh\nexec {command_line} "$@"\n',
            0o755,
        )
