# SPDX-License-Identifier: GPL-2.0-or-later

import sys
from pathlib import Path
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Runtime annotations evaluate Qt types in unions during import. Sphinx's
# generic mock objects cannot participate in these Python type expressions.
qt_core = ModuleType("qgis.PyQt.QtCore")
for name in (
    "QCoreApplication",
    "QObject",
    "QTranslator",
    "QLocale",
    "QT_TR_NOOP",
    "QT_TRANSLATE_NOOP",
):
    setattr(qt_core, name, type(name, (), {"__module__": qt_core.__name__}))
sys.modules[qt_core.__name__] = qt_core

project = "qgsmith"
exclude_patterns = ["drafts/**"]
extensions = ["myst_parser", "sphinx.ext.autodoc"]
autodoc_mock_imports = ["qgis"]
autodoc_member_order = "bysource"
add_module_names = False
html_theme = "alabaster"
html_title = "QGIS plugin development with qgsmith"
html_sidebars = {"**": ["about.html", "navigation.html", "searchbox.html"]}
