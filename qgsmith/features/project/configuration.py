# SPDX-License-Identifier: GPL-2.0-or-later

"""Persistent qgsmith configuration stored in .qgsmith/configure.json."""

import json
import stat
from dataclasses import dataclass, field
from pathlib import Path

from qgsmith.features.profile.probe import ProfileKind, QgisProfile
from qgsmith.features.profile.resolver import ProfileCatalog, ProfileError
from qgsmith.features.qgis.models import QgisCommand
from qgsmith.features.qgis.selection import same_command
from qgsmith.infrastructure.filesystem.text import (
    AtomicTextWriter,
    is_redirecting_entry,
)


class ConfigurationError(RuntimeError):
    """Raised when configure.json cannot be read or written."""


@dataclass(frozen=True)
class QgisTarget:
    """One configured QGIS target (distribution + profile + paths)."""

    distribution: str
    command: QgisCommand
    profile: str
    profiles_root: Path
    profile_dir: Path
    plugins_dir: Path
    profile_kind: ProfileKind | None = None

    @property
    def selected_profile(self) -> QgisProfile:
        """Return the saved identity, including profiles saved before kinds."""
        root = self.profile_dir.parent
        kind = self.profile_kind
        if kind is None:
            kind = (
                ProfileKind.ISOLATED
                if root.parts[-2:] == (".qgsmith", "profiles")
                else ProfileKind.USER
            )
        return QgisProfile(
            self.profile, self.profile_dir, self.plugins_dir, kind, root
        )

    @classmethod
    def for_profile(
        cls, distribution: str, command: QgisCommand, profile: QgisProfile
    ) -> "QgisTarget":
        """Pair a validated runtime with a resolved profile."""
        return cls(
            distribution,
            command,
            profile.name,
            profile.profiles_root or profile.directory.parent,
            profile.directory,
            profile.plugins_directory,
            profile.kind,
        )

    def with_profile(self, profile: QgisProfile) -> "QgisTarget":
        """Return a target for a one-time profile override without writing."""
        return self.for_profile(self.distribution, self.command, profile)

    def profile_catalog(self, project_root: Path) -> ProfileCatalog:
        """Use a saved user root only if it matches the recorded identity."""
        selected = self.selected_profile
        root = selected.directory.parent
        if selected.kind is ProfileKind.ISOLATED:
            return ProfileCatalog(project_root=project_root)
        if root.name != "profiles" or self.profiles_root not in (
            root,
            root.parent,
        ):
            raise ProfileError(f"Invalid saved profile: {selected.directory}")
        return ProfileCatalog(root, project_root)

    def to_dict(self) -> dict[str, object]:
        return {
            "command": self.command.to_dict(),
            "profile": self.profile,
            **(
                {"profile_kind": self.profile_kind.value}
                if self.profile_kind
                else {}
            ),
            "profiles_root": str(self.profiles_root),
            "profile_dir": str(self.profile_dir),
            "plugins_dir": str(self.plugins_dir),
        }

    @classmethod
    def from_dict(
        cls, distribution: str, value: dict[str, object]
    ) -> "QgisTarget":
        command = value.get("command")
        legacy = value.get("environment")
        if command is None and isinstance(legacy, dict):
            command = legacy.get("command")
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
            if isinstance(command, dict):
                selected = QgisCommand.from_dict(command)
            else:
                raise ValueError("configure.json target has no QGIS command")
            raw_kind = value.get("profile_kind")
            kind = ProfileKind(raw_kind) if raw_kind is not None else None
        except ValueError as error:
            raise ConfigurationError(str(error)) from error
        return cls(
            distribution=distribution,
            command=selected,
            profile=str(value["profile"]),
            profiles_root=Path(str(value["profiles_root"])),
            profile_dir=Path(str(value["profile_dir"])),
            plugins_dir=Path(str(value["plugins_dir"])),
            profile_kind=kind,
        )


