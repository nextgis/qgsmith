# SPDX-License-Identifier: GPL-2.0-or-later

import json
from configparser import ConfigParser
from zipfile import ZipFile

import pytest
import tomlkit
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.runtime import Output
from qgsmith.features.project.migration.plan import ProjectMigration, Source

runner = CliRunner()
METADATA = """[general]
name=Map viewer
version=1.2.3
author=Example
email=dev@example.org
description=View maps
about=Detailed description
qgisMinimumVersion=3.28
"""


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    root = tmp_path / "maps"
    root.mkdir()
    (root / "__init__.py").write_text("def classFactory(iface): pass\n")
    (root / "metadata.txt").write_text(METADATA)
    monkeypatch.chdir(root)
    return root


def migrate(*args, answers=None):
    return runner.invoke(app, ["project", "migrate", *args], input=answers)


def test_preview_apply_repeat_and_build(plugin):
    target = plugin / "pyproject.toml"
    dry = migrate("--dry-run", "--json")
    assert dry.exit_code == 0, dry.output
    preview = json.loads(dry.stdout)["data"]["additions"]
    assert preview["project"]["name"] == "maps"
    assert migrate("--no-input").exit_code == 2
    assert not target.exists()
    written = migrate("--yes", "--json")
    assert written.exit_code == 0, written.output
    assert tomlkit.parse(target.read_text()).unwrap() == preview
    assert (plugin / "metadata.txt").read_text() == METADATA
    before = target.stat().st_mtime_ns
    assert migrate("--yes").exit_code == 0
    assert before == target.stat().st_mtime_ns
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    assert (plugin / "dist/maps-1.2.3.zip").is_file()


@pytest.mark.parametrize("answers", ["n\n", "y\nn\n", "y\ny\n"])
def test_separate_confirmation(plugin, monkeypatch, answers):
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = migrate(answers=answers)
    applied = answers.startswith("y")
    assert (result.exit_code == 0) == applied, result.output
    assert (plugin / "pyproject.toml").exists() == applied
    assert (plugin / "metadata.txt").exists() == (answers != "y\ny\n")
    assert "Map viewer" in result.stderr


@pytest.mark.parametrize(
    "filename, config",
    [
        (
            "setup.cfg",
            "[qgis-plugin-ci]\nplugin_path = maps\n[flake8]\nignore = E501\n",
        ),
        (".qgis-plugin-ci", "plugin_path: maps\n"),
        ("pyproject.toml", "[tool.qgis-plugin-ci]\nplugin_path = 'maps'\n"),
    ],
)
def test_clean_only_selected_config(plugin, monkeypatch, filename, config):
    (plugin / "metadata.txt").write_text(METADATA.replace("1.2.3", "2.0"))
    root = plugin.parent
    (root / filename).write_text(config)
    (root / "pb_tool.cfg").write_text("[plugin]\nname=old\n")
    target = root / "pyproject.toml"
    with target.open("a") as stream:
        stream.write(
            "[project]\nname='maps'\nversion='2.0' # user\n"
            "[tool.ruff]\nline-length=79\n"
        )
    cmd = ["--project", str(root), "project", "migrate"]
    assert runner.invoke(app, [*cmd, "--yes"]).exit_code == 2
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = runner.invoke(
        app, [*cmd, "--from", "qgis-plugin-ci"], input="y\ny\n"
    )
    assert result.exit_code == 0, result.output
    assert "# user" in target.read_text()
    data = tomlkit.parse(target.read_text())
    assert data["project"]["version"] == "2.0"
    assert data["tool"]["ruff"]["line-length"] == 79
    assert "qgis-plugin-ci" not in data["tool"]
    assert (root / "pb_tool.cfg").exists()
    assert not (plugin / "metadata.txt").exists()
    if filename == "setup.cfg":
        assert (root / filename).read_text() == "[flake8]\nignore = E501\n"
    assert not (root / ".qgis-plugin-ci").exists()
    built = runner.invoke(app, ["--project", str(root), "project", "build"])
    assert built.exit_code == 0, built.output
    assert "version=2.0" in (root / "build/maps/metadata.txt").read_text()


