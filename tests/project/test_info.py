# SPDX-License-Identifier: GPL-2.0-or-later

import json
from configparser import ConfigParser
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.build.metadata import MetadataRenderer
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.qgis.models import QgisCommand


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _snapshot(root: Path) -> dict[Path, bytes | None]:
    return {
        path.relative_to(root): path.read_bytes() if path.is_file() else None
        for path in root.rglob("*")
    }


def test_info_reports_project_from_explicit_root_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    root = tmp_path / "my plugin"
    source = root / "src/maps"
    source.mkdir(parents=True)
    (source / "__init__.py").touch()
    (source / "settings.ui").touch()
    (source / "icon.svg").write_text("<svg/>", encoding="utf-8")
    (source / "icons.qrc").write_text(
        "<RCC><qresource><file>icon.svg</file></qresource></RCC>",
        encoding="utf-8",
    )
    (root / "about.txt").write_text(
        "Inspect maps.\nOffline too.", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        """\
[project]
name = "maps"
version = "1.4.0rc1"
requires-python = ">=3.10"

[tool.qgsmith]
display-name = "Map Inspector"
description = "Inspect map features."
about = {file = "about.txt"}
requires-qgis = ">=3.40,<5.0"
requires-plugins = ["Example Plugin==1.2"]

[tool.qgsmith.build]
output = "out/build"

[tool.qgsmith.package]
output = "out/archives"

[tool.qgsmith.forms]
files = ["src/maps/*.ui"]

[tool.qgsmith.resources]
files = ["src/maps/*.qrc"]

[[tool.qgsmith.resources.collections]]
name = "extra"
prefix = "/extra"
base = "src/maps"
files = ["src/maps/icon.svg"]

[tool.qgsmith.i18n.domains.plugin]
include = ["src/maps/**"]
files = ["i18n/{language}.ts"]
""",
        encoding="utf-8",
    )
    command = QgisCommand(tmp_path / "flatpak", ("run", "org.qgis.qgis"))
    profile = tmp_path / "profiles" / "work"
    target = QgisTarget(
        "vanilla-flatpak",
        command,
        "work",
        profile.parent,
        profile,
        profile / "python/plugins",
    )
    configuration = ConfigurationCache(root).write(
        Configuration(
            targets={target.distribution: target}, active=target.distribution
        )
    )
    before = _snapshot(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app, ["--project", root.name, "project", "info", "--json"]
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    report = json.loads(result.stdout)
    assert report["schemaVersion"] == 1
    assert report["warnings"] == []
    data = report["data"]
    assert data["package"] == "maps"
    assert data["version"] == "1.4.0rc1"
    assert data["metadata"] == {
        "name": "Map Inspector",
        "description": "Inspect map features.",
        "about": "Inspect maps.\nOffline too.",
        "experimental": True,
    }
    assert data["paths"] == {
        "root": str(root),
        "source": str(source),
        "pyproject": str(root / "pyproject.toml"),
        "configuration": str(configuration),
        "build": str(root / "out/build"),
        "dist": str(root / "out/archives"),
    }
    assert data["compatibility"] == {
        "qgisMinimumVersion": "3.40",
        "qgisMaximumVersion": "4.99",
        "requiresPython": ">=3.10",
        "requiresPlugins": ["Example Plugin==1.2"],
    }
    assert data["qgis"] == {
        "distribution": "vanilla-flatpak",
        "command": command.to_dict(),
    }
    assert data["profile"] == {
        "name": "work",
        "type": "user",
        "path": str(profile),
    }
    assert data["devTools"] == {"status": "unknown"}
    assert data["components"] == {
        "forms": ["src/maps/settings.ui"],
        "resources": [
            "src/maps/icons.qrc",
            "resources.collections[1] (extra)",
        ],
        "translations": {"plugin": ["i18n/{language}.ts"]},
    }
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("version", "override", "experimental"),
    [
        ("1.4.0rc1", "", True),
        ("1.4.0", "", False),
        ("1.4.0rc1", "experimental = false", False),
        ("1.4.0", "experimental = true", True),
    ],
)
def test_info_text_and_json_match_build_metadata(
    version: str,
    override: str,
    experimental: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        f"""\
[project]
name = "maps"
version = "{version}"
authors = [
  {{name = "Map Author", email = "maps@example.org"}},
  {{name = "Another Author", email = "another@example.org"}},
]

[tool.qgsmith]
display-name = "Map Inspector"
description = "Inspect map features."
about = "Inspect maps."
requires-qgis = ">=3.40"
supports-qt6 = true
has-processing-provider = false
has-server-interface = true
deprecated = false
{override}
""",
        encoding="utf-8",
    )
    metadata_file = ConfigParser()
    metadata_file.read_string(
        MetadataRenderer().render(ProjectLocator().at(tmp_path))
    )
    monkeypatch.chdir(tmp_path)

    text = runner.invoke(app, ["project", "info"])
    result = runner.invoke(app, ["project", "info", "--json"])

    assert text.exit_code == 0, text.output
    assert result.exit_code == 0, result.output
    metadata = json.loads(result.stdout)["data"]["metadata"]
    expected = {
        "author": "Map Author",
        "email": "maps@example.org",
        "experimental": experimental,
        "supportsQt6": True,
        "hasProcessingProvider": False,
        "server": True,
        "deprecated": False,
    }
    for key, value in expected.items():
        assert metadata[key] == value
        assert type(metadata[key]) is type(value)
        assert metadata_file["general"][key] == str(value)
        assert (
            f"  {key[0].upper()}{key[1:]}: {value}" in text.stdout.splitlines()
        )


