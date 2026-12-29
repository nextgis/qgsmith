# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import pytest
from tomlkit import parse

from qgsmith.features.project.creation.initializer import (
    CreateOptions,
    InitError,
    ProjectInitializer,
)


def test_layout_src_uses_src_package(tmp_path: Path) -> None:
    ProjectInitializer().initialize(
        tmp_path, CreateOptions(name="my-plugin", layout="src")
    )

    assert (tmp_path / "src" / "my_plugin" / "__init__.py").is_file()
    data = parse((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/my_plugin"
    ]
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == ["src"]


def test_layout_root_uses_package_at_project_root(tmp_path: Path) -> None:
    ProjectInitializer().initialize(
        tmp_path, CreateOptions(name="my-plugin", layout="root")
    )

    assert (tmp_path / "__init__.py").is_file()
    assert not (tmp_path / "src").exists()
    data = parse((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "."
    ]
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == [".."]


def test_layout_flat_places_import_package_next_to_toml(tmp_path: Path):
    ProjectInitializer().initialize(
        tmp_path, CreateOptions(name="my-plugin", layout="flat")
    )
    assert (tmp_path / "my_plugin/__init__.py").is_file()
    assert not (tmp_path / "__init__.py").exists()
    assert not (tmp_path / "src").exists()
    tool = parse((tmp_path / "pyproject.toml").read_text())["tool"]
    assert tool["qgsmith"]["build"]["source"] == "my_plugin"
    assert tool["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "my_plugin"
    ]
    assert tool["pytest"]["ini_options"]["pythonpath"] == ["."]


def test_unknown_layout_raises(tmp_path: Path) -> None:
    with pytest.raises(InitError, match="layout"):
        ProjectInitializer().initialize(
            tmp_path, CreateOptions(name="my-plugin", layout="unknown")
        )
