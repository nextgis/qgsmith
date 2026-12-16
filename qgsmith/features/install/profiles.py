"""Resolve QGIS profile directories for each supported distribution."""

import configparser
import os
import platform
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class QgisDistribution(str, Enum):
    """Supported QGIS distributions."""

    VANILLA = "vanilla"
    NEXTGIS = "nextgis"
    VANILLA_FLATPAK = "vanilla-flatpak"
    NEXTGIS_FLATPAK = "nextgis-flatpak"


class ProfileError(RuntimeError):
    """Raised when a QGIS profile directory cannot be resolved."""


@dataclass(frozen=True)
class ProfileResolver:
    """Locate the ``profiles`` directory for a QGIS distribution.

    QGIS stores per-profile data under ``<profiles>/<profile>/`` where
    ``<profiles>`` depends on the distribution, the OS and (for Flatpak)
    on the sandbox data directory. The resolver only inspects the
    filesystem; it never creates or modifies anything.
    """

    system: str | None = None
    home: Path | None = None
    appdata: Path | None = None

    def profiles_directory(
        self, distribution: QgisDistribution
    ) -> Path:
        """Return the directory that contains one subdirectory per profile."""
        system = self.system or platform.system()
        home = self.home or Path.home()
        relative = self._relative_profiles_path(distribution, system, home)
        if system == "Windows":
            appdata = self.appdata or Path(
                os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))
            )
            return appdata / relative
        if system == "Darwin":
            return home / "Library" / "Application Support" / relative
        return home / relative

    def resolve(
        self,
        distribution: QgisDistribution,
        profile: str | None = None,
        *,
        isatty: bool = False,
    ) -> Path:
        """Return one profile directory, prompting only when interactive."""
        profiles_path = self.profiles_directory(distribution)
        if not profiles_path.is_dir():
            raise ProfileError(
                f"QGIS profiles directory not found: {profiles_path}"
            )
        if profile is not None:
            return self._existing_profile(profiles_path, profile)
        profiles = sorted(
            path.name for path in profiles_path.iterdir() if path.is_dir()
        )
        if not profiles:
            raise ProfileError(f"No QGIS profiles found in {profiles_path}")
        if len(profiles) == 1:
            return profiles_path / profiles[0]
        default = self._default_profile(profiles_path)
        if not isatty:
            available = ", ".join(profiles)
            hint = (
                f" (default is '{default}')" if default in profiles else ""
            )
            raise ProfileError(
                "Multiple QGIS profiles found; pass --profile with one of: "
                f"{available}{hint}"
            )
        return self._prompt_profile(profiles_path, profiles, default)

    @staticmethod
    def _relative_profiles_path(
        distribution: QgisDistribution, system: str, home: Path
    ) -> Path:
        if distribution in (
            QgisDistribution.VANILLA,
            QgisDistribution.VANILLA_FLATPAK,
        ):
            qgis_root = Path("QGIS") / "QGIS4" / "profiles"
        elif distribution in (
            QgisDistribution.NEXTGIS,
            QgisDistribution.NEXTGIS_FLATPAK,
        ):
            qgis_root = Path("NextGIS") / "ngqgis" / "profiles"
        else:
            raise ProfileError(f"Unknown QGIS distribution: {distribution}")
        if distribution is QgisDistribution.VANILLA_FLATPAK:
            return Path(".var/app/org.qgis.qgis/data") / qgis_root
        if distribution is QgisDistribution.NEXTGIS_FLATPAK:
            return Path(".var/app/com.nextgis.ngqgis/data") / qgis_root
        return qgis_root

    @staticmethod
    def _existing_profile(profiles_path: Path, profile: str) -> Path:
        candidate = profiles_path / profile
        if not candidate.is_dir():
            raise ProfileError(
                f"QGIS profile '{profile}' not found in {profiles_path}"
            )
        return candidate

    @staticmethod
    def _default_profile(profiles_path: Path) -> str | None:
        ini_path = profiles_path / "profiles.ini"
        if not ini_path.is_file():
            return None
        parser = configparser.ConfigParser()
        parser.read(ini_path)
        return parser.get("core", "defaultProfile", fallback=None)

    @staticmethod
    def _prompt_profile(
        profiles_path: Path, profiles: list[str], default: str | None
    ) -> Path:
        print(f":: {len(profiles)} QGIS profiles found:")
        for index, name in enumerate(profiles, start=1):
            marker = " [default]" if name == default else ""
            print(f"{index:2} {name}{marker}")
        try:
            answer = input(":: Choose QGIS profile: ").strip()
        except EOFError as error:
            raise ProfileError("Could not select a QGIS profile") from error
        if answer == "" and default in profiles:
            return profiles_path / default
        if answer.isdecimal():
            index = int(answer) - 1
            if 0 <= index < len(profiles):
                return profiles_path / profiles[index]
        raise ProfileError(f"Invalid profile selection: {answer!r}")
