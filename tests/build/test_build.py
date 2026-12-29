# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import pytest

from qgsmith.features.build.builder import BuildError, PluginBuilder
from qgsmith.features.build.metadata import MetadataRenderer
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import MetadataError


def _write_pyproject(
    root: Path,
    *,
    name: str = "my-plugin",
    version: str = "0.1.0",
    extra: str = "",
) -> None:
    (root / "pyproject.toml").write_text(
        "[project]\n"
        f"name = {name!r}\n"
        f"version = {version!r}\n"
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
        "category = 'Web'\n"
        "\n"
        f"{extra}",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# readme\n", encoding="utf-8")
    (root / "LICENSE").write_text("license\n", encoding="utf-8")


def _project(tmp_path: Path) -> ProjectContext:
    _write_pyproject(tmp_path)
    source = tmp_path / "src" / "my_plugin"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "plugin.py").write_text("", encoding="utf-8")
    return ProjectContext(
        root=tmp_path,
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


def test_metadata_contains_required_fields(tmp_path: Path) -> None:
    project = _project(tmp_path)

    text = MetadataRenderer().render(project)

    assert "[general]" in text
    assert "name=my-plugin" in text
    assert "version=0.1.0" in text
    assert "author=Alice" in text
    assert "email=alice@example.com" in text
    assert "qgisMinimumVersion=3.40" in text
    assert "qgisMaximumVersion=4.99" in text
    assert "category=Web" in text
    assert "tags=qgis, test" in text


def test_metadata_rejects_missing_version(tmp_path: Path) -> None:
    project = _project(tmp_path)
    broken = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings={"name": project.name},
        qgsmith_settings=project.qgsmith_settings,
    )

    with pytest.raises(MetadataError, match="version"):
        MetadataRenderer().render(broken)


def test_metadata_rejects_missing_qgis_min_version(tmp_path: Path) -> None:
    project = _project(tmp_path)
    broken = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings=project.project_settings,
        qgsmith_settings={},
    )

    with pytest.raises(MetadataError, match="requires-qgis"):
        MetadataRenderer().render(broken)


def test_build_maps_python_sources_under_plugin_name(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)

    result = PluginBuilder(project).build()

    plugin_init = project.source_root / "__init__.py"
    plugin_module = project.source_root / "plugin.py"
    assert result.mapping[Path("my-plugin/__init__.py")] == plugin_init
    assert result.mapping[Path("my-plugin/plugin.py")] == plugin_module
    assert "name=my-plugin" in result.metadata
    assert "version=0.1.0" in result.metadata


def test_build_includes_readme_and_license(tmp_path: Path) -> None:
    project = _project(tmp_path)

    result = PluginBuilder(project).build()

    values = set(result.mapping)
    assert Path("my-plugin") / "README.md" in values
    assert Path("my-plugin") / "LICENSE" in values


def test_build_excludes_files_matching_exclude_patterns(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    generated = project.source_root / "_rc.py"
    generated.write_text("# generated\n", encoding="utf-8")
    with_exclusions = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings=project.project_settings,
        qgsmith_settings={
            **project.qgsmith_settings,
            "exclude-files": ["src/my_plugin/_rc.py"],
        },
    )

    result = PluginBuilder(with_exclusions).build()

    assert generated.absolute() not in result.mapping.values()


def test_build_includes_package_data(tmp_path: Path) -> None:
    project = _project(tmp_path)
    icons = project.source_root / "icons"
    icons.mkdir()
    (icons / "icon.svg").write_text("<svg/>", encoding="utf-8")
    with_data = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings=project.project_settings,
        qgsmith_settings={
            **project.qgsmith_settings,
            "build": {
                "files": [
                    {
                        "source": "src/my_plugin/icons/icon.svg",
                        "target": "icons/icon.svg",
                    }
                ]
            },
        },
    )

    result = PluginBuilder(with_data).build()

    assert (
        result.mapping[Path("my-plugin/icons/icon.svg")] == icons / "icon.svg"
    )


def test_build_collision_reports_both_sources_and_preserves_output(tmp_path):
    project = _project(tmp_path)
    output = BuildDirectory(project).build()[1] / "my-plugin"
    before = (output / "metadata.txt").read_bytes()
    forms = []
    for folder in ("a", "b"):
        form = project.source_root / folder / "settings.ui"
        form.parent.mkdir()
        form.touch()
        forms.append(form.relative_to(tmp_path).as_posix())
    project.qgsmith_settings["forms"] = {"output": "generated", "files": forms}

    with pytest.raises(BuildError) as failure:
        BuildDirectory(project).build()
    message = str(failure.value)
    assert "generated/ui_settings.py" in message
    assert all(origin in message for origin in forms)
    assert (output / "metadata.txt").read_bytes() == before
    assert not (output / "generated").exists()


def test_build_reports_missing_lrelease(tmp_path: Path, monkeypatch) -> None:
    project = _project(tmp_path)
    ts = project.root / "src" / "my_plugin" / "i18n" / "ru.ts"
    ts.parent.mkdir(parents=True)
    ts.write_text('<TS version="2.1" language="ru"/>', encoding="utf-8")
    with_translations = ProjectContext(
        root=project.root,
        name=project.name,
        source_root=project.source_root,
        project_settings=project.project_settings,
        qgsmith_settings={
            **project.qgsmith_settings,
            "i18n": {"files": ["src/my_plugin/i18n/*.ts"]},
        },
    )

    import subprocess

    def fake_run(*args, **kwargs):
        raise FileNotFoundError("lrelease")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(BuildError, match="lrelease"):
        PluginBuilder(with_translations).build()


def test_build_excludes_tests_for_root_layout(tmp_path: Path) -> None:
    root = tmp_path / "my-plugin"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "test_plugin.py").write_text("", encoding="utf-8")
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "plugin.py").write_text("", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        "[project]\n"
        "name = 'my-plugin'\n"
        "version = '0.1.0'\n"
        "description = 'A test plugin'\n"
        "authors = [{ name = 'Alice', email = 'alice@example.com' }]\n"
        "\n"
        "[tool.qgsmith]\n"
        "display-name = 'my-plugin'\n"
        "description = 'A test plugin'\n"
        "about = 'Details'\n"
        "requires-qgis = '>=3.40,<5'\n"
        "category = 'Web'\n"
        "exclude-files = ['tests/**']\n",
        encoding="utf-8",
    )
    project = ProjectContext(
        root=root,
        name="my-plugin",
        source_root=root,
        project_settings={
            "name": "my-plugin",
            "keywords": ["qgis", "test"],
            "version": "0.1.0",
            "description": "A test plugin",
            "authors": [{"name": "Alice", "email": "alice@example.com"}],
        },
        qgsmith_settings={
            "display-name": "my-plugin",
            "description": "A test plugin",
            "about": "Details",
            "requires-qgis": ">=3.40,<5",
            "category": "Web",
            "exclude-files": ["tests/**"],
        },
    )

    result = PluginBuilder(project).build()

    values = set(result.mapping)
    assert Path("my-plugin") / "tests" / "__init__.py" not in values
    assert Path("my-plugin") / "tests" / "test_plugin.py" not in values
    assert Path("my-plugin") / "__init__.py" in values
    assert Path("my-plugin") / "plugin.py" in values
