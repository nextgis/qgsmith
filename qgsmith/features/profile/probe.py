# SPDX-License-Identifier: GPL-2.0-or-later

"""Query QGIS profiles through the Python interpreter bundled with QGIS."""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import TemporaryDirectory

from qgsmith.features.qgis._environment import (
    probe_host_environment,
    runtime_environment,
)
from qgsmith.features.qgis.models import QgisEnvironment, QgisEnvironmentType


class QgisProfileError(RuntimeError):
    """Raised when QGIS profiles cannot be queried."""


class ProfileKind(str, Enum):
    """Distinguish a QGIS user profile from a project-local profile."""

    USER = "user"
    ISOLATED = "isolated"


@dataclass(frozen=True)
class QgisProfile:
    """Identify a profile by name, location and storage kind."""

    name: str
    directory: Path
    plugins_directory: Path
    kind: ProfileKind = ProfileKind.USER
    profiles_root: Path | None = None


@dataclass(frozen=True)
class QgisProfiles:
    """Profiles root and all profiles found inside it."""

    root: Path
    profiles: tuple[QgisProfile, ...]


_PROFILE_SCRIPT = """\
import json
import os
import sys

if sys.platform not in ("win32", "darwin"):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

from qgis.core import Qgis, QgsApplication, QgsUserProfileManager
from qgis.PyQt.QtCore import QSettings, QStandardPaths

# Match QGIS Desktop's location without initQgis(), which can create or
# update a profile even when the caller only wants to inspect the list.
def as_text(value):
    return value.decode() if isinstance(value, bytes) else value

qgs = QgsApplication([], False, "", "desktop")
if qgs.organizationName() != "NextGIS" and sys.argv[1] == "qgis":
    qgs.setOrganizationName(as_text(QgsApplication.QGIS_ORGANIZATION_NAME))
    qgs.setApplicationName(as_text(QgsApplication.QGIS_APPLICATION_NAME))
elif qgs.organizationName() != "NextGIS":
    qgs.setOrganizationName("NextGIS")
    qgs.setApplicationName("ngqgis")

location = QStandardPaths.StandardLocation.AppDataLocation
paths = QStandardPaths.standardLocations(location)
base = paths[0]
settings = os.environ.get("QGIS_GLOBAL_SETTINGS_FILE")
if not settings:
    settings = next(
        (os.path.join(path, "qgis_global_settings.ini") for path in paths
         if os.path.isfile(os.path.join(path, "qgis_global_settings.ini"))),
        "",
    )
if not settings:
    prefix = os.environ.get("QGIS_PREFIX_PATH")
    if prefix:
        QgsApplication.setPrefixPath(prefix, True)
    settings = os.path.join(
        QgsApplication.resolvePkgPath(), "resources",
        "qgis_global_settings.ini",
    )
configured = os.environ.get("QGIS_CUSTOM_CONFIG_PATH")
if configured is None and os.path.isfile(settings):
    configured = QSettings(settings, QSettings.Format.IniFormat).value(
        "core/profilesPath", "", type=str
    )
if configured:
    base = os.path.abspath(configured)
elif qgs.applicationName() in ("ngqgis-edge", "ngqgis-ltr"):
    channel = "Edge" if qgs.applicationName().endswith("edge") else "LTR"
    major = str(Qgis.QGIS_VERSION_INT // 10000)
    base = os.path.join(os.path.dirname(base), "QGIS", major, channel)

profiles_root = QgsUserProfileManager.resolveProfilesFolder(base)
manager = QgsUserProfileManager(profiles_root)
profiles = []
for name in manager.allProfiles():
    profile_dir = os.path.join(profiles_root, name)
    profiles.append({
        "name": name,
        "directory": profile_dir,
        "plugins_directory": os.path.join(profile_dir, "python", "plugins"),
    })
print(json.dumps({"root": profiles_root, "profiles": profiles}))
"""

