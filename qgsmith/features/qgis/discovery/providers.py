"""Bounded, platform-specific sources of QGIS executable candidates."""

import os
import platform
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironmentType,
)


class QgisDiscoveryProvider(ABC):
    """Discover candidate QGIS installations."""

    @abstractmethod
    def discover(self) -> Iterable[QgisCandidate]:
        """Yield candidates found by this bounded source."""


class PathProvider(QgisDiscoveryProvider):
    """Discover QGIS through the executable search path."""

    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        executable: str = "qgis",
        environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE,
    ):
        self._which = which
        self._executable = executable
        self._environment_type = environment_type

    def discover(self) -> Iterable[QgisCandidate]:
        located_path = self._which(self._executable)
        if located_path:
            yield QgisCandidate(
                QgisCommand(Path(located_path)), "PATH", self._environment_type
            )


class FixedPathProvider(QgisDiscoveryProvider):
    """Discover executables at a finite, explicit list of paths."""

    def __init__(
        self,
        paths: Sequence[Path],
        source: str,
        environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE,
    ):
        self._paths = tuple(paths)
        self._source = source
        self._environment_type = environment_type

    def discover(self) -> Iterable[QgisCandidate]:
        for path in self._paths:
            if path.is_file():
                yield QgisCandidate(
                    QgisCommand(path), self._source, self._environment_type
                )


class GlobPathProvider(QgisDiscoveryProvider):
    """Discover candidates from one non-recursive glob under a known root."""

    def __init__(
        self,
        root: Path,
        pattern: str,
        source: str,
        environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE,
    ):
        self._root = root
        self._pattern = pattern
        self._source = source
        self._environment_type = environment_type

    def discover(self) -> Iterable[QgisCandidate]:
        if not self._root.is_dir():
            return
        for path in sorted(self._root.glob(self._pattern)):
            if path.is_file():
                yield QgisCandidate(
                    QgisCommand(path), self._source, self._environment_type
                )


