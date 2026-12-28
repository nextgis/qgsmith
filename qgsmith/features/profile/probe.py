"""Query QGIS profiles through the Python interpreter bundled with QGIS."""

import json
import os
import platform
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.qgis.models import QgisEnvironment


class QgisProfileError(RuntimeError):
    """Raised when QGIS profiles cannot be queried."""


@dataclass(frozen=True)
class QgisProfile:
    """One QGIS user profile discovered in the runtime."""

    name: str
    directory: Path
    plugins_directory: Path


@dataclass(frozen=True)
class QgisProfiles:
    """Profiles root and all profiles found inside it."""

    root: Path
    profiles: tuple[QgisProfile, ...]

    def by_name(self, name: str) -> QgisProfile:
        for profile in self.profiles:
            if profile.name == name:
                return profile
        available = ", ".join(profile.name for profile in self.profiles)
        raise QgisProfileError(
            f"QGIS profile '{name}' not found; available: {available}"
        )


_PROFILE_SCRIPT = """\
import json
import os

from qgis.core import QgsApplication, QgsUserProfileManager

prefix = os.environ.get("QGIS_PREFIX_PATH")
if prefix:
    QgsApplication.setPrefixPath(prefix, True)
qgs = QgsApplication([], False)
qgs.initQgis()
try:
    default_profile_path = QgsApplication.qgisSettingsDirPath()
    profiles_root = os.path.dirname(
        os.path.dirname(default_profile_path.rstrip("/\\\\"))
    )
    manager = QgsUserProfileManager(profiles_root)
    profiles = []
    for name in manager.allProfiles():
        profile = manager.profileForName(name)
        profile_dir = profile.folder()
        profiles.append({
            "name": name,
            "directory": profile_dir,
            "plugins_directory": os.path.join(
                profile_dir, "python", "plugins"
            ),
        })
    print(json.dumps({"root": profiles_root, "profiles": profiles}))
finally:
    qgs.exitQgis()
"""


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
        command = environment.python_command.invocation("-c", _PROFILE_SCRIPT)
        # OSGeo4W/standalone Python needs QGIS_PREFIX_PATH to find QGIS
        # libs when started directly (without python-qgis.bat). Flatpak
        # and Unix resolve them on their own, and setdefault keeps any
        # value already present in the caller's environment.
        env = os.environ.copy()
        if platform.system() not in ("Windows", "Darwin"):
            env.setdefault("QT_QPA_PLATFORM", "offscreen")
        env.setdefault("QGIS_PREFIX_PATH", str(environment.prefix))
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
        profiles = tuple(
            profile
            for item in raw_profiles
            if (profile := QgisProfileProbe._profile_from_item(item))
            is not None
        )
        return QgisProfiles(root=Path(raw_root), profiles=profiles)

    @staticmethod
    def _profile_from_item(item: object) -> QgisProfile | None:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        directory = item.get("directory")
        plugins = item.get("plugins_directory")
        if not all(isinstance(x, str) for x in (name, directory, plugins)):
            return None
        return QgisProfile(
            name=str(name),
            directory=Path(str(directory)),
            plugins_directory=Path(str(plugins)),
        )
