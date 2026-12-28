"""Persistent qgsmith configuration stored in .qgsmith/configure.json."""

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


class ConfigurationError(RuntimeError):
    """Raised when configure.json cannot be read or written."""


@dataclass(frozen=True)
class QgisTarget:
    """One configured QGIS target (distribution + profile + paths)."""

    distribution: str
    environment: QgisEnvironment
    profile: str
    profiles_root: Path
    profile_dir: Path
    plugins_dir: Path

    def to_dict(self) -> dict[str, object]:
        return {
            "environment": self.environment.to_dict(),
            "profile": self.profile,
            "profiles_root": str(self.profiles_root),
            "profile_dir": str(self.profile_dir),
            "plugins_dir": str(self.plugins_dir),
        }

    @classmethod
    def from_dict(
        cls, distribution: str, value: dict[str, object]
    ) -> "QgisTarget":
        environment = value.get("environment")
        if not isinstance(environment, dict):
            raise ConfigurationError(
                "configure.json qgis target has no environment"
            )
        string_fields = (
            "profile",
            "profiles_root",
            "profile_dir",
            "plugins_dir",
        )
        if not all(isinstance(value.get(key), str) for key in string_fields):
            raise ConfigurationError(
                "configure.json qgis target has invalid fields"
            )
        try:
            parsed_environment = QgisEnvironment.from_dict(environment)
        except ValueError as error:
            raise ConfigurationError(str(error)) from error
        return cls(
            distribution=distribution,
            environment=parsed_environment,
            profile=str(value["profile"]),
            profiles_root=Path(str(value["profiles_root"])),
            profile_dir=Path(str(value["profile_dir"])),
            plugins_dir=Path(str(value["plugins_dir"])),
        )


@dataclass(frozen=True)
class Configuration:
    """Whole configure.json: discovered QGIS, targets, active, venv."""

    discovered: tuple[QgisEnvironment, ...] = ()
    targets: dict[str, QgisTarget] = field(default_factory=dict)
    active: str | None = None
    venv: Path | None = None

    @property
    def active_target(self) -> QgisTarget:
        if not self.targets:
            raise ConfigurationError(
                "No QGIS targets configured; run `qgsmith init` first"
            )
        key = self.active or next(iter(self.targets))
        if key not in self.targets:
            raise ConfigurationError(
                f"Active QGIS target '{key}' is not in configure.json"
            )
        return self.targets[key]

    def to_dict(self) -> dict[str, object]:
        return {
            "qgis": {
                "discovered": [
                    environment.to_dict()
                    for environment in self.discovered
                ],
                "targets": {
                    name: target.to_dict()
                    for name, target in self.targets.items()
                },
            },
            "active": self.active,
            "venv": str(self.venv) if self.venv is not None else None,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "Configuration":
        qgis_value = value.get("qgis")
        if not isinstance(qgis_value, dict):
            raise ConfigurationError("configure.json has no 'qgis' object")
        discovered_value = qgis_value.get("discovered", [])
        if not isinstance(discovered_value, list) or not all(
            isinstance(item, dict) for item in discovered_value
        ):
            raise ConfigurationError(
                "configure.json 'discovered' must be a list of objects"
            )
        try:
            discovered = tuple(
                QgisEnvironment.from_dict(item)
                for item in discovered_value
            )
        except ValueError as error:
            raise ConfigurationError(str(error)) from error
        targets_value = qgis_value.get("targets", {})
        if not isinstance(targets_value, dict):
            raise ConfigurationError(
                "configure.json 'targets' must be an object"
            )
        targets: dict[str, QgisTarget] = {}
        for name, target_value in targets_value.items():
            if not isinstance(name, str) or not isinstance(target_value, dict):
                raise ConfigurationError(
                    "configure.json 'targets' entries must be objects"
                )
            targets[name] = QgisTarget.from_dict(name, target_value)
        active = value.get("active")
        if active is not None and not isinstance(active, str):
            raise ConfigurationError(
                "configure.json 'active' must be a string or null"
            )
        venv = value.get("venv")
        if venv is not None and not isinstance(venv, str):
            raise ConfigurationError(
                "configure.json 'venv' must be a string or null"
            )
        return cls(
            discovered=discovered,
            targets=targets,
            active=active,
            venv=Path(venv) if venv else None,
        )


class ConfigurationCache:
    """Read/write .qgsmith/configure.json atomically."""

    def __init__(
        self, project_root: Path, writer: AtomicTextWriter | None = None
    ):
        self._path = project_root / ".qgsmith" / "configure.json"
        self._writer = writer or AtomicTextWriter()

    @property
    def path(self) -> Path:
        return self._path

    def exists(self) -> bool:
        return self._path.is_file()

    def read(self) -> Configuration:
        if not self.exists():
            raise ConfigurationError(
                "No configure.json found; run `qgsmith init` first"
            )
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ConfigurationError(
                f"Invalid JSON in {self._path}"
            ) from error
        if not isinstance(data, dict):
            raise ConfigurationError(
                f"The root value in {self._path} must be an object"
            )
        return Configuration.from_dict(data)

    def read_or_default(self) -> Configuration:
        """Read configure.json or return an empty configuration."""
        return self.read() if self.exists() else Configuration()

    def write(self, configuration: Configuration) -> Path:
        content = json.dumps(configuration.to_dict(), indent=2) + "\n"
        self._writer.write(self._path, content)
        return self._path

    def write_discovered(
        self, environments: tuple[QgisEnvironment, ...]
    ) -> Path:
        """Update only the discovered list, keeping targets/active/venv."""
        existing = self.read_or_default()
        return self.write(replace(existing, discovered=environments))
