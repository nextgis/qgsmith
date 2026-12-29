# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
from subprocess import CompletedProcess
from typing import cast

import pytest

from qgsmith.features.tools.pre_commit import (
    PreCommitHookInstaller,
    PreCommitInstallationError,
)


def test_pre_commit_installer_runs_install_in_project(tmp_path: Path) -> None:
    captured_command: list[str] | None = None
    captured_directory: Path | None = None

    def run(command: list[str], **kwargs: object) -> CompletedProcess[str]:
        nonlocal captured_command, captured_directory
        captured_command = command
        captured_directory = cast(Path, kwargs["cwd"])
        return CompletedProcess(command, 0, "", "")

    installer = PreCommitHookInstaller(
        tmp_path, which=lambda executable: "/tools/pre-commit", run=run
    )

    installer.install()

    assert captured_command == ["/tools/pre-commit", "install"]
    assert captured_directory == tmp_path


def test_pre_commit_installer_requires_executable(tmp_path: Path) -> None:
    installer = PreCommitHookInstaller(tmp_path, which=lambda executable: None)

    with pytest.raises(PreCommitInstallationError, match="not available"):
        installer.install()
