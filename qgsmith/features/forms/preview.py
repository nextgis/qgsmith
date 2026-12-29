# SPDX-License-Identifier: GPL-2.0-or-later

import subprocess
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from qgsmith.features.qgis._environment import runtime_environment
from qgsmith.features.qgis.discovery.providers import (
    QgisDiscoveryProviderFactory,
)
from qgsmith.features.qgis.models import (
    QgisEnvironment,
    QgisEnvironmentType,
)
from qgsmith.features.qgis.probe import QgisProbe
from qgsmith.features.qgis.service import QgisDiscoveryService

_FLATPAK = {QgisEnvironmentType.FLATPAK, QgisEnvironmentType.NEXTGIS_FLATPAK}
_WORKER = Path(__file__).with_name("_preview_worker.py")
_ERROR_PREFIX = "qgsmith-preview: "


class FormPreviewError(RuntimeError):
    """The selected runtime could not open or run a form preview."""


class PreviewRuntime:
    """Launch form previews with a selected PyQGIS interpreter."""

    def __init__(self, environment: QgisEnvironment):
        self._environment = environment

    @property
    def version(self) -> str:
        return self._environment.version

    @property
    def executable(self) -> Path:
        return self._environment.command.executable

    @staticmethod
    def discovery() -> QgisDiscoveryService:
        """Probe available interpreters with temporary QGIS settings."""
        providers = QgisDiscoveryProviderFactory().for_current_platform()
        return QgisDiscoveryService(
            providers, QgisProbe(run=_run_isolated_probe)
        )

    def show(self, form: Path) -> None:
        """Open an absolute .ui path and wait for its window to close.

        :raises FormPreviewError: If the interpreter or form fails to open.
        """
        runtime = self._environment
        # Use the same distribution setup as its metadata probe. The GUI
        # process keeps the caller's display rather than forcing offscreen.
        env = runtime_environment(
            runtime.command.executable,
            runtime.python_command.executable,
            prefix=runtime.prefix,
        )
        code = _WORKER.read_text(encoding="utf-8")
        arguments = ("-B", "-c", code, str(form))
        env["QGIS_PREFIX_PATH"] = str(runtime.prefix)
        command = runtime.python_command.invocation(*arguments)
        sandboxed = runtime.environment_type in _FLATPAK
        if sandboxed:
            # Run the worker from source passed on the command line; the
            # toolkit checkout itself need not be visible in the sandbox.
            executable, action, *options, app_id = (
                runtime.python_command.invocation()
            )
            command = (
                executable,
                action,
                *options,
                f"--filesystem={form.parent}:ro",
                f"--cwd={form.parent}",
                f"--env=QGIS_PREFIX_PATH={runtime.prefix}",
                app_id,
                *arguments,
            )
        try:
            profile_scope = (
                nullcontext()
                if sandboxed
                else TemporaryDirectory(prefix="qgsmith-preview-")
            )
            with profile_scope as profile:
                if profile is not None:
                    command = (*command, profile)
                result = subprocess.run(
                    command,
                    cwd=form.parent,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
        except OSError as error:
            raise FormPreviewError(
                f"Could not start QGIS Python for {form}: {error}"
            ) from error
        if result.returncode:
            reason = next(
                (
                    line.removeprefix(_ERROR_PREFIX)
                    for line in result.stderr.splitlines()
                    if line.startswith(_ERROR_PREFIX)
                ),
                f"QGIS Python exited with status {result.returncode}. "
                "Check the selected QGIS runtime and its graphical display.",
            )
            raise FormPreviewError(f"Could not preview {form}\n  {reason}")


def _run_isolated_probe(
    command: tuple[str, ...], **options: Any
) -> subprocess.CompletedProcess[str]:
    # Create the profile inside the interpreter's own filesystem namespace
    # (including when this probe runs under Flatpak).
    script = f"""\
import os
from tempfile import TemporaryDirectory

with TemporaryDirectory(prefix='qgsmith-preview-') as profile:
    os.environ['QGIS_CUSTOM_CONFIG_PATH'] = profile
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    exec(compile({command[-1]!r}, '<QGIS probe>', 'exec'))
"""
    return subprocess.run((*command[:-2], "-B", "-c", script), **options)
