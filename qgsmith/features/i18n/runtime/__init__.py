# SPDX-License-Identifier: GPL-2.0-or-later

"""Public translation API for QGIS plugins."""

from qgis.PyQt.QtCore import QT_TR_NOOP, QT_TRANSLATE_NOOP

from ._locale import interface_language
from ._markers import (
    QT_TRANSLATE_N_NOOP3,
    QT_TRANSLATE_NOOP3,
    QT_TRID_N_NOOP,
    QT_TRID_NOOP,
    qtTr,
    qtTranslate,
    qtTrId,
)
from ._runtime import Translations

__all__ = [
    "QT_TR_NOOP",
    "QT_TR_N_NOOP",
    "QT_TRANSLATE_NOOP",
    "QT_TRANSLATE_N_NOOP",
    "QT_TRANSLATE_NOOP3",
    "QT_TRANSLATE_N_NOOP3",
    "QT_TRID_NOOP",
    "QT_TRID_N_NOOP",
    "qtTr",
    "qtTrId",
    "qtTranslate",
    "Translations",
    "interface_language",
    "__version__",
]

__version__ = "1.2.0"

QT_TR_N_NOOP = QT_TR_NOOP
QT_TRANSLATE_N_NOOP = QT_TRANSLATE_NOOP