_FLATPAK_PROFILE_SCRIPT = _PROFILE_SCRIPT.replace(
    'os.environ.get("QGIS_PREFIX_PATH")', '"/app"'
)


class QgisProfileProbe:
    """Run a small script inside QGIS Python to list profiles.

    Uses the Python executable associated with the QGIS runtime rather
    than starting QGIS itself, so it is faster and works for Flatpak,
    NextGIS and OSGeo4W alike.
    """

    def __init__(
        self,
        run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ):
        self._run = run or subprocess.run

    def probe(self, environment: QgisEnvironment) -> QgisProfiles:
        """Discover the user root without initializing a QGIS profile."""
        family = (
            "nextgis"
            if environment.environment_type
            in (
                QgisEnvironmentType.NEXTGIS,
                QgisEnvironmentType.NEXTGIS_FLATPAK,
            )
            else "qgis"
        )
        sandboxed = environment.environment_type in (
            QgisEnvironmentType.FLATPAK,
            QgisEnvironmentType.NEXTGIS_FLATPAK,
        )
        script = _FLATPAK_PROFILE_SCRIPT if sandboxed else _PROFILE_SCRIPT
        python = environment.python_command
        command = python.invocation("-s", "-B", "-c", script, family)
        if sandboxed:
            command = (*command[:2], "--cwd=/", *command[2:])
            env = probe_host_environment()
        else:
            env = runtime_environment(
                environment.command.executable,
                python.executable,
                prefix=environment.prefix,
                for_probe=True,
            )
            for variable in (
                "QGIS_CUSTOM_CONFIG_PATH",
                "QGIS_GLOBAL_SETTINGS_FILE",
            ):
                if path := env.get(variable):
                    env[variable] = str(Path(path).absolute())
        try:
            with TemporaryDirectory(prefix="qgsmith-profiles-") as cwd:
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
            raise QgisProfileError(
                f"Could not start QGIS Python: {error}"
            ) from error
        if result.returncode != 0:
            raise QgisProfileError(
                f"QGIS profile probe failed (exit {result.returncode}); "
                "check the selected QGIS installation"
            )
        return self.parse_output(result.stdout)

    @staticmethod
    def parse_output(output: str) -> QgisProfiles:
        for line in reversed(output.splitlines()):
            value = QgisProfileProbe._json_object(line)
            if value is None:
                continue
            parsed = QgisProfileProbe._profiles_from_value(value)
            if parsed is not None:
                return parsed
        raise QgisProfileError("QGIS did not return profile metadata")

    @staticmethod
    def _json_object(line: str) -> dict[str, object] | None:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    def _profiles_from_value(value: dict[str, object]) -> QgisProfiles | None:
        raw_profiles = value.get("profiles")
        raw_root = value.get("root")
        if not isinstance(raw_profiles, list) or not isinstance(raw_root, str):
            return None
        root = Path(raw_root)
        if (
            not root.is_absolute()
            or root.name != "profiles"
            or ".." in root.parts
        ):
            return None
        profiles = tuple(
            QgisProfileProbe._profile_from_item(item, root)
            for item in raw_profiles
        )
        valid = tuple(profile for profile in profiles if profile is not None)
        if len({profile.name for profile in valid}) != len(profiles):
            return None
        return QgisProfiles(root=root, profiles=valid)

    @staticmethod
    def _profile_from_item(item: object, root: Path) -> QgisProfile | None:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        directory = item.get("directory")
        plugins = item.get("plugins_directory")
        if not all(isinstance(x, str) for x in (name, directory, plugins)):
            return None
        if (
            not name
            or Path(name).name != name
            or name in (".", "..")
            or any(character in name for character in ("\\", "/", "\x00", ":"))
            or Path(directory) != root / name
            or Path(plugins) != root / name / "python" / "plugins"
        ):
            return None
        return QgisProfile(
            name=str(name),
            directory=Path(str(directory)),
            plugins_directory=Path(str(plugins)),
            profiles_root=root,
        )
