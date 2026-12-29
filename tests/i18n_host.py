# SPDX-License-Identifier: GPL-2.0-or-later

"""Supply the QGIS module names in isolated tests with a chosen Qt binding."""

import sys
from types import ModuleType
from unittest.mock import Mock


def host_modules(qt: ModuleType) -> dict[str, ModuleType]:
    """Use explicit languages in Qt probes; only QGIS supplies a profile."""
    core = ModuleType("qgis.core")
    core.QgsApplication = Mock()
    core.QgsSettings = Mock()
    return {"qgis.core": core, "qgis.PyQt.QtCore": qt}


def install_host(qt: ModuleType) -> None:
    """Bind standalone probe imports for this subprocess only."""
    sys.modules.update(host_modules(qt))
