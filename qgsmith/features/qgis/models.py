# SPDX-License-Identifier: GPL-2.0-or-later

"""Domain models for QGIS runtime discovery."""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class QgisEnvironmentType(str, Enum):
    """Classify a QGIS distribution independently from its discovery source."""

    NATIVE = "native"
    OSGEO4W = "osgeo4w"
    FLATPAK = "flatpak"
    NEXTGIS = "nextgis"
    NEXTGIS_FLATPAK = "nextgis_flatpak"


@dataclass(frozen=True)
class QgisCommand:
    """Represent a command used to access a QGIS runtime."""

    executable: Path
    arguments: tuple[str, ...] = ()

    def invocation(self, *arguments: str) -> tuple[str, ...]:
        """Return a subprocess-safe command invocation."""
        return (str(self.executable), *self.arguments, *arguments)

    @property
    def installation_selector(self) -> str:
        """Return the selector accepted by QGIS runtime selection."""
        return self.flatpak_selector or str(self.executable)

    @property
    def flatpak_selector(self) -> str | None:
        """Return the scoped Flatpak ref selector, if discovery pinned it."""
        if self.arguments[:1] != ("run",):
            return None
        scope = None
        arch = None
        branch = None
        for option in self.arguments[1:-1]:
            if option in ("--user", "--system"):
                scope = option[2:]
            elif option.startswith("--installation="):
                scope = option.removeprefix("--installation=")
            elif option.startswith("--arch="):
                arch = option.removeprefix("--arch=")
            elif option.startswith("--branch="):
                branch = option.removeprefix("--branch=")
        if scope and arch and branch:
            return f"{scope}:{self.arguments[-1]}/{arch}/{branch}"
        return None

    def to_dict(self) -> dict[str, object]:
        """Serialize the command to the QGIS cache format."""
        return {
            "executable": str(self.executable),
            "arguments": list(self.arguments),
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "QgisCommand":
        """Deserialize a command from the QGIS cache format."""
        arguments = value.get("arguments", [])
        if not isinstance(arguments, list) or not all(
            isinstance(item, str) for item in arguments
        ):
            raise ValueError(
                "QGIS command arguments must be a list of strings"
            )
        executable = value.get("executable")
        if not isinstance(executable, str):
            raise ValueError("QGIS command executable must be a string")
        return cls(executable=Path(executable), arguments=tuple(arguments))


@dataclass(frozen=True)
class QgisCandidate:
    """Represent a potentially usable QGIS installation."""

    command: QgisCommand
    source: str
    environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE
    version: str | None = None

    @property
    def is_process(self) -> bool:
        """Return whether this candidate is a QGIS processing launcher."""
        return self.command.executable.stem.lower() in {
            "qgis_process",
            "ngqgis_process",
            "qgis_process-ltr",
            "ngqgis_process-ltr",
            "ngqgis_process-edge",
        }


@dataclass(frozen=True)
class QgisEnvironment:
    """Represent a validated QGIS runtime environment."""

    command: QgisCommand
    prefix: Path
    standard_plugins_path: Path
    version: str
    python_command: QgisCommand
    python_version: str
    qt_version: str
    source: str
    environment_type: QgisEnvironmentType = QgisEnvironmentType.NATIVE
    process_command: QgisCommand | None = None
    pyqt_version: str | None = None
    gdal_version: str | None = None
    geos_version: str | None = None
    proj_version: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize this environment to the QGIS cache format."""
        value = {
            "command": self.command.to_dict(),
            "prefix": str(self.prefix),
            "standard_plugins_path": str(self.standard_plugins_path),
            "version": self.version,
            "python_command": self.python_command.to_dict(),
            "python_version": self.python_version,
            "qt_version": self.qt_version,
            "source": self.source,
            "environment_type": self.environment_type.value,
            "process_command": (
                self.process_command.to_dict()
                if self.process_command is not None
                else None
            ),
        }
        value.update(
            {
                key: version
                for key in _LIBRARY_VERSIONS
                if (version := getattr(self, key)) is not None
            }
        )
        return value

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "QgisEnvironment":
        """Deserialize a validated environment from the QGIS cache format."""
        command = value.get("command")
        python_command = value.get("python_command")
        process_command = value.get("process_command")
        environment_type = value.get(
            "environment_type", QgisEnvironmentType.NATIVE.value
        )
        string_fields = (
            "prefix",
            "standard_plugins_path",
            "version",
            "python_version",
            "qt_version",
            "source",
        )
        if not isinstance(command, dict) or not isinstance(
            python_command, dict
        ):
            raise ValueError("QGIS cache environment commands must be objects")
        if process_command is not None and not isinstance(
            process_command, dict
        ):
            raise ValueError(
                "QGIS cache process command must be an object or null"
            )
        if not isinstance(environment_type, str):
            raise ValueError("QGIS cache environment type must be a string")
        if not all(
            isinstance(value.get(field), str) for field in string_fields
        ):
            raise ValueError("QGIS cache environment has invalid fields")
        if any(
            value.get(key) is not None and not isinstance(value.get(key), str)
            for key in _LIBRARY_VERSIONS
        ):
            raise ValueError("QGIS library versions must be strings or null")
        try:
            parsed_environment_type = QgisEnvironmentType(environment_type)
        except ValueError as error:
            raise ValueError(
                "QGIS cache environment type is unknown"
            ) from error
        return cls(
            command=QgisCommand.from_dict(command),
            prefix=Path(str(value["prefix"])),
            standard_plugins_path=Path(str(value["standard_plugins_path"])),
            version=str(value["version"]),
            python_command=QgisCommand.from_dict(python_command),
            python_version=str(value["python_version"]),
            qt_version=str(value["qt_version"]),
            source=str(value["source"]),
            environment_type=parsed_environment_type,
            process_command=(
                QgisCommand.from_dict(process_command)
                if process_command is not None
                else None
            ),
            **{
                key: version
                for key in _LIBRARY_VERSIONS
                if isinstance(version := value.get(key), str)
            },
        )


_LIBRARY_VERSIONS = (
    "pyqt_version",
    "gdal_version",
    "geos_version",
    "proj_version",
)
