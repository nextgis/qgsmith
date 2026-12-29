# SPDX-License-Identifier: GPL-2.0-or-later

from configparser import ConfigParser
from importlib import import_module
from zipfile import ZipFile

import pytest
from test_pack import _project

from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.package.publishing.service import snapshot
from qgsmith.features.package.validation.check import check


@pytest.fixture
def project(tmp_path, monkeypatch):
    validation = import_module("qgsmith.features.package.validation.check")
    monkeypatch.setattr(validation, "_bandit", lambda root: None)
    monkeypatch.setattr(validation, "scan_secrets", lambda root: None)
    monkeypatch.setattr(validation, "style_report", lambda root: "")
    return _project(tmp_path)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("use_existing_zip", [False, True])
def test_release_notes_from_qgsmith_zip(project, use_existing_zip, enabled):
    project.qgsmith_settings["package"] = {"metadata": {"enabled": enabled}}
    notes = "20% faster, literal %%\nSee https://example.org/release%20notes"
    project.qgsmith_settings["changelog"] = notes
    path = None
    if use_existing_zip:
        path = PluginPackager(project).pack()
        project.qgsmith_settings["changelog"] = "Unreleased changes"

    with snapshot(project, path) as artifact:
        with ZipFile(artifact.path) as archive:
            metadata = ConfigParser()
            metadata.read_string(
                archive.read(f"{project.name}/metadata.txt").decode("utf-8")
            )
        assert metadata["general"]["changelog"] == notes
        assert artifact.notes == notes


@pytest.mark.parametrize(
    "notes",
    [
        "20% faster, literal %%\nSee https://example.org/release%20notes",
        "Literal %% only",
    ],
)
def test_release_notes_from_external_zip(project, notes):
    path = project.root / "external.zip"
    changelog = notes.replace("\n", "\n    ")
    with ZipFile(path, "w") as archive:
        archive.comment = b"External plugin ZIP"
        archive.writestr(f"{project.name}/__init__.py", "")
        archive.writestr(
            f"{project.name}/metadata.txt",
            "[general]\n"
            "name=External plugin\n"
            "version=0.1.0\n"
            "author=Alice\n"
            "email=alice@example.com\n"
            "description=A test plugin\n"
            "about=Details\n"
            "qgisMinimumVersion=3.40\n"
            f"changelog={changelog}\n",
        )

    artifact = check(project, path)
    assert artifact.notes == notes.replace("%%", "%")
    if "20% faster" in notes:
        assert "changelog" in artifact.advisories[0]
        with pytest.raises(ValueError, match="percent interpolation"):
            check(project, path, strict=True)
    else:
        assert not artifact.advisories


@pytest.mark.parametrize(
    "name", ["../escape", "other/a", "my-plugin/../a", "my-plugin/PLUGIN.py"]
)
def test_invalid_path(tmp_path, name):
    project = _project(tmp_path)
    path = PluginPackager(project).pack()
    with ZipFile(path, "a") as archive:
        archive.writestr(name, "pass")
    with pytest.raises(ValueError, match="archive path"):
        check(project, path)


def test_version_and_syntax(tmp_path):
    project = _project(tmp_path)
    path = PluginPackager(project).pack()
    project.project_settings["version"] = "0.2.0"
    with pytest.raises(ValueError, match="version differs"):
        check(project, path)
    with ZipFile(path, "a") as archive:
        archive.writestr("my-plugin/broken.py", "return 1")
    with pytest.raises(ValueError, match="broken.py"):
        check(project, path)


def test_bandit_checks_packaged_source(tmp_path):
    pytest.importorskip("bandit")
    project = _project(tmp_path)
    source = project.source_root / "plugin.py"
    source.write_text("value = 1")
    artifact = check(project)
    source.write_text("assert value")
    assert check(project, artifact.path) == artifact
    with pytest.raises(RuntimeError, match="B101"):
        check(project)