class FlatpakProvider(QgisDiscoveryProvider):
    """Discover the official QGIS Flatpak application if installed."""

    application_commands = (
        ("org.qgis.qgis", (), QgisEnvironmentType.FLATPAK),
        ("org.qgis.QGIS", (), QgisEnvironmentType.FLATPAK),
        (
            "com.nextgis.ngqgis",
            ("--command=ngqgis",),
            QgisEnvironmentType.NEXTGIS_FLATPAK,
        ),
        ("com.nextgis.ngqgis.ltr", (), QgisEnvironmentType.NEXTGIS_FLATPAK),
        ("com.nextgis.ngqgis.edge", (), QgisEnvironmentType.NEXTGIS_FLATPAK),
    )

    def __init__(
        self,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ):
        self._which = which
        self._run = run

    def discover(self) -> Iterable[QgisCandidate]:
        flatpak_path = self._which("flatpak")
        if not flatpak_path:
            return
        try:
            result = self._run(
                [flatpak_path, "list", "--app", "--columns=application"],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return
        if result.returncode != 0:
            return
        installed_ids = {line.strip() for line in result.stdout.splitlines()}
        for (
            application_id,
            command_arguments,
            environment_type,
        ) in self.application_commands:
            if application_id in installed_ids:
                yield QgisCandidate(
                    QgisCommand(
                        Path(flatpak_path),
                        ("run", *command_arguments, application_id),
                    ),
                    "Flatpak",
                    environment_type,
                )


class WindowsRegistryProvider(QgisDiscoveryProvider):
    """Discover QGIS install paths registered in the Windows registry."""

    registry_paths = (
        r"SOFTWARE\QGIS",
        r"SOFTWARE\WOW6432Node\QGIS",
    )

    def discover(self) -> Iterable[QgisCandidate]:
        if platform.system() != "Windows":
            return
        try:
            winreg = import_module("winreg")
        except ImportError:
            return
        for registry_path in self.registry_paths:
            yield from self._candidates_from_key(winreg, registry_path)

    @staticmethod
    def _candidates_from_key(
        winreg: Any, registry_path: str
    ) -> Iterable[QgisCandidate]:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, registry_path
            ) as root_key:
                yield from WindowsRegistryProvider._candidates_from_subkeys(
                    winreg, root_key
                )
        except OSError:
            return

    @staticmethod
    def _candidates_from_subkeys(
        winreg: Any, root_key: Any
    ) -> Iterable[QgisCandidate]:
        index = 0
        while True:
            subkey_name, candidates = (
                WindowsRegistryProvider._candidate_at_index(
                    winreg, root_key, index
                )
            )
            if subkey_name is None:
                return
            index += 1
            yield from candidates

    @staticmethod
    def _candidate_at_index(
        winreg: Any, root_key: Any, index: int
    ) -> tuple[str | None, tuple[QgisCandidate, ...]]:
        subkey_name = WindowsRegistryProvider._subkey_name(
            winreg, root_key, index
        )
        if subkey_name is None:
            return None, ()
        candidates = WindowsRegistryProvider._candidates_from_subkey(
            winreg, root_key, subkey_name
        )
        return subkey_name, candidates

    @staticmethod
    def _subkey_name(winreg: Any, root_key: Any, index: int) -> str | None:
        try:
            return winreg.EnumKey(root_key, index)
        except OSError:
            return None

    @staticmethod
    def _candidates_from_subkey(
        winreg: Any, root_key: Any, subkey_name: str
    ) -> tuple[QgisCandidate, ...]:
        try:
            with winreg.OpenKey(root_key, subkey_name) as subkey:
                install_path, _ = winreg.QueryValueEx(subkey, "InstallPath")
        except OSError:
            return ()
        if not isinstance(install_path, str):
            return ()
        executable_directory = Path(install_path) / "bin"
        return tuple(
            QgisCandidate(QgisCommand(path), "Windows Registry")
            for path in (
                executable_directory / "qgis.exe",
                executable_directory / "qgis-bin.exe",
                executable_directory / "qgis-ltr-bin.exe",
                executable_directory / "qgis_process.exe",
            )
            if path.is_file()
        )


