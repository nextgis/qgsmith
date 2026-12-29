# SPDX-License-Identifier: GPL-2.0-or-later

from configparser import ConfigParser
from importlib import import_module
from zipfile import ZipFile

import pytest
from test_pack import _project

from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.package.publishing.service import snapshot
from qgsmith.features.package.validation.check import check


@pytest.mark.parametrize(
    "history,count", [("all", 3), ("major", 2), (2, 2), ("current", 1)]
)
def test_markdown_snapshot(project, history, count):
    project.project_settings["version"] = "1.1.0"
    project.qgsmith_settings.update(
        changelog={"file": "docs/changes.md", "history": history},
        locales={"ru": {"changelog": {"file": "ru.md"}}},
        package={"metadata": {"enabled": False}},
    )
    source = project.root / "docs/changes.md"
    source.parent.mkdir()
    body = "### Added\n\n- **New** 20% faster."
    source.write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Next.\n\n"
        f"## [1.1.0] - 2026-03-01\n\n{body}\n\n"
        "## [1.0.0] - 2026-02-01\n\n### Fixed\n\n- Earlier.\n\n"
        "## [0.1.0] - 2026-01-01\n\n### Added\n\n- First.\n"
    )
    (project.root / "ru.md").write_text(
        "# Changelog\n\n## [1.1.0] - 2026-03-01\n\n"
        "### Добавлено\n\n- Быстрее.\n",
        encoding="utf-8",
    )
    with snapshot(project, None) as artifact:
        assert artifact.notes.strip() == body
        path = project.root / "saved.zip"
        path.write_bytes(artifact.path.read_bytes())
        with ZipFile(path) as archive:
            assert (
                archive.read(f"{project.name}/docs/changes.md")
                == source.read_bytes()
            )
            ini = ConfigParser()
            ini.read_string(
                archive.read(f"{project.name}/metadata.txt").decode()
            )
            fields = ini["general"]
            assert "Next." not in fields["changelog"]
            assert "New 20% faster." in fields["changelog"]
            assert "Быстрее." in fields["changelog[ru]"]
            assert fields["changelog[ru]"].count("•") == count
            assert ("Earlier." in fields["changelog[ru]"]) == (count >= 2)
    source.unlink()
    with snapshot(project, path) as artifact:
        assert artifact.notes.strip() == body


@pytest.fixture
def project(tmp_path, monkeypatch):
    validation = import_module("qgsmith.features.package.validation.check")
    monkeypatch.setattr(validation, "_bandit", lambda root: None)
    monkeypatch.setattr(validation, "scan_secrets", lambda root: None)
    monkeypatch.setattr(validation, "style_report", lambda root: "")
    return _project(tmp_path)


@pytest.mark.parametrize("limit", [0, -1, True, "latest", 1.5])
def test_invalid_history_limit(project, limit):
    project.qgsmith_settings["changelog"] = {
        "file": "CHANGELOG.md",
        "history": limit,
    }
    with pytest.raises(RuntimeError, match="changelog.history"):
        PluginPackager(project).pack()


@pytest.mark.parametrize(
    "heading", ["0.1.1] - 2026-01-01", "0.1.0] - 2026-01-02"]
)
def test_translation_requires_matching_base_entry(project, heading):
    project.qgsmith_settings.update(
        changelog={"file": "CHANGELOG.md"},
        locales={"de": {"changelog": {"file": "de.md"}}},
    )
    for path, title in [
        ("CHANGELOG.md", "0.1.0] - 2026-01-01"),
        ("de.md", heading),
    ]:
        (project.root / path).write_text(
            f"# Changelog\n\n## [{title}\n\n### Fixed\n\n- Item.\n"
        )
    with pytest.raises(RuntimeError, match="inconsistent version or date"):
        PluginPackager(project).pack()


def test_development_history_and_rc(project):
    project.qgsmith_settings["changelog"] = {
        "file": "CHANGELOG.md",
        "history": 1,
    }
    source = project.root / "CHANGELOG.md"
    source.write_text(
        "# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- **Next**.\n\n"
        "## [0.1.0] - 2026-01-01\n\n### Added\n\n- First.\n"
    )
    path = PluginPackager(project).pack()
    with ZipFile(path) as archive:
        text = archive.read(f"{project.name}/metadata.txt").decode()
        assert text.index("Unreleased") < text.index("First.")
    with pytest.raises(ValueError, match="--release"), snapshot(project, path):
        pass
    project.project_settings["version"] = "0.2.0rc1"
    with snapshot(project, None) as artifact:
        assert artifact.notes.strip() == "### Fixed\n\n- **Next**."
        with ZipFile(artifact.path) as archive:
            text = archive.read(f"{project.name}/metadata.txt").decode()
            assert "changelog=0.2.0rc1" in text
            assert "First." not in text
    project.project_settings["version"] = "0.2.0"
    with (
        pytest.raises((ValueError, RuntimeError), match="Missing changelog"),
        snapshot(project, None),
    ):
        pass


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
