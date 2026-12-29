# SPDX-License-Identifier: GPL-2.0-or-later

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
        which: Callable[[str], str | None] | None = None,
        executable: str = "qgis",
        environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE,
    ):
        self._which = which
        self._executable = executable
        self._environment_type = environment_type

    def discover(self) -> Iterable[QgisCandidate]:
        if self._which is None:
            locations = (
                shutil.which(self._executable, path=directory or os.curdir)
                for directory in os.get_exec_path()
            )
        else:
            locations = (self._which(self._executable),)
        for location in locations:
            if not location:
                continue
            yield QgisCandidate(
                QgisCommand(Path(location).absolute()),
                "PATH",
                self._environment_type,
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
            if _is_executable(path):
                yield QgisCandidate(
                    QgisCommand(path), self._source, self._environment_type
                )


class GlobPathProvider(QgisDiscoveryProvider):
    """Discover candidates from one bounded glob under a known root."""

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
            if _is_executable(path):
                yield QgisCandidate(
                    QgisCommand(path), self._source, self._environment_type
                )


class FlatpakProvider(QgisDiscoveryProvider):
    """Discover installed QGIS Flatpak refs with their launch scope."""

    _applications = {
        "org.qgis.qgis": ((), QgisEnvironmentType.FLATPAK),
        "org.qgis.QGIS": ((), QgisEnvironmentType.FLATPAK),
        "com.nextgis.ngqgis": (
            ("--command=ngqgis",),
            QgisEnvironmentType.NEXTGIS_FLATPAK,
        ),
        "com.nextgis.ngqgis.ltr": ((), QgisEnvironmentType.NEXTGIS_FLATPAK),
        "com.nextgis.ngqgis.edge": ((), QgisEnvironmentType.NEXTGIS_FLATPAK),
    }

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
                [flatpak_path, "list", "--app", "--columns=ref,installation"],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            return
        if result.returncode != 0:
            return
        seen: set[QgisCommand] = set()
        for row in sorted(result.stdout.splitlines()):
            candidate = self._candidate_from_row(Path(flatpak_path), row)
            if candidate is None or candidate.command in seen:
                continue
            seen.add(candidate.command)
            yield candidate

    def _candidate_from_row(
        self, executable: Path, row: str
    ) -> QgisCandidate | None:
        ref, _, installation = row.strip().partition("\t")
        parts = ref.removeprefix("app/").split("/")
        if not installation or len(parts) != 3:
            return None
        app_id, arch, branch = parts
        if app_id not in self._applications or not arch or not branch:
            return None
        arguments, kind = self._applications[app_id]
        scope = {
            "user": "--user",
            "system": "--system",
            "default": "--system",
        }.get(installation, f"--installation={installation}")
        command = QgisCommand(
            executable,
            (
                "run",
                scope,
                f"--arch={arch}",
                f"--branch={branch}",
                *arguments,
                app_id,
            ),
        )
        return QgisCandidate(command, "Flatpak", kind)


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
                executable_directory / "qgis-ltr.exe",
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
        home = home or Path.home()
        bin_paths = (
            Path("/usr/bin"),
            Path("/usr/local/bin"),
            home / ".local/bin",
        )
        roots = (Path("/opt"), home / "opt", home / ".local/opt")
        native_names = ("qgis", "qgis-ltr", "qgis_process", "qgis_process-ltr")
        nextgis_names = (
            "ngqgis",
            "ngqgis-bin",
            "ngqgis-ltr",
            "ngqgis-edge",
            "ngqgis_process",
            "ngqgis_process-ltr",
            "ngqgis_process-edge",
        )
        providers: list[QgisDiscoveryProvider] = []
        for names, kind in (
            (native_names, QgisEnvironmentType.NATIVE),
            (nextgis_names, QgisEnvironmentType.NEXTGIS),
        ):
            providers.extend(
                QgisDiscoveryProviderFactory._linux_native_providers(
                    names, kind, bin_paths, roots
                )
            )
        for root in roots:
            providers.extend(
                GlobPathProvider(
                    root, pattern, str(root), QgisEnvironmentType.NEXTGIS
                )
                for pattern in _nextgis_linux_patterns(
                    native_names + nextgis_names
                )
            )
        return (*providers, FlatpakProvider())

    @staticmethod
    def _linux_native_providers(
        names: tuple[str, ...],
        kind: QgisEnvironmentType,
        bin_paths: tuple[Path, ...],
        roots: tuple[Path, ...],
    ) -> Iterable[QgisDiscoveryProvider]:
        yield from (
            PathProvider(executable=name, environment_type=kind)
            for name in names
        )
        yield from (
            FixedPathProvider(
                tuple(path / name for name in names), str(path), kind
            )
            for path in bin_paths
        )
        yield from (
            GlobPathProvider(root, f"*/bin/{name}", str(root), kind)
            for root in roots
            for name in names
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
            PathProvider(executable="qgis-ltr.exe"),
            PathProvider(executable="qgis-ltr-bin.exe"),
            PathProvider(executable="qgis_process.exe"),
            *(
                PathProvider(
                    executable=f"{name}.exe",
                    environment_type=QgisEnvironmentType.NEXTGIS,
                )
                for name in (
                    "ngqgis",
                    "ngqgis-bin",
                    "ngqgis-ltr",
                    "ngqgis-edge",
                    "ngqgis_process",
                )
            ),
            WindowsRegistryProvider(),
            FixedPathProvider(
                (
                    Path(r"C:\OSGeo4W\bin\qgis.exe"),
                    Path(r"C:\OSGeo4W\bin\qgis-bin.exe"),
                    Path(r"C:\OSGeo4W\bin\qgis-ltr.exe"),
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
                    Path(r"C:\QGIS\bin\qgis-ltr.exe"),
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
        return (
            GlobPathProvider(root, "QGIS */bin/qgis.exe", "Program Files"),
            GlobPathProvider(root, "QGIS */bin/qgis-bin.exe", "Program Files"),
            GlobPathProvider(root, "QGIS */bin/qgis-ltr.exe", "Program Files"),
            GlobPathProvider(
                root, "QGIS */bin/qgis-ltr-bin.exe", "Program Files"
            ),
            GlobPathProvider(
                root, "QGIS */bin/qgis_process.exe", "Program Files"
            ),
            *(
                GlobPathProvider(
                    root,
                    f"NextGIS*/{path.as_posix()}",
                    "Program Files/NextGIS",
                    QgisEnvironmentType.NEXTGIS,
                )
                for path in QgisDiscoveryProviderFactory._nextgis_executables(
                    Path()
                )
            ),
        )

    @staticmethod
    def _nextgis_executables(root: Path) -> tuple[Path, ...]:
        return tuple(
            directory / f"{name}.exe"
            for directory in (root, root / "bin")
            for name in (
                "ngqgis",
                "ngqgis-bin",
                "ngqgis-ltr",
                "ngqgis-edge",
                "qgis",
                "qgis-bin",
                "qgis-ltr",
                "qgis-ltr-bin",
                "qgis_process",
                "ngqgis_process",
            )
        )

    @staticmethod
    def for_macos() -> tuple[QgisDiscoveryProvider, ...]:
        """Return all bounded QGIS discovery providers for macOS."""
        roots = (Path("/Applications"), Path.home() / "Applications")
        native = (
            PathProvider(executable=name)
            for name in ("qgis", "qgis-ltr", "qgis_process")
        )
        nextgis = (
            PathProvider(
                executable=name, environment_type=QgisEnvironmentType.NEXTGIS
            )
            for name in (
                "ngqgis",
                "ngqgis-ltr",
                "ngqgis-edge",
                "ngqgis_process",
            )
        )
        return (
            *native,
            *nextgis,
            *(
                GlobPathProvider(
                    root, f"QGIS*.app/Contents/MacOS/{name}", str(root)
                )
                for root in roots
                for name in ("QGIS", "qgis_process")
            ),
            *(
                GlobPathProvider(
                    root,
                    f"NextGIS*.app/Contents/MacOS/{name}",
                    str(root),
                    QgisEnvironmentType.NEXTGIS,
                )
                for root in roots
                for name in (
                    "QGIS",
                    "ngqgis",
                    "qgis_process",
                    "ngqgis_process",
                )
            ),
        )


def _nextgis_linux_patterns(names: tuple[str, ...]) -> Iterable[str]:
    for folder in ("[Nn]ext[Gg][Ii][Ss]*", "ngqgis*"):
        for name in names:
            yield f"{folder}/{name}"
            yield f"{folder}/bin/{name}"
            yield f"{folder}/*/bin/{name}"


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)
