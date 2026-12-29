# SPDX-License-Identifier: GPL-2.0-or-later

"""Validate QGIS candidates without importing QGIS into qgsmith."""

import json
import os
import platform
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
)

from ._environment import (
    flatpak_runtime_options,
    runtime_environment,
    windows_layout,
)


class QgisProbeError(RuntimeError):
    """Raised when a QGIS candidate cannot supply runtime metadata."""


_PROBE_SCRIPT = """\
import json
import os
import platform
import sys
from tempfile import TemporaryDirectory

if sys.platform not in ("win32", "darwin"):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import PYQT_VERSION_STR, qVersion

prefix = os.environ.get("QGIS_PREFIX_PATH")
if prefix:
    QgsApplication.setPrefixPath(prefix, True)

def library_versions():
    versions = {}
    try:
        from osgeo import gdal, osr
        versions["gdal_version"] = gdal.VersionInfo("RELEASE_NAME")
        versions["proj_version"] = ".".join(map(str, (
            osr.GetPROJVersionMajor(), osr.GetPROJVersionMinor(),
            osr.GetPROJVersionMicro(),
        )))
    except (ImportError, AttributeError, OSError, RuntimeError):
        pass
    geos_version = getattr(Qgis, "geosVersion", None)
    try:
        versions["geos_version"] = geos_version()
    except (TypeError, RuntimeError):
        pass
    return versions

with TemporaryDirectory(prefix="qgsmith-probe-") as profile:
    application = QgsApplication([], False, profile)
    application.initQgis()
    try:
        print(json.dumps({
            "prefix": QgsApplication.prefixPath(),
            "standard_plugins_path": os.path.join(
                QgsApplication.pkgDataPath(), "python", "plugins"),
            "version": Qgis.QGIS_VERSION,
            "python_version": platform.python_version(),
            "python_major": sys.version_info.major,
            "python_minor": sys.version_info.minor,
            "qt_version": qVersion(),
            "pyqt_version": PYQT_VERSION_STR,
            **library_versions(),
        }))
    finally:
        application.exitQgis()
"""

_FLATPAK_PROBE_SCRIPT = _PROBE_SCRIPT.replace(
    'prefix = os.environ.get("QGIS_PREFIX_PATH")\n'
    "if prefix:\n"
    "    QgsApplication.setPrefixPath(prefix, True)",
    'QgsApplication.setPrefixPath("/app", True)',
)


@dataclass(frozen=True)
class ProbeResult:
    """Runtime metadata emitted by the code run inside QGIS."""

    prefix: Path
    standard_plugins_path: Path
    version: str
    python_version: str
    python_major: int
    python_minor: int
    qt_version: str
    pyqt_version: str | None = None
    gdal_version: str | None = None
    geos_version: str | None = None
    proj_version: str | None = None