@pytest.mark.parametrize("columns", [40, 80, 120])
def test_info_text_discovers_parent_and_preserves_paths_without_qgis(
    columns: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "maps"\n', encoding="utf-8"
    )
    nested = tmp_path / "sub directory"
    nested.mkdir()
    before = _snapshot(tmp_path)
    monkeypatch.chdir(nested)

    result = runner.invoke(
        app, ["project", "info", "--quiet"], env={"COLUMNS": str(columns)}
    )

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "\x1b" not in result.stdout
    assert "\r" not in result.stdout
    assert "Selected QGIS: Not selected" in result.stdout
    assert "Selected profile: Not selected" in result.stdout
    assert "DevTools: Unknown" in result.stdout
    assert f"Build directory: {tmp_path / 'build'}" in result.stdout
    assert f"ZIP directory: {tmp_path / 'dist'}" in result.stdout
    assert _snapshot(tmp_path) == before


def test_info_json_reports_missing_selection_and_empty_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "maps"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "info", "--json"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    data = json.loads(result.stdout)["data"]
    assert data["qgis"] is None
    assert data["profile"] is None
    assert data["devTools"] == {"status": "unknown"}
    assert data["compatibility"]["qgisMinimumVersion"] is None
    assert data["metadata"] == {}
    assert data["components"] == {
        "forms": [],
        "resources": [],
        "translations": {},
    }
    assert not (tmp_path / ".qgsmith").exists()


def test_info_does_not_replace_invalid_saved_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "maps"\n', encoding="utf-8"
    )
    configuration = ConfigurationCache(tmp_path).path
    configuration.parent.mkdir()
    configuration.write_text("{broken", encoding="utf-8")
    before = _snapshot(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "info", "--json"])

    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "Invalid JSON" in result.stderr
    assert _snapshot(tmp_path) == before


def test_info_leaves_selection_unknown_when_targets_are_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "maps"\n', encoding="utf-8"
    )
    profile = tmp_path / "profiles/default"
    targets = {
        name: QgisTarget(
            name,
            QgisCommand(tmp_path / name / "qgis"),
            "default",
            profile.parent,
            profile,
            profile / "python/plugins",
        )
        for name in ("vanilla", "nextgis")
    }
    ConfigurationCache(tmp_path).write(Configuration(targets=targets))
    before = _snapshot(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "info", "--json"])
    text = runner.invoke(app, ["project", "info"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    report = json.loads(result.stdout)
    assert report["data"]["qgis"] is None
    assert report["data"]["profile"] is None
    (warning,) = report["warnings"]
    assert "Multiple configured targets" in warning
    assert "qgsmith project setup --qgis SELECTOR" in warning
    assert "nextgis, vanilla" in warning
    assert text.exit_code == 0, text.output
    assert "Selected QGIS: Unknown" in text.stdout
    assert warning in text.stderr
    assert _snapshot(tmp_path) == before


def test_info_keeps_installation_and_profile_separate_after_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "maps"\n')
    profile = tmp_path / "profiles/default"
    launcher = tmp_path / "flatpak"
    targets = {
        channel: QgisTarget(
            channel,
            QgisCommand(tmp_path / channel / "qgis"),
            "default",
            profile.parent,
            profile,
            profile / "python/plugins",
        )
        for channel in ("vanilla", "nextgis")
    }
    selected = QgisCommand(
        launcher,
        (
            "run",
            "--system",
            "--arch=x86_64",
            "--branch=stable",
            "org.qgis.qgis",
        ),
    )
    ConfigurationCache(tmp_path).write(
        Configuration(targets=targets, installation=selected)
    )
    before = _snapshot(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["project", "info", "--json"])
    text = runner.invoke(app, ["project", "info"])
    assert result.exit_code == text.exit_code == 0
    report = json.loads(result.stdout)
    assert report["data"]["qgis"] == {
        "distribution": None,
        "command": selected.to_dict(),
    }
    assert report["data"]["profile"] is None
    assert report["warnings"] == []
    assert f"Selected QGIS: {selected.flatpak_selector}" in text.stdout
    assert "Selected profile: Not selected" in text.stdout
    assert _snapshot(tmp_path) == before


def test_info_help_works_without_project_and_invalid_explicit_path_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    monkeypatch.chdir(tmp_path)
    help_result = runner.invoke(app, ["project", "info", "-h"])
    assert help_result.exit_code == 0, help_result.output
    assert "--json" in help_result.stdout
    assert "read-only" in help_result.stdout

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "maps"\n', encoding="utf-8"
    )
    result = runner.invoke(app, ["--project", "missing", "project", "info"])
    assert result.exit_code == 2, result.output
    assert "Select a directory with a valid pyproject.toml" in result.stderr
