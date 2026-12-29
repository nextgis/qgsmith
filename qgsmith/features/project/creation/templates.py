# SPDX-License-Identifier: GPL-2.0-or-later

"""Template strings for the scaffolded plugin project.

Every template uses :class:`string.Template` so substitutions are explicit
and safe for arbitrary user-provided names. Only ``$`` is special.
"""

from string import Template


class Templates:
    """Immutable template strings used by :class:`ProjectInitializer`."""

    PYPROJECT = Template("""\
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "$project_name"
version = $version
readme = "README.md"
license = { file = "LICENSE" }
requires-python = ">=3.10"
authors = [{ name = $author, email = $email }]
dependencies = []

[project.optional-dependencies]
dev = ["pytest", "ruff", "pre-commit"]

[tool.qgsmith]
display-name = $display_name
description = $description
about = $about
requires-qgis = $requires_qgis
${plugin_flags}exclude-files = [
    "tests/**",
]

[tool.qgsmith.build]
source = "$source"

[tool.hatch.build.targets.wheel]
packages = $packages

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = $pythonpath
""")

    README = Template("""\
# $project_name

A QGIS plugin.

## Requirements

- QGIS $qgis_min_version or newer
- Python 3.10+

## Development

Install the development environment:

    uv sync

Select an existing QGIS installation and profile:

    qgsmith project setup

Install the plugin into the selected QGIS profile in editable mode:

    qgsmith plugin install --editable

Package a release zip for the QGIS plugin repository or CI:

    qgsmith package build

## License

GNU General Public License v2.0 or later. See `LICENSE`.
""")

    GITIGNORE = Template("""\
__pycache__/
*.py[cod]
*.egg-info/
.venv/
build/
dist/
.pytest_cache/
.ruff_cache/
.qgsmith/
""")

    LICENSE = Template("""\
SPDX-License-Identifier: GPL-2.0-or-later

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 2 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program; if not, see <https://www.gnu.org/licenses/>.
""")

    PACKAGE_INIT = Template('''\
"""$project_name QGIS plugin package."""


def classFactory(iface):
    """Return the plugin instance bound to the given QGIS interface."""
    from .plugin import Plugin

    return Plugin(iface)
''')

    PLUGIN = Template('''\
"""QGIS plugin implementation for $project_name."""


class Plugin:
    """QGIS plugin entry point created by ``classFactory``."""

    def __init__(self, iface):
        """Remember the QGIS interface passed by QGIS."""
        self._iface = iface

    def initGui(self):
        """Add plugin actions and widgets to the QGIS interface."""

    def unload(self):
        """Remove plugin actions and widgets from the QGIS interface."""
''')

    PROCESSING_PLUGIN = Template('''\
"""Register the plugin's Processing provider."""

from qgis.core import QgsApplication

from .processing_provider import Provider


class Plugin:
    """Manage provider registration in QGIS Desktop and qgis_process."""

    def __init__(self, iface):
        self._iface = iface
        self._provider = None

    def initGui(self):
        self.initProcessing()

    def initProcessing(self):
        if self._provider is not None:
            return
        provider = Provider()
        if not QgsApplication.processingRegistry().addProvider(provider):
            raise RuntimeError("Could not register $provider_id provider")
        self._provider = provider

    def unload(self):
        if self._provider is not None:
            QgsApplication.processingRegistry().removeProvider(self._provider)
            self._provider = None
''')

    PROCESSING_PROVIDER = Template('''\
"""Provide an example algorithm that measures the length of a string."""

from qgis.core import (
    QgsProcessingAlgorithm,
    QgsProcessingOutputNumber,
    QgsProcessingParameterString,
    QgsProcessingProvider,
)


class Provider(QgsProcessingProvider):
    def id(self):
        return "$provider_id"

    def name(self):
        return $display_name_literal

    def loadAlgorithms(self):
        self.addAlgorithm(TextLength())


class TextLength(QgsProcessingAlgorithm):
    def name(self):
        return "text_length"

    def displayName(self):
        return "Text length"

    def createInstance(self):
        return TextLength()

    def initAlgorithm(self, configuration=None):
        self.addParameter(QgsProcessingParameterString("TEXT", "Input text"))
        self.addOutput(QgsProcessingOutputNumber("LENGTH", "Text length"))

    def processAlgorithm(self, parameters, context, feedback):
        text = self.parameterAsString(parameters, "TEXT", context)
        return {"LENGTH": len(text)}
''')

    DOCK_PLUGIN = Template('''\
"""Add a dock panel to the QGIS main window."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDockWidget, QLabel


class Plugin:
    """Own the dock and its plugin menu entry."""

    def __init__(self, iface):
        self._iface = iface
        self._dock = None
        self._title = $display_name_literal

    def initGui(self):
        if self._dock is not None:
            return
        dock = QDockWidget(self._title, self._iface.mainWindow())
        dock.setObjectName("$package_name.dock")
        dock.setWidget(QLabel(self._title, dock))
        self._iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self._iface.addPluginToMenu(self._title, dock.toggleViewAction())
        self._dock = dock

    def unload(self):
        if self._dock is None:
            return
        action = self._dock.toggleViewAction()
        self._iface.removePluginMenu(self._title, action)
        self._iface.removeDockWidget(self._dock)
        self._dock.close()
        self._dock.deleteLater()
        self._dock = None
''')

    DIALOG_PLUGIN = Template('''\
"""Open a dialog from the QGIS Plugins menu."""

from qgis.PyQt.QtWidgets import (
    QAction,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
)


class Plugin:
    """Own the plugin menu action and the modeless dialog it opens."""

    def __init__(self, iface):
        self._iface = iface
        self._action = None
        self._dialog = None
        self._title = $display_name_literal

    def initGui(self):
        if self._action is not None:
            return
        action = QAction(self._title, self._iface.mainWindow())
        action.triggered.connect(self._show_dialog)
        self._iface.addPluginToMenu(self._title, action)
        self._action = action

    def unload(self):
        if self._action is not None:
            self._action.triggered.disconnect(self._show_dialog)
            self._iface.removePluginMenu(self._title, self._action)
            self._action.deleteLater()
            self._action = None
        if self._dialog is not None:
            self._dialog.close()
            self._dialog.deleteLater()
            self._dialog = None

    def _show_dialog(self):
        if self._dialog is None:
            dialog = QDialog(self._iface.mainWindow())
            dialog.setWindowTitle(self._title)
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel(self._title, dialog))
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            self._dialog = dialog
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()
''')

    PLUGINS = {
        "minimal": {"plugin.py": PLUGIN},
        "processing": {
            "plugin.py": PROCESSING_PLUGIN,
            "processing_provider.py": PROCESSING_PROVIDER,
        },
        "dock": {"plugin.py": DOCK_PLUGIN},
        "dialog": {"plugin.py": DIALOG_PLUGIN},
    }

    TESTS_INIT = Template('''\
"""Test package for $project_name."""
''')

    TEST_PLUGIN = Template('''\
"""Smoke tests for $project_name."""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / $source_path_literal


@pytest.mark.parametrize("filename", $source_files_literal)
def test_plugin_sources_are_present_and_valid_python(filename):
    path = SOURCE / filename
    assert path.is_file(), f"Missing plugin source: {path}"
    compile(path.read_bytes(), str(path), "exec")


def test_class_factory_creates_plugin(monkeypatch):
    if $requires_qgis_runtime:
        pytest.importorskip("qgis.core")
    # Support both layouts and checkout directories that are not Python names.
    package_name = "_qgsmith_smoke_$package_name"
    spec = spec_from_file_location(package_name, SOURCE / "__init__.py")
    module = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, package_name, module)
    spec.loader.exec_module(module)

    iface = object()
    try:
        plugin = module.classFactory(iface)
        assert plugin._iface is iface
        assert not hasattr(plugin, "iface")
    finally:
        for name in tuple(sys.modules):
            if name.startswith(package_name + "."):
                sys.modules.pop(name)
''')
