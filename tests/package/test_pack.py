# SPDX-License-Identifier: GPL-2.0-or-later

import zipfile
from pathlib import Path

import pytest

from qgsmith.features.package.packager import (
    PackError,
    PackOptions,
    PluginPackager,
)
from qgsmith.features.project.context import ProjectContext


def _project(tmp_path: Path) -> ProjectContext:
    root = tmp_path / "plugin"
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        "[project]\n"
        "name = 'my-plugin'\n"
        "version = '0.1.0'\n"
        "keywords = ['qgis', 'test']\n"
        "readme = 'README.md'\n"
        "license = { file = 'LICENSE' }\n"
        "authors = [{ name = 'Alice', email = 'alice@example.com' }]\n"
        "\n"
        "[tool.qgsmith]\n"
        "display-name = 'my-plugin'\n"
        "description = 'A test plugin'\n"
        "about = 'Details'\n"
        "requires-qgis = '>=3.40,<5'\n"
        "category = 'Web'\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# readme\n", encoding="utf-8")
    (root / "LICENSE").write_text("license\n", encoding="utf-8")
    source = root / "src" / "my_plugin"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "plugin.py").write_text("", encoding="utf-8")
    return ProjectContext(
        root=root,
        name="my-plugin",
        source_root=source,
        project_settings={
            "name": "my-plugin",
            "keywords": ["qgis", "test"],
            "version": "0.1.0",
            "description": "A test plugin",
            "readme": "README.md",
            "license": {"file": "LICENSE"},
            "authors": [{"name": "Alice", "email": "alice@example.com"}],
        },
        qgsmith_settings={
            "display-name": "my-plugin",
            "description": "A test plugin",
            "about": "Details",
            "requires-qgis": ">=3.40,<5",
            "category": "Web",
        },
    )


def test_pack_creates_named_zip_in_dist(tmp_path: Path) -> None:
    project = _project(tmp_path)

    archive = PluginPackager(project).pack()

    assert archive == project.root / "dist" / "my-plugin-0.1.0.zip"
    assert archive.is_file()


def test_pack_contains_plugin_directory_and_metadata(tmp_path: Path) -> None:
    project = _project(tmp_path)

    archive = PluginPackager(project).pack()
    with zipfile.ZipFile(archive) as zip_file:
        names = set(zip_file.namelist())
        metadata = zip_file.read("my-plugin/metadata.txt").decode("utf-8")

    assert "my-plugin/__init__.py" in names
    assert "my-plugin/plugin.py" in names
    assert "my-plugin/metadata.txt" in names
    assert "my-plugin/README.md" in names
    assert "my-plugin/LICENSE" in names
    assert "name=my-plugin" in metadata
    assert "version=0.1.0" in metadata


def test_pack_excludes_project_metadata_and_tests(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project.root / "tests").mkdir()
    (project.root / "tests" / "test_x.py").write_text("", encoding="utf-8")
    (project.root / "src" / "my_plugin" / "__pycache__").mkdir()
    (project.root / "src" / "my_plugin" / "__pycache__" / "x.pyc").write_text(
        "", encoding="utf-8"
    )

    archive = PluginPackager(project).pack()
    with zipfile.ZipFile(archive) as zip_file:
        names = set(zip_file.namelist())

    assert not any(name.startswith("my-plugin/tests/") for name in names)
    assert not any("__pycache__" in name for name in names)
    assert "my-plugin/pyproject.toml" not in names


def test_pack_uses_custom_output_directory(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "custom-output"

    archive = PluginPackager(project).pack(PackOptions(output=output))

    assert archive == output / "my-plugin-0.1.0.zip"
    assert archive.is_file()


def test_pack_removes_staging_directory_by_default(tmp_path: Path) -> None:
    project = _project(tmp_path)

    PluginPackager(project).pack()

    staging = project.root / "dist" / ".my-plugin-build"
    assert not staging.exists()


def test_pack_preserves_shared_build_directory(tmp_path: Path) -> None:
    project = _project(tmp_path)

    PluginPackager(project).pack()

    staging = project.root / "build"
    assert (staging / "my-plugin" / "metadata.txt").is_file()


def test_pack_keeps_unmanaged_files_out_of_zip_and_removes_stale_payload(
    tmp_path,
):
    project = _project(tmp_path)
    packager = PluginPackager(project)
    packager.pack()
    build = project.root / "build/my-plugin"
    unmanaged = build / "notes.txt"
    unmanaged.write_text("user notes")
    (project.source_root / "plugin.py").unlink()

    with zipfile.ZipFile(packager.pack()) as archive:
        assert "my-plugin/plugin.py" not in archive.namelist()
        assert "my-plugin/notes.txt" not in archive.namelist()
    assert not (build / "plugin.py").exists()
    assert unmanaged.read_text() == "user notes"


def test_pack_requires_version(tmp_path: Path) -> None:
    project = _project(tmp_path)
    no_version = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings={
            "name": "my-plugin",
            "keywords": ["qgis", "test"],
            "description": "A test plugin",
            "authors": [{"name": "Alice", "email": "alice@example.com"}],
        },
        qgsmith_settings=project.qgsmith_settings,
    )

    with pytest.raises(PackError, match="version"):
        PluginPackager(no_version).pack()