def test_preview_metadata_loss_and_keep_original(plugin, monkeypatch):
    target = plugin / "pyproject.toml"
    target.write_text('[project]\nversion="2.0"\n')
    original = METADATA + "custom[fr]=preserve me\n"
    (plugin / "metadata.txt").write_text(original)
    preview = migrate("--dry-run", "--json")
    warnings = json.loads(preview.stdout)["warnings"]
    assert any("version changed" in w for w in warnings)
    assert any("custom[fr] missing" in w for w in warnings)
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = migrate(answers="y\ny\n")
    assert result.exit_code == 0, result.output
    assert "Delete these" not in result.stderr
    assert (plugin / "metadata.txt").read_text() == original
    assert tomlkit.parse(target.read_text())["project"]["version"] == "2.0"


def test_extra_metadata_section_blocks_cleanup(plugin):
    (plugin / "metadata.txt").write_text(METADATA + "[custom]\nkey=value\n")
    plan = ProjectMigration(plugin).prepare(Source.metadata)
    assert plan.cleanup_blocked
    assert any("extra metadata sections" in w for w in plan.warnings)


def test_pb_metadata_templates_and_static_literals(plugin, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    (plugin / "metadata.txt").write_text(
        METADATA + "dateTime=old\ncustomId={git.commit} 50%%\n"
    )
    (plugin / "pb_tool.cfg").write_text("[plugin]\nname=maps\n")
    plan = ProjectMigration(plugin).prepare(Source.pb_tool)
    assert not plan.cleanup_blocked, plan.warnings
    plan.apply()
    extra = plan.document["tool"]["qgsmith"]["metadata"]["extra"]
    assert extra["commitSha1"] == "{git.commit}"
    assert extra["commitNumber"] == "{git.count}"
    assert extra["customId"] == "{{git.commit}} 50%"
    assert migrate("--yes").exit_code == 0
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    with ZipFile(plugin / "dist/maps-1.2.3.zip") as archive:
        text = archive.read("maps/metadata.txt").decode()
    assert "dateTime=1970-01-01T00:00:00Z" in text
    assert "customId={git.commit} 50%%" in text
    assert "commitSha1=" not in text


def test_normalized_metadata_allows_cleanup(plugin):
    (plugin / "metadata.txt").write_text(
        METADATA + "tags=a,b\nserver=yes\nauthorName=Example\nicon=\n"
        "changelog=\n    First release\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.metadata)
    assert not plan.cleanup_blocked, plan.warnings


def test_localized_contact_survives_cleanup_and_author_rename(
    plugin, monkeypatch
):
    (plugin / "metadata.txt").write_text(
        METADATA + "email[ru]=ru@example.org\nexperimental=True\n"
    )
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = migrate(answers="y\ny\n")
    assert result.exit_code == 0, result.output
    assert not (plugin / "metadata.txt").exists(), result.output
    target = plugin / "pyproject.toml"
    doc = tomlkit.parse(target.read_text())
    locale = doc["tool"]["qgsmith"]["locales"]["ru"]
    assert locale["authors"] == [{"email": "ru@example.org"}]
    doc["project"]["authors"][0]["name"] = "New team"
    target.write_text(doc.as_string())
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    metadata = ConfigParser()
    with ZipFile(plugin / "dist/maps-1.2.3.zip") as archive:
        metadata.read_string(archive.read("maps/metadata.txt").decode())
    fields = metadata["general"]
    assert fields["author[ru]"] == fields["author"] == "New team"
    assert fields["email[ru]"] == "ru@example.org"
    assert fields["email"] == "dev@example.org"
    assert fields.getboolean("experimental")


def test_refuse_changed_input(plugin):
    plan = ProjectMigration(plugin).prepare(Source.metadata)
    path = plugin / "metadata.txt"
    path.write_text("user changes")
    with pytest.raises(ValueError, match="Concurrent"):
        plan.apply()
    assert not plan.target.exists()
    path.write_text(METADATA)
    plan.apply()
    path.write_text("user changes")
    with pytest.raises(ValueError, match="Concurrent"):
        plan.cleanup()
    assert path.read_text() == "user changes"


def test_refuse_ambiguous_source(plugin, monkeypatch):
    monkeypatch.chdir(plugin.parent)
    other = plugin.parent / "other"
    other.mkdir()
    (other / "metadata.txt").write_text(METADATA)
    assert migrate("--yes").exit_code != 0
    assert migrate("--source", "maps", "--yes").exit_code == 0


def test_reject_invalid_metadata(plugin):
    (plugin / "metadata.txt").write_text("[general]\nname=Maps\n")
    result = migrate("--yes")
    assert result.exit_code == 1, result.output
    assert not (plugin / "pyproject.toml").exists()


def test_keep_active_metadata_dependency(plugin, monkeypatch):
    (plugin / "pyproject.toml").write_text(
        '[tool.qgsmith]\nabout = {file = "metadata.txt"}\n'
    )
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = migrate(answers="y\ny\n")
    assert result.exit_code == 0, result.output
    assert "Cleanup unavailable" in result.stderr
    assert (plugin / "metadata.txt").read_text() == METADATA


def test_keep_existing_translation_source_and_ini_comments(plugin):
    (plugin / "pyproject.toml").write_text(
        '[tool.qgsmith.i18n]\nsource-language = "ru"\n'
    )
    ini = plugin / "setup.cfg"
    ini.write_text(
        "[qgis-plugin-ci]\nplugin_path = .\n"
        "translation_languages = en, ru, de\n"
        "# Keep this note\n[flake8]\nignore = E501\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.ci)
    plan.apply()
    assert plan.cleanup_blocked
    assert any("No catalog" in warning for warning in plan.warnings)
    doc = tomlkit.parse(plan.target.read_text())
    assert doc["tool"]["qgsmith"]["i18n"]["languages"] == ["en", "de"]


def test_keep_comments_before_next_section(plugin):
    ini = plugin / "setup.cfg"
    ini.write_text(
        "[qgis-plugin-ci]\nplugin_path = .\n"
        "# Keep this note\n[flake8]\nignore = E501\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.ci)
    plan.apply()
    plan.cleanup()
    assert ini.read_text() == "# Keep this note\n[flake8]\nignore = E501\n"


def test_preserve_named_domains(plugin):
    (plugin / "pyproject.toml").write_text(
        '[tool.qgsmith.i18n.domains.plugin]\nfiles = ["i18n/*.ts"]\n'
    )
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nlocales=fr\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.pb_tool)
    assert plan.cleanup_blocked
    assert set(plan.document["tool"]["qgsmith"]["i18n"]) == {"domains"}


@pytest.mark.parametrize("source", [".", "maps", "src/maps"])
def test_pb_extend_existing_files_and_repeat(plugin, source):
    folder = plugin / source
    folder.mkdir(parents=True, exist_ok=True)
    if folder != plugin:
        for name in ("metadata.txt", "__init__.py"):
            (plugin / name).rename(folder / name)
    (plugin / "keep.txt").touch()
    (folder / "asset.txt").touch()
    (plugin / "pyproject.toml").write_text(
        "[tool.qgsmith.build]\n"
        'files = [{source="keep.txt", target="keep.txt"}] # user\n'
    )
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nextras=asset.txt\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.pb_tool)
    assert not plan.cleanup_blocked, plan.warnings
    plan.apply()
    assert b"# user" in plan.data
    assert ProjectMigration(plugin).prepare(Source.pb_tool).data == plan.data
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    with ZipFile(plugin / "dist/maps-1.2.3.zip") as archive:
        assert {"maps/asset.txt", "maps/keep.txt"} <= set(archive.namelist())


def test_pb_conflicting_resources_keep_original(plugin):
    original = '[tool.qgsmith.resources]\nfiles=["old.qrc"]\n'
    (plugin / "pyproject.toml").write_text(original)
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nresource_files=new.qrc\n"
    )
    result = migrate("--yes")
    assert result.exit_code == 1 and "resources.filename" in result.output
    assert (plugin / "pyproject.toml").read_text() == original


def test_pb_ambiguous_layout_requires_explicit_source(plugin):
    (plugin / "pb_tool.cfg").write_text("[plugin]\nname=maps\n")
    (plugin / "maps").mkdir()
    (plugin / "maps/metadata.txt").write_text(METADATA)
    result = migrate("--yes")
    assert result.exit_code == 1 and "--source" in result.output
    assert migrate("--source", ".", "--yes").exit_code == 0


def test_pb_preserves_existing_form_defaults(plugin):
    (plugin / "pyproject.toml").write_text(
        '[tool.qgsmith.forms]\nfiles=["existing.ui"]\n'
    )
    for name in ("existing.ui", "main.ui", "settings.ui"):
        (plugin / name).write_text(
            '<ui version="4.0"><class>Maps</class></ui>'
        )
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nmain_dialog=main.ui\n"
        "compiled_ui_files=settings.ui\n"
    )
    plan = ProjectMigration(plugin).prepare(Source.pb_tool)
    forms = plan.document["tool"]["qgsmith"]["forms"]
    assert "filename" not in forms and "compile" not in forms
    assert forms["overrides"]["main.ui"] == {"compile": False}
    assert forms["overrides"]["settings.ui"] == {"filename": "{stem}.py"}
    plan.apply()
    assert ProjectMigration(plugin).prepare(Source.pb_tool).data == plan.data


