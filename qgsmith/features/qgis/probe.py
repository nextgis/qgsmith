"""Validate QGIS candidates without importing QGIS into qgsmith."""

import json
import os
import platform
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
)


class QgisProbeError(RuntimeError):
    """Raised when a QGIS candidate cannot supply runtime metadata."""


_PROBE_SCRIPT = """\
import json
import os
import platform
import sys

from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import QT_VERSION_STR

prefix = os.environ.get("QGIS_PREFIX_PATH")
if prefix:
    QgsApplication.setPrefixPath(prefix, True)
application = QgsApplication([], False)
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
        "qt_version": QT_VERSION_STR,
    }))
finally:
    application.exitQgis()
"""

_FLATPAK_PROBE_SCRIPT = """\
import json
import os
import platform
import sys
from qgis.core import Qgis, QgsApplication
from qgis.PyQt.QtCore import QT_VERSION_STR

QgsApplication.setPrefixPath("/app", True)
application = QgsApplication([], False)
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
        "qt_version": QT_VERSION_STR,
    }))
finally:
    application.exitQgis()
"""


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
        command = QgisCommand(
            candidate.command.executable,
            (
                "run",
                "--command=python3",
                candidate.command.arguments[-1],
            ),
        )
        return self._run_python_probe(
            candidate,
            command,
            env=None,
            script=_FLATPAK_PROBE_SCRIPT,
        )

    def _probe_python(self, candidate: QgisCandidate) -> QgisEnvironment:
        candidates = self.resolve_python_candidates(
            candidate.command.executable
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
                    candidate, command, env=self._environment(candidate)
                )
            except QgisProbeError as error:
                errors.append(f"{python}: {error}")
        raise QgisProbeError(
            "Could not probe QGIS via any candidate Python:\n  "
            + "\n  ".join(errors)
        )

    @staticmethod
    def _prefix_env(candidate: QgisCandidate) -> dict[str, str]:
        env = os.environ.copy()
        if platform.system() not in ("Windows", "Darwin"):
            env.setdefault("QT_QPA_PLATFORM", "offscreen")
        executable = candidate.command.executable
        parent = executable.parent
        # OSGeo4W/standalone layouts put QGIS root above "bin/"; on POSIX the
        # binary usually lives in /usr/bin so the prefix is /usr.
        if parent.name.lower() == "bin":
            prefix = parent.parent
        else:
            prefix = parent
        env.setdefault("QGIS_PREFIX_PATH", str(prefix))
        return env

    def _run_python_probe(
        self,
        candidate: QgisCandidate,
        python_command: QgisCommand,
        env: dict[str, str] | None,
        script: str = _PROBE_SCRIPT,
    ) -> QgisEnvironment:
        command = python_command.invocation("-c", script)
        try:
            result = self._run(
                command,
                check=False,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                timeout=30,
                env=env,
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
            layout = QgisProbe._layout_directories(
                qgis_executable, system_name
            )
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
                    if path.is_file() and path not in seen:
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

    @staticmethod
    def _layout_directories(
        executable: Path,
        system_name: str | None = None,
    ) -> tuple[Path, Path, Path | None] | None:
        """Locate the install root, apps and QGIS prefix on Windows."""
        system_name = system_name or platform.system()
        if system_name != "Windows":
            return None
        bin_dir = executable.parent
        install_root = (
            bin_dir.parent if bin_dir.name.lower() == "bin" else bin_dir
        )
        apps_dir = (
            install_root
            if install_root.name.lower() == "apps"
            else install_root / "apps"
        )
        if not apps_dir.is_dir():
            return None
        prefix: Path | None = None
        for name in ("qgis-ltr", "qgis", "qgis-dev", "ngqgis"):
            candidate = apps_dir / name
            if (candidate / "python").is_dir():
                prefix = candidate
                break
        if prefix is None:
            for candidate in sorted(apps_dir.iterdir()):
                if (candidate / "python" / "qgis").is_dir():
                    prefix = candidate
                    break
        return install_root, apps_dir, prefix

    @staticmethod
    def _environment(candidate: QgisCandidate) -> dict[str, str]:
        env = os.environ.copy()
        executable = candidate.command.executable
        directories = QgisProbe._layout_directories(executable)
        if directories is None:
            return env
        install_root, apps_dir, prefix = directories
        path_parts: list[Path] = [install_root / "bin"]
        if prefix is not None:
            env["QGIS_PREFIX_PATH"] = str(prefix)
            path_parts.extend((prefix / "bin", prefix / "python"))
            env.setdefault("QT_PLUGIN_PATH", str(prefix / "qtplugins"))
        for qt in ("qt6", "qt5"):
            qt_bin = apps_dir / qt / "bin"
            if qt_bin.is_dir():
                path_parts.append(qt_bin)
        for python_dir in sorted(apps_dir.glob("Python*")):
            if python_dir.is_dir():
                path_parts.extend((python_dir, python_dir / "Scripts"))
        path_value = os.pathsep.join(
            str(path) for path in path_parts if path.is_dir()
        )
        existing_path = env.get("PATH") or env.get("Path") or ""
        env["PATH"] = os.pathsep.join(
            part for part in (path_value, existing_path) if part
        )
        env.pop("Path", None)
        if prefix is not None:
            existing_pythonpath = env.get("PYTHONPATH")
            env["PYTHONPATH"] = os.pathsep.join(
                part
                for part in (str(prefix / "python"), existing_pythonpath)
                if part
            )
        return env