class QgisDiscoveryProviderFactory:
    """Build the bounded provider set for a target platform."""

    def for_current_platform(self) -> tuple[QgisDiscoveryProvider, ...]:
        """Return the bounded providers for the current operating system."""
        system_name = platform.system()
        if system_name == "Windows":
            return self.for_windows()
        if system_name == "Darwin":
            return self.for_macos()
        return self.for_linux()

    @staticmethod
    def for_linux(
        home: Path | None = None,
    ) -> tuple[QgisDiscoveryProvider, ...]:
        """Return all bounded QGIS discovery providers for Linux."""
        return (
            PathProvider(),
            PathProvider(executable="qgis_process"),
            FixedPathProvider(
                (
                    Path("/usr/bin/qgis"),
                    Path("/usr/bin/qgis_process"),
                    Path("/usr/local/bin/qgis"),
                    Path("/usr/local/bin/qgis_process"),
                ),
                "system path",
            ),
            GlobPathProvider(Path("/opt"), "*/bin/qgis", "/opt"),
            GlobPathProvider(Path("/opt"), "*/bin/qgis_process", "/opt"),
            FlatpakProvider(),
        )

    @staticmethod
    def for_windows(
        environment: dict[str, str] | None = None,
    ) -> tuple[QgisDiscoveryProvider, ...]:
        """Return all bounded QGIS discovery providers for Windows."""
        environment = environment or dict(os.environ)
        roots = [Path(environment.get("ProgramFiles", r"C:\Program Files"))]
        program_files_x86 = environment.get("ProgramFiles(x86)")
        if program_files_x86:
            roots.append(Path(program_files_x86))
        providers: list[QgisDiscoveryProvider] = [
            PathProvider(executable="qgis.exe"),
            PathProvider(executable="qgis-bin.exe"),
            PathProvider(executable="qgis-ltr-bin.exe"),
            PathProvider(executable="qgis_process.exe"),
            PathProvider(
                executable="ngqgis.exe",
                environment_type=QgisEnvironmentType.NEXTGIS,
            ),
            PathProvider(
                executable="ngqgis_process.exe",
                environment_type=QgisEnvironmentType.NEXTGIS,
            ),
            WindowsRegistryProvider(),
            FixedPathProvider(
                (
                    Path(r"C:\OSGeo4W\bin\qgis.exe"),
                    Path(r"C:\OSGeo4W\bin\qgis-bin.exe"),
                    Path(r"C:\OSGeo4W\bin\qgis-ltr-bin.exe"),
                    Path(r"C:\OSGeo4W\bin\qgis_process.exe"),
                ),
                "OSGeo4W",
                QgisEnvironmentType.OSGEO4W,
            ),
            FixedPathProvider(
                (
                    Path(r"C:\QGIS\bin\qgis.exe"),
                    Path(r"C:\QGIS\bin\qgis-bin.exe"),
                    Path(r"C:\QGIS\bin\qgis-ltr-bin.exe"),
                    Path(r"C:\QGIS\bin\qgis_process.exe"),
                ),
                "standalone",
            ),
            FixedPathProvider(
                QgisDiscoveryProviderFactory._nextgis_executables(
                    Path(r"C:\NextGIS")
                ),
                r"C:\NextGIS",
                QgisEnvironmentType.NEXTGIS,
            ),
        ]
        for root in roots:
            providers.extend(
                QgisDiscoveryProviderFactory._program_files_providers(root)
            )
        return tuple(providers)

    @staticmethod
    def _program_files_providers(
        root: Path,
    ) -> tuple[QgisDiscoveryProvider, ...]:
        nextgis_root = root / "NextGIS QGIS"
        return (
            GlobPathProvider(root, "QGIS */bin/qgis.exe", "Program Files"),
            GlobPathProvider(root, "QGIS */bin/qgis-bin.exe", "Program Files"),
            GlobPathProvider(
                root, "QGIS */bin/qgis-ltr-bin.exe", "Program Files"
            ),
            GlobPathProvider(
                root, "QGIS */bin/qgis_process.exe", "Program Files"
            ),
            FixedPathProvider(
                QgisDiscoveryProviderFactory._nextgis_executables(
                    nextgis_root
                ),
                "Program Files/NextGIS QGIS",
                QgisEnvironmentType.NEXTGIS,
            ),
        )

    @staticmethod
    def _nextgis_executables(root: Path) -> tuple[Path, ...]:
        return (
            root / "ngqgis.exe",
            root / "qgis.exe",
            root / "qgis-bin.exe",
            root / "qgis-ltr-bin.exe",
            root / "qgis_process.exe",
            root / "ngqgis_process.exe",
            root / "bin" / "ngqgis.exe",
            root / "bin" / "qgis.exe",
            root / "bin" / "qgis-bin.exe",
            root / "bin" / "qgis-ltr-bin.exe",
            root / "bin" / "qgis_process.exe",
            root / "bin" / "ngqgis_process.exe",
        )

    @staticmethod
    def for_macos() -> tuple[QgisDiscoveryProvider, ...]:
        """Return all bounded QGIS discovery providers for macOS."""
        return (
            PathProvider(executable="qgis"),
            PathProvider(executable="qgis_process"),
            GlobPathProvider(
                Path("/Applications"),
                "QGIS*.app/Contents/MacOS/QGIS",
                "/Applications",
            ),
            GlobPathProvider(
                Path("/Applications"),
                "QGIS*.app/Contents/MacOS/qgis_process",
                "/Applications",
            ),
        )