@pytest.mark.parametrize("option", ["extra_dirs", "python_files"])
def test_pb_missing_input_preserves_config(plugin, option):
    cfg = plugin / "pb_tool.cfg"
    cfg.write_text(f"[plugin]\nname=maps\n[files]\n{option}=missing\n")
    result = migrate("--yes")
    assert result.exit_code == 1 and option in result.output
    assert cfg.exists() and not (plugin / "pyproject.toml").exists()


def test_pb_runtime_ui_and_recursive_directory(plugin):
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nmain_dialog=assets/main.ui\n"
        "extra_dirs=assets\nexcluded_files=*.tmp private\n"
    )
    assets = plugin / "assets"
    (assets / "nested/private").mkdir(parents=True)
    (assets / "main.ui").write_text(
        '<ui version="4.0"><class>Maps</class></ui>'
    )
    for path in (
        "nested/logo.svg",
        "nested/private/item.txt",
        "nested/file.tmp",
        "code.py",
    ):
        (assets / path).touch()
    result = migrate("--yes")
    assert result.exit_code == 0, result.output
    settings = tomlkit.parse((plugin / "pyproject.toml").read_text())["tool"][
        "qgsmith"
    ]
    assert settings["forms"] == {"compile": False, "files": ["assets/main.ui"]}
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    with ZipFile(plugin / "dist/maps-1.2.3.zip") as archive:
        assert sorted(
            n for n in archive.namelist() if n.startswith("maps/assets/")
        ) == [
            "maps/assets/code.py",
            "maps/assets/main.ui",
            "maps/assets/nested/logo.svg",
        ]


def test_choose_pb_tool_and_keep_other_configuration(plugin, monkeypatch):
    (plugin / "pb_tool.cfg").write_text(
        "[plugin]\nname=maps\n[files]\nextras=asset.txt metadata.txt\n"
    )
    (plugin / "asset.txt").touch()
    other = plugin / ".qgis-plugin-ci"
    other.write_text("plugin_path: missing\n")
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    monkeypatch.setattr(Output, "can_animate", lambda *a, **kw: False)
    result = migrate(answers="1\ny\ny\n")
    assert result.exit_code == 0, result.output
    assert other.exists()
    assert not (plugin / "pb_tool.cfg").exists()
    assert not (plugin / "metadata.txt").exists()
    result = runner.invoke(app, ["project", "build"])
    assert result.exit_code == 0, result.output
    assert (plugin / "build/maps/asset.txt").is_file()
