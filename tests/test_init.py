from pathlib import Path

import pytest
from tomlkit import parse

from qgsmith.features.scaffold.initializer import (
    CreateOptions,
    InitError,
    ProjectInitializer,
)


def test_create_minimal_project(tmp_path: Path) -> None:
    root = tmp_path / "my-plugin"

    ProjectInitializer().initialize(root, CreateOptions(name="my-plugin"))

    assert (root / "pyproject.toml").is_file()
    assert (root / "README.md").is_file()
    assert (root / "LICENSE").is_file()
    assert (root / ".gitignore").is_file()
    assert (root / "src" / "my_plugin" / "__init__.py").is_file()
    assert (root / "src" / "my_plugin" / "plugin.py").is_file()
    assert not (root / "tests").exists()


def test_pyproject_contains_project_and_qgsmith_sections(
    tmp_path: Path,
) -> None:
    root = tmp_path / "my-plugin"
    ProjectInitializer().initialize(
        root,
        CreateOptions(
            name="my-plugin",
            qgis_min_version="3.40",
            qgis_max_version="4.99",
        ),
    )

    data = parse((root / "pyproject.toml").read_text(encoding="utf-8"))

    assert data["project"]["name"] == "my-plugin"
    assert data["project"]["version"] == "0.1.0"
    assert data["tool"]["qgsmith"]["qgis-min-version"] == "3.40"
    assert data["tool"]["qgsmith"]["qgis-max-version"] == "4.99"
    assert data["tool"]["hatch"]["build"]["targets"]["wheel"][
        "packages"
    ] == ["src/my_plugin"]


def test_with_tests_adds_pytest_scaffold(tmp_path: Path) -> None:
    root = tmp_path / "my-plugin"
    ProjectInitializer().initialize(
        root, CreateOptions(name="my-plugin", with_tests=True)
    )

    assert (root / "tests" / "__init__.py").is_file()
    assert (root / "tests" / "test_plugin.py").is_file()
    data = parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pytest" in data["project"]["optional-dependencies"]["dev"]


def test_initialize_refuses_existing_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n", encoding="utf-8"
    )

    with pytest.raises(InitError, match="already exists"):
        ProjectInitializer().initialize(
            tmp_path, CreateOptions(name="my-plugin")
        )


def test_force_overwrites_generated_files(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("old\n", encoding="utf-8")

    ProjectInitializer().initialize(
        tmp_path, CreateOptions(name="my-plugin", force=True)
    )

    assert "my-plugin" in (tmp_path / "pyproject.toml").read_text(
        encoding="utf-8"
    )


def test_rejects_invalid_package_name(tmp_path: Path) -> None:
    with pytest.raises(InitError, match="package name"):
        ProjectInitializer().initialize(
            tmp_path, CreateOptions(name="123-bad")
        )


def test_package_init_defines_class_factory(tmp_path: Path) -> None:
    root = tmp_path / "my-plugin"
    ProjectInitializer().initialize(root, CreateOptions(name="my-plugin"))

    init_source = (root / "src" / "my_plugin" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert "def classFactory(iface)" in init_source
    assert "from .plugin import Plugin" in init_source


def test_plugin_module_defines_init_gui_and_unload(tmp_path: Path) -> None:
    root = tmp_path / "my-plugin"
    ProjectInitializer().initialize(root, CreateOptions(name="my-plugin"))

    plugin_source = (root / "src" / "my_plugin" / "plugin.py").read_text(
        encoding="utf-8"
    )
    assert "class Plugin:" in plugin_source
    assert "def initGui" in plugin_source
    assert "def unload" in plugin_source


def test_layout_root_places_package_at_project_root(tmp_path: Path) -> None:
    ProjectInitializer().initialize(
        tmp_path, CreateOptions(name="my-plugin", layout="root")
    )

    assert (tmp_path / "__init__.py").is_file()
    assert (tmp_path / "plugin.py").is_file()
    assert not (tmp_path / "src").exists()


def test_unknown_layout_raises(tmp_path: Path) -> None:
    with pytest.raises(InitError, match="layout"):
        ProjectInitializer().initialize(
            tmp_path, CreateOptions(name="my-plugin", layout="flat")
        )
