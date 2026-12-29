# SPDX-License-Identifier: GPL-2.0-or-later

from configparser import ConfigParser, Error
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.profile.probe import QgisProfile

from .autoload import PluginAutoload


@dataclass(frozen=True)
class ProfilePluginStatus:
    """Describe plugin files and autoload independently of live state."""

    path: Path
    installed: bool
    enabled: bool | None
    mode: str | None
    version: str | None

    @classmethod
    def read(
        cls,
        profile: QgisProfile,
        package: str,
        autoload: PluginAutoload | None,
    ) -> "ProfilePluginStatus":
        """Read the selected profile without loading or importing plugins."""
        path = profile.plugins_directory / package
        entrypoint = path / "__init__.py"
        metadata = path / "metadata.txt"
        installed = entrypoint.is_file() and metadata.is_file()
        return cls(
            path,
            installed,
            autoload.enabled() if autoload is not None else None,
            _installation_mode(path, entrypoint) if installed else None,
            _version(metadata) if installed else None,
        )


def _installation_mode(path: Path, entrypoint: Path) -> str:
    if path.is_symlink() or entrypoint.is_symlink():
        return "editable"
    return "copy"


def _version(metadata: Path) -> str | None:
    parser = ConfigParser(interpolation=None)
    try:
        with metadata.open(encoding="utf-8-sig") as stream:
            parser.read_file(stream)
    except (Error, UnicodeError, FileNotFoundError):
        return None
    return parser.get("general", "version", fallback=None)
