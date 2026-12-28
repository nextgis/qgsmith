from enum import Enum

from .models import QgisEnvironment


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
