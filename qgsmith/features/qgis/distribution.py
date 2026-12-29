# SPDX-License-Identifier: GPL-2.0-or-later

import platform
import re
import subprocess
import sys
from enum import Enum
from pathlib import Path

from .models import QgisCandidate, QgisEnvironment, QgisEnvironmentType


def product_name(runtime: QgisCandidate | QgisEnvironment) -> str:
    """Identify the product and channel from the launcher or Flatpak ID."""
    name = (
        "NextGIS QGIS"
        if runtime.environment_type
        in (QgisEnvironmentType.NEXTGIS, QgisEnvironmentType.NEXTGIS_FLATPAK)
        else "QGIS"
    )
    command = runtime.command
    if command.flatpak_selector:
        label = command.arguments[-1]
    else:
        label = command.executable.name
        for parent in command.executable.parents:
            if parent.suffix == ".app":
                label = parent.stem
                break
    tokens = re.split(r"[. _-]", label.lower())
    if "ltr" in tokens:
        return f"{name} LTR"
    if "edge" in tokens:
        return f"{name} Edge"
    return name


def installation_source(item: QgisCandidate) -> str:
    """Report the packaging system only when the launcher has a known owner."""
    if item.command.flatpak_selector:
        return "Flatpak"
    if item.environment_type == QgisEnvironmentType.OSGEO4W:
        return "OSGeo4W"
    path = item.command.executable
    if sys.platform == "darwin" and "Cellar" in path.resolve().parts:
        return "Homebrew"
    if sys.platform == "linux" and path.is_file():
        try:
            release = platform.freedesktop_os_release()
            for tool, option in (
                ("pacman", "-Qqo"),
                ("dpkg-query", "-S"),
                ("rpm", "-qf"),
            ):
                manager = Path("/usr/bin") / tool
                if not manager.is_file():
                    continue
                result = subprocess.run(
                    [manager, option, path], capture_output=True, timeout=2
                )
                if result.returncode == 0 and result.stdout.strip():
                    return release["NAME"]
        except (OSError, subprocess.SubprocessError):
            pass
    return "Native"


class QgisDistribution(str, Enum):
    """Supported QGIS distributions."""

    VANILLA = "vanilla"
    NEXTGIS = "nextgis"
    VANILLA_FLATPAK = "vanilla-flatpak"
    NEXTGIS_FLATPAK = "nextgis-flatpak"


# QGIS distributions and the environment types they map to. Distribution
# names are user-facing (CLI --qgis), environment types come from
# discovery providers; both differ for vanilla QGIS ("vanilla" vs
# "native"/"osgeo4w").
_DISTRIBUTION_BY_TYPE = {
    "native": "vanilla",
    "osgeo4w": "vanilla",
    "flatpak": "vanilla-flatpak",
    "nextgis": "nextgis",
    "nextgis_flatpak": "nextgis-flatpak",
}


def environment_distribution(environment: QgisEnvironment) -> str:
    """Return the distribution name for a discovered environment."""
    return _DISTRIBUTION_BY_TYPE.get(
        environment.environment_type.value,
        environment.environment_type.value,
    )
