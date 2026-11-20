"""Validate QGIS candidates without importing QGIS into qgsmith."""

import json
import platform
import subprocess
import tempfile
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
from qgis.PyQt.QtCore import QCoreApplication, QT_VERSION_STR, QTimer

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
QTimer.singleShot(0, QCoreApplication.quit)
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
application.exit()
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
        """Validate one candidate and return its environment metadata."""
        if candidate.is_process:
            raise QgisProbeError(
                "qgis_process cannot execute the QGIS metadata probe"
            )
        try:
            if self._is_flatpak(candidate.command):
                result = self._run(
                    self._flatpak_probe_command(candidate.command),
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            else:
                with tempfile.TemporaryDirectory() as temporary_directory:
                    probe_path = Path(temporary_directory) / "probe.py"
                    probe_path.write_text(_PROBE_SCRIPT, encoding="utf-8")
                    result = self._run(
                        candidate.command.invocation(
                            "--nologo",
                            "--noplugins",
                            "--profiles-path",
                            temporary_directory,
                            "--profile",
                            "qgsmith-probe",
                            "--code",
                            str(probe_path),
                        ),
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
        except (OSError, subprocess.SubprocessError) as error:
            raise QgisProbeError(f"Could not start QGIS: {error}") from error

        if result.returncode != 0:
            raise QgisProbeError(result.stderr.strip() or "QGIS probe failed")
        probe_result = self.parse_output(result.stdout)
        python_command = self._python_command(candidate.command, probe_result)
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
    def _python_command(
        command: QgisCommand, probe_result: ProbeResult
    ) -> QgisCommand:
        if command.executable.name.lower().startswith("flatpak"):
            application_id = command.arguments[-1]
            return QgisCommand(
                command.executable,
                ("run", "--command=python3", application_id),
            )
        python_path = QgisProbe.resolve_python_executable(
            command.executable,
            probe_result.python_major,
            probe_result.python_minor,
        )
        if python_path is None:
            raise QgisProbeError(
                "Could not locate Python executable associated with QGIS"
            )
        return QgisCommand(python_path)

    @staticmethod
    def _is_flatpak(command: QgisCommand) -> bool:
        return command.executable.name.lower().startswith("flatpak")

    @staticmethod
    def _flatpak_probe_command(command: QgisCommand) -> tuple[str, ...]:
        application_id = command.arguments[-1]
        return QgisCommand(
            command.executable,
            (
                "run",
                "--command=python3",
                application_id,
                "-c",
                _FLATPAK_PROBE_SCRIPT,
            ),
        ).invocation()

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