class QgisProbe:
    """Run a small metadata probe inside an individual QGIS process."""

    def __init__(
        self,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ):
        self._run = run

    def probe(self, candidate: QgisCandidate) -> QgisEnvironment:
        if candidate.is_process:
            raise QgisProbeError(
                "qgis_process cannot execute the QGIS metadata probe"
            )
        if self._is_flatpak(candidate.command):
            return self._probe_flatpak(candidate)
        return self._probe_python(candidate)

    def _probe_flatpak(self, candidate: QgisCandidate) -> QgisEnvironment:
        if not candidate.command.arguments:
            raise QgisProbeError(
                "Select a QGIS Flatpak installation by version or distribution"
            )
        app_id = candidate.command.arguments[-1]
        launch_options = candidate.command.arguments[1:-1]
        command = QgisCommand(
            candidate.command.executable,
            (
                "run",
                "--command=python3",
                *(
                    option
                    for option in launch_options
                    if not option.startswith("--command=")
                ),
                *flatpak_runtime_options(app_id),
                app_id,
            ),
        )
        return self._run_python_probe(
            candidate,
            command,
            env=_probe_host_environment(),
            script=_FLATPAK_PROBE_SCRIPT,
        )

    def _probe_python(self, candidate: QgisCandidate) -> QgisEnvironment:
        launcher = candidate.command.executable
        candidates = dict.fromkeys(
            (
                *self.resolve_python_candidates(launcher),
                *self.resolve_python_candidates(launcher.resolve()),
            )
        )
        if not candidates:
            raise QgisProbeError(
                "No Python executable found next to "
                f"{candidate.command.executable}"
            )
        errors: list[str] = []
        for python in candidates:
            command = QgisCommand(python)
            try:
                return self._run_python_probe(
                    candidate,
                    command,
                    env=runtime_environment(launcher, python, for_probe=True),
                )
            except QgisProbeError as error:
                errors.append(f"{python}: {error}")
        raise QgisProbeError(
            "Could not probe QGIS via any candidate Python:\n  "
            + "\n  ".join(errors)
        )

    def _run_python_probe(
        self,
        candidate: QgisCandidate,
        python_command: QgisCommand,
        env: dict[str, str],
        script: str = _PROBE_SCRIPT,
    ) -> QgisEnvironment:
        try:
            with TemporaryDirectory(prefix="qgsmith-probe-") as cwd:
                command = python_command.invocation("-s", "-B", "-c", script)
                if self._is_flatpak(python_command):
                    command = (*command[:2], "--cwd=/", *command[2:])
                result = self._run(
                    command,
                    check=False,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    timeout=30,
                    env=env,
                    cwd=cwd,
                )
        except (OSError, subprocess.SubprocessError) as error:
            raise QgisProbeError(f"Could not start Python: {error}") from error
        if result.returncode != 0:
            raise QgisProbeError(
                f"QGIS probe failed (exit {result.returncode}); "
                "check the installation's Python environment"
            )
        probe_result = self.parse_output(result.stdout)
        return QgisEnvironment(
            command=candidate.command,
            prefix=probe_result.prefix,
            standard_plugins_path=probe_result.standard_plugins_path,
            version=probe_result.version,
            python_command=python_command,
            python_version=probe_result.python_version,
            qt_version=probe_result.qt_version,
            source=candidate.source,
            environment_type=candidate.environment_type,
            pyqt_version=probe_result.pyqt_version,
            gdal_version=probe_result.gdal_version,
            geos_version=probe_result.geos_version,
            proj_version=probe_result.proj_version,
        )

    @staticmethod
    def resolve_python_candidates(
        qgis_executable: Path,
        system_name: str | None = None,
    ) -> tuple[Path, ...]:
        """Return Python executables that may belong to the QGIS runtime.

        The order is: alongside QGIS, then parent directories (Windows
        OSGeo4W/standalone, macOS brew), then ``apps/Python*/python.exe``
        for Windows standalone installers. Duplicate paths are removed
        while preserving order.
        """
        system_name = system_name or platform.system()
        if system_name == "Windows":
            candidates: list[Path] = []
            layout = windows_layout(qgis_executable, system_name)
            if layout is not None:
                _, apps_dir, _ = layout
                candidates.extend(
                    path
                    for path in sorted(apps_dir.glob("Python*/python.exe"))
                    if path.is_file()
                )
            if not candidates:
                # Fallback for tests and non-standard layouts: Python may live
                # right next to qgis*.exe in bin/.
                candidates.extend(
                    path
                    for path in sorted(
                        qgis_executable.parent.glob("python*.exe")
                    )
                    if path.is_file()
                )
            return tuple(dict.fromkeys(candidates))
        # POSIX/Darwin — как было:
        qgis_path = qgis_executable.parent
        directories = [qgis_path]
        if system_name == "Darwin":
            directories.append(qgis_path / "bin")
        candidates = []
        seen: set[Path] = set()
        for directory in directories:
            for pattern in ("python3.*", "python3", "python"):
                for path in sorted(directory.glob(pattern)):
                    if (
                        re.fullmatch(r"python(?:3(?:\.\d+)?)?", path.name)
                        and path.is_file()
                        and path not in seen
                    ):
                        seen.add(path)
                        candidates.append(path)
        return tuple(candidates)

    @staticmethod
    def parse_output(output: str) -> ProbeResult:
        """Parse the single JSON object written by the QGIS probe script."""
        for line in reversed(output.splitlines()):
            probe_result = QgisProbe._result_from_line(line)
            if probe_result is not None:
                return probe_result
        raise QgisProbeError("QGIS did not return valid runtime metadata")

    @staticmethod
    def _result_from_line(line: str) -> ProbeResult | None:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not QgisProbe._has_required_strings(value):
            return None
        major = value.get("python_major")
        minor = value.get("python_minor")
        if not isinstance(major, int) or not isinstance(minor, int):
            return None
        return ProbeResult(
            prefix=Path(value["prefix"]),
            standard_plugins_path=Path(value["standard_plugins_path"]),
            version=value["version"],
            python_version=value["python_version"],
            python_major=major,
            python_minor=minor,
            qt_version=value["qt_version"],
            pyqt_version=_optional_version(value, "pyqt_version"),
            gdal_version=_optional_version(value, "gdal_version"),
            geos_version=_optional_version(value, "geos_version"),
            proj_version=_optional_version(value, "proj_version"),
        )

    @staticmethod
    def _has_required_strings(value: object) -> bool:
        required_strings = (
            "prefix",
            "standard_plugins_path",
            "version",
            "python_version",
            "qt_version",
        )
        return isinstance(value, dict) and all(
            isinstance(value.get(key), str) for key in required_strings
        )

    @staticmethod
    def resolve_python_executable(
        qgis_executable: Path,
        python_major: int,
        python_minor: int,
        system_name: str | None = None,
    ) -> Path | None:
        """Resolve QGIS Python using the qgis_devtools search order."""
        system_name = system_name or platform.system()
        qgis_path = qgis_executable.parent
        search_paths = [qgis_path]
        suffix = ""
        if system_name == "Windows":
            suffix = ".exe"
            search_paths.append(qgis_path.parent.parent)
        elif system_name == "Darwin":
            search_paths.append(qgis_path / "bin")

        python_executable: Path | None = None
        for search_path in search_paths:
            discovered_executable = QgisProbe._python_in_directory(
                search_path, python_major, python_minor, suffix
            )
            if discovered_executable is not None:
                python_executable = discovered_executable
        if system_name == "Windows":
            standalone_python = QgisProbe._windows_standalone_python(
                qgis_path.parent, python_major, python_minor, suffix
            )
            if standalone_python is not None:
                return standalone_python
        return python_executable

    @staticmethod
    def _windows_standalone_python(
        root: Path, python_major: int, python_minor: int, suffix: str
    ) -> Path | None:
        preferred = root / "apps" / f"Python{python_major}{python_minor}"
        preferred = preferred / f"python{suffix}"
        if preferred.is_file():
            return preferred
        candidates = tuple(
            candidate
            for candidate in sorted(
                (root / "apps").glob(f"Python*/python{suffix}")
            )
            if candidate.is_file()
        )
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def _python_in_directory(
        directory: Path, python_major: int, python_minor: int, suffix: str
    ) -> Path | None:
        for candidate in (
            directory / f"python{python_major}.{python_minor}{suffix}",
            directory / f"python{python_major}{suffix}",
            directory / f"python{suffix}",
        ):
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _is_flatpak(command: QgisCommand) -> bool:
        return command.executable.name.lower().startswith("flatpak")


def _optional_version(value: dict[str, object], key: str) -> str | None:
    version = value.get(key)
    return version if isinstance(version, str) and version else None


def _probe_host_environment() -> dict[str, str]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    return env
