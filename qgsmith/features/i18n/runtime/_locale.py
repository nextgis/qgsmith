# SPDX-License-Identifier: GPL-2.0-or-later

"""Resolve the QGIS interface locale, including the regional suffix."""

from qgis.core import QgsApplication, QgsSettings
from qgis.PyQt.QtCore import QLocale


def interface_language() -> str:
    """Return the QGIS interface locale with underscores and region intact.

    Without an active translation (notably in ``qgis_process``), honor the
    profile override or use the system locale. The C locale maps to English.
    """
    app = QgsApplication.instance()
    language = app.translation() if isinstance(app, QgsApplication) else ""

    # QgsApplication.locale() can discard the region, even for en_GB.
    if not language:
        settings = QgsSettings()
        if settings.value("locale/overrideFlag", False, type=bool):
            language = settings.value("locale/userLocale", "", type=str)
        else:
            language = QLocale.system().name()

    language = (language or QgsApplication.locale() or "en").replace("-", "_")

    return "en" if language.lower() == "c" else language