@dataclass(frozen=True)
class Configuration:
    """Persist installation preference and configured profile destinations."""

    targets: dict[str, QgisTarget] = field(default_factory=dict)
    active: str | None = None
    installation: QgisCommand | None = None

    @property
    def preferred_command(self) -> QgisCommand | None:
        """Return the saved choice, if setup or tools can reuse it."""
        if self.installation is not None:
            return self.installation
        target = (
            self.targets.get(self.active) if self.active is not None else None
        )
        return target.command if target else None

    @property
    def active_target(self) -> QgisTarget:
        """Require a uniquely selected, configured profile."""
        target = self.configured_target
        if target is not None:
            return target
        reason = (
            "No QGIS targets configured"
            if self.installation is None
            else "No configured profile for the selected QGIS installation"
        )
        raise ConfigurationError(
            f"{reason}; run `qgsmith project setup` first"
        )

    @property
    def configured_target(self) -> QgisTarget | None:
        """Return the matching profile target, if one has been configured.

        :raises ConfigurationError: If the saved targets do not identify a
            unique selection.
        """
        if self.installation is not None:
            return self.target_for(self.installation)
        if self.active is None and not self.targets:
            return None
        if self.active is None and len(self.targets) > 1:
            raise ConfigurationError(
                "Multiple configured targets; pass --qgis or run project setup"
            )
        key = (
            self.active
            if self.active is not None
            else next(iter(self.targets))
        )
        if key not in self.targets:
            raise ConfigurationError(
                f"Active QGIS target '{key}' is not in configure.json"
            )
        return self.targets[key]

    def to_dict(self) -> dict[str, object]:
        qgis: dict[str, object] = {
            "targets": {
                name: target.to_dict() for name, target in self.targets.items()
            },
        }
        if self.installation is not None:
            qgis["installation"] = self.installation.to_dict()
        return {
            "qgis": qgis,
            "active": self.active,
        }

    def target_for(self, command: QgisCommand) -> QgisTarget | None:
        """Find a saved profile by launcher and arguments."""
        matches = [
            target
            for target in self.targets.values()
            if same_command(target.command, command)
        ]
        if len(matches) > 1:
            raise ConfigurationError(
                "No unique configured profile for the selected QGIS "
                "installation; run `qgsmith project setup`"
            )
        return matches[0] if matches else None

    def with_target(self, target: QgisTarget) -> "Configuration":
        """Keep one profile per installation, even within a distribution."""
        key = target.distribution
        for name, saved in self.targets.items():
            if same_command(saved.command, target.command):
                key = name
                break
        else:
            index = 1
            while key in self.targets:
                index += 1
                key = f"{target.distribution}#{index}"
        return Configuration(
            targets={**self.targets, key: target},
            active=key,
            installation=target.command,
        )

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "Configuration":
        qgis_value = value.get("qgis")
        if not isinstance(qgis_value, dict):
            raise ConfigurationError("configure.json has no 'qgis' object")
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
            targets[name] = QgisTarget.from_dict(
                name.partition("#")[0], target_value
            )
        active = value.get("active")
        if active is not None and not isinstance(active, str):
            raise ConfigurationError(
                "configure.json 'active' must be a string or null"
            )
        installation = qgis_value.get("installation")
        if installation is not None and not isinstance(installation, dict):
            raise ConfigurationError(
                "configure.json qgis installation must be an object"
            )
        try:
            command = (
                QgisCommand.from_dict(installation)
                if installation is not None
                else None
            )
        except ValueError as error:
            raise ConfigurationError(str(error)) from error
        return cls(
            targets=targets,
            active=active,
            installation=command,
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
        """Check for saved configuration without following symlinks."""
        for path in (self._path.parent, self._path):
            try:
                info = path.lstat()
            except FileNotFoundError:
                return False
            if is_redirecting_entry(info):
                raise ConfigurationError(
                    f"QGIS configuration cannot use a symbolic link or "
                    f"junction: {path}"
                )
        return stat.S_ISREG(info.st_mode)

    def read(self) -> Configuration:
        if not self.exists():
            raise ConfigurationError(
                "No configure.json found; run `qgsmith project setup` first"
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
        if (
            not self.exists()
            or self._path.read_text(encoding="utf-8") != content
        ):
            self._writer.write(self._path, content)
        return self._path
