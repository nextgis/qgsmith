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
version = "0.1.0"
readme = "README.md"
license = { file = "LICENSE" }
requires-python = ">=3.10"
authors = [{ name = "TODO", email = "todo@example.com" }]
dependencies = []

[project.optional-dependencies]
dev = ["pytest", "ruff", "pre-commit"]

[tool.qgsmith]
display-name = "$project_name"
description = "QGIS plugin $project_name"
about = "TODO: Describe the plugin's main features."
requires-qgis = ">=$qgis_min_version,<=$qgis_max_version"
exclude-files = [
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


def classFactory(iface):  # noqa: N802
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
        self.iface = iface

    def initGui(self):  # noqa: N802
        """Add plugin actions and widgets to the QGIS interface."""

    def unload(self):
        """Remove plugin actions and widgets from the QGIS interface."""
''')

    TESTS_INIT = Template('''\
"""Test package for $project_name."""
''')

    TEST_PLUGIN = Template('''\
"""Smoke tests for $project_name."""

from $package_name import classFactory
from $package_name.plugin import Plugin


class _FakeIface:
    """Stand-in for ``QgisInterface``."""


def test_class_factory_returns_plugin_bound_to_iface():
    """``classFactory`` should return a plugin wired to the given iface."""
    iface = _FakeIface()

    plugin = classFactory(iface)

    assert isinstance(plugin, Plugin)
    assert plugin.iface is iface
''')
