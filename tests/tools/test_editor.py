# SPDX-License-Identifier: GPL-2.0-or-later

import os
from pathlib import Path

import pytest

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.tools.editor import (
    QgisPythonEditorConfigurationFactory,
)


def _sandbox_environment() -> QgisEnvironment:
    return QgisEnvironment(
        command=QgisCommand(Path("/qgis/bin/qgis")),
        prefix=Path("/qgis"),
        standard_plugins_path=Path("/qgis/python/plugins"),
        version="3.40",
        python_command=QgisCommand(
            Path("/usr/bin/flatpak"),
            ("run", "--command=python3", "org.qgis.qgis"),
        ),
        python_version="3.12",
        qt_version="5.15",
        source="Flatpak",
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX wrapper only")
def test_posix_wrapper_is_executable_shell_script(tmp_path: Path) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")

    configuration = QgisPythonEditorConfigurationFactory(project).create(
        _sandbox_environment()
    )
    wrapper = Path(configuration.interpreter_path)

    assert wrapper.suffix == ".sh"
    assert wrapper.stat().st_mode & 0o111
    assert wrapper.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    before = wrapper.stat()
    QgisPythonEditorConfigurationFactory(project).create(
        _sandbox_environment()
    )
    after = wrapper.stat()
    assert (after.st_ino, after.st_mtime_ns) == (
        before.st_ino,
        before.st_mtime_ns,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows wrapper only")
def test_windows_wrapper_is_cmd_script(tmp_path: Path) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")

    configuration = QgisPythonEditorConfigurationFactory(project).create(
        _sandbox_environment()
    )
    wrapper = Path(configuration.interpreter_path)

    assert wrapper.suffix == ".cmd"
    assert "@echo off" in wrapper.read_text(encoding="utf-8")
