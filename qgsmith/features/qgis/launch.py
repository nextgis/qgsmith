# SPDX-License-Identifier: GPL-2.0-or-later

import os
import platform
import subprocess
from collections.abc import Sequence
from pathlib import Path

from ._environment import runtime_environment
from .models import QgisCommand, QgisEnvironment, QgisEnvironmentType


class QgisLauncher:
    """Start children of a resolved QGIS runtime with a private environment."""

    def __init__(self, environment: QgisEnvironment, cwd: Path):
        self._environment = environment
        self._cwd = cwd

    def start_desktop(
        self,
        profile: Path,
        *,
        project: Path | None = None,
        no_plugins: bool = False,
        no_splash: bool = False,
        arguments: Sequence[str] = (),
        detached: bool = True,
    ) -> subprocess.Popen[bytes]:
        """Start QGIS for an existing profile and return its launcher process.

        Ensure the previous Desktop has closed before using this for restart.

        :param profile: Existing ``<config>/profiles/<name>`` directory.
        :param project: Absolute path to a QGIS project, if one is requested.
        :param arguments: Additional Desktop arguments, already tokenized.
        :param detached: Keep the child independent of the caller's terminal.
        :return: Process handle for waiting or polling; no readiness check.
        :raises ValueError: If the profile is unavailable or overridden.
        :raises OSError: If the launcher could not be started.
        """
        if not profile.is_absolute() or not profile.is_dir():
            raise ValueError(f"QGIS profile directory not found: {profile}")
        if profile.parent.name != "profiles":
            raise ValueError(f"Expected a QGIS profiles directory: {profile}")
        profile_options = ("--profile", "--profiles-path", "-S")
        if any(
            arg.partition("=")[0] in profile_options or arg.startswith("-S")
            for arg in arguments
        ):
            raise ValueError(
                "Specify the profile using qgsmith options before --"
            )
        config_root = profile.parent.parent
        options = [
            "--profiles-path",
            str(config_root),
            "--profile",
            profile.name,
        ]
        if no_plugins:
            options.append("--noplugins")
        if no_splash:
            options.append("--nologo")
        if project is not None:
            options.extend(("--project", str(project)))
        launcher = self._environment.command
        env = self._child_environment()
        if env is None:
            launcher = self._flatpak_command(
                launcher,
                f"--env=QGIS_CUSTOM_CONFIG_PATH={config_root}",
                profile=profile,
                project=project,
            )
        else:
            env["QGIS_CUSTOM_CONFIG_PATH"] = str(config_root)
        command = launcher.invocation(*options, *arguments)
        if not detached:
            return subprocess.Popen(command, cwd=self._cwd, env=env, stdout=2)
        windows = platform.system() == "Windows"
        return subprocess.Popen(
            command,
            cwd=self._cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=not windows,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
            if windows
            else 0,
        )

    def run_python(self, arguments: Sequence[str] = ()) -> int:
        """Run QGIS Python with inherited streams and return its exit status.

        :param arguments: Python arguments; empty starts the native REPL.
        :raises OSError: If the interpreter could not be started.
        """
        return self._run(self._environment.python_command, arguments)

    def run_shell(self) -> int:
        """Run a child shell with QGIS variables and return its exit status."""
        if self._sandboxed:
            python = self._environment.python_command
            options = tuple(
                "--command=sh" if arg.startswith("--command=") else arg
                for arg in python.arguments[:-1]
            )
            command = QgisCommand(
                python.executable,
                (*options, python.arguments[-1]),
            )
            return self._run(command, ())
        if platform.system() == "Windows":
            return self._run(
                QgisCommand(Path(os.getenv("COMSPEC") or "cmd.exe")), ()
            )
        shell = QgisCommand(Path(os.getenv("SHELL") or "/bin/sh"))
        return self._run(shell, ())

    @property
    def _sandboxed(self) -> bool:
        return self._environment.environment_type in (
            QgisEnvironmentType.FLATPAK,
            QgisEnvironmentType.NEXTGIS_FLATPAK,
        )

    def _run(self, command: QgisCommand, arguments: Sequence[str]) -> int:
        if self._sandboxed:
            command = self._flatpak_command(command)
        return subprocess.run(
            command.invocation(*arguments),
            cwd=self._cwd,
            env=self._child_environment(),
            check=False,
        ).returncode

    def _flatpak_command(
        self,
        command: QgisCommand,
        *options: str,
        profile: Path | None = None,
        project: Path | None = None,
    ) -> QgisCommand:
        cwd = self._cwd.resolve()
        grants: dict[Path, str] = {}
        # Flatpak already has a sandbox home and root. Exporting either
        # corresponding host directory would grant much more than cwd access.
        if cwd not in (Path.home().resolve(), Path(cwd.anchor)):
            grants[cwd] = ":ro"
        if profile is not None:
            grants[profile] = ""
        if project is not None and not any(
            project.is_relative_to(path) for path in grants
        ):
            grants[project] = ":ro"
        return QgisCommand(
            command.executable,
            (
                "run",
                f"--cwd={cwd}",
                *options,
                *(
                    f"--filesystem={path}{mode}"
                    for path, mode in grants.items()
                ),
                *command.arguments[1:],
            ),
        )

    def _child_environment(self) -> dict[str, str] | None:
        if self._sandboxed:
            return None
        environment = self._environment
        return runtime_environment(
            environment.command.executable,
            environment.python_command.executable,
            prefix=environment.prefix,
        )
