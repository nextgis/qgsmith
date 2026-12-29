# SPDX-License-Identifier: GPL-2.0-or-later

import json
from zipfile import ZipFile

import pytest
import tomlkit
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.runtime import Output

runner = CliRunner()


@pytest.mark.parametrize(
    "method,warning",
    [
        ("update_git_submodules", "Git submodules"),
        ("remove_commit_hashes", "commit_hash"),
        ("__create_bandit_config", ".bandit"),
    ],
)
def test_legacy_delivery_steps_keep_builder(maps, tmp_path, method, warning):
    target = tmp_path / "pyproject.toml"
    target.write_text(
        '[project]\nname="maps"\n[tool.bandit]\ntests=["B101"]\n'
        '[tool.qgspb.forms]\ncompile=true\nui-files=["src/maps/dialog.ui"]\n'
    )
    builder = tmp_path / "setup.py"
    builder.write_text(
        'raise RuntimeError("never execute")\nclass QgisPluginBuilder:\n'
        "    def fix_ui(self): pass\n"
        '    def compile_ui(self): return "pyuic5"\n'
        f"    def {method}(self): pass\n"
        + "".join(
            f"    def __create_{key}_mapping(self): pass\n"
            for key in (
                "build",
                "metadata",
                "data",
                "forms",
                "resources",
                "translations",
            )
        )
    )
    result = runner.invoke(app, ["project", "migrate", "--yes"])
    assert result.exit_code == 0, result.output
    assert "Cleanup unavailable" in result.output and warning in result.output
    assert "--fix-ui" in result.output and builder.exists()
    forms = tomlkit.parse(target.read_text())["tool"]["qgsmith"]["forms"]
    assert forms["compiler"] == "pyuic5"


@pytest.fixture
def maps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    src = tmp_path / "src/maps"
    (src / "icons/dark").mkdir(parents=True)
    (src / "__init__.py").touch()
    (src / "icons/dark/map.svg").touch()
    (src / "dialog.ui").write_text(
        '<ui version="4.0"><class>Maps</class></ui>'
    )
    (src / "metadata.txt").write_text(
        "[general]\nname=Maps\nversion=1.2\nqgisMinimumVersion=3.30\n"
        "description=Maps\nabout=Maps\nauthor=A\nemail=a@example.org\n"
    )
    return src


@pytest.mark.parametrize("table", ["qgspb", "qgsmith"])
@pytest.mark.parametrize("compile_setting", ["", "compile=false\n"])
def test_nextgis_data_and_uncompiled_forms(
    maps, tmp_path, table, compile_setting
):
    target = tmp_path / "pyproject.toml"
    original = (
        '[project]\nname="maps"\nversion="1.2"\n'
        f'[tool.{table}.package-data]\n"maps.icons"=["*.svg"]\n'
        f"[tool.{table}.forms]\n"
        'ui-files=["src/maps/**/*.ui", "src/maps/scales.xml"]\n'
        f"{compile_setting}"
        "[tool.ruff]\nline-length=79\n"
    )
    (maps / "scales.xml").touch()
    target.write_text(original)
    args = ["project", "migrate"]
    preview = runner.invoke(
        app, [*args, "--from", "nextgis-setup", "--dry-run"]
    )
    assert preview.exit_code == 0, preview.output
    assert target.read_text() == original
    if table == "qgsmith":
        assert "Replace: tool.qgsmith.package-data" in preview.stdout
    result = runner.invoke(app, [*args, "--yes"])
    assert result.exit_code == 0, result.output
    data = tomlkit.parse(target.read_text())["tool"]
    assert ("qgspb" in data) == (table == "qgspb")
    assert "package-data" not in data["qgsmith"]
    assert data["ruff"]["line-length"] == 79
    assert data["qgsmith"]["forms"] == {
        "files": ["src/maps/**/*.ui"],
        "compile": False,
    }
    assert data["qgsmith"]["build"]["files"] == [
        {"source": "src/maps/icons/**/*.svg", "target": "icons"},
        {"source": "src/maps/scales.xml", "target": "scales.xml"},
    ]
    first = target.read_bytes()
    assert runner.invoke(app, [*args, "--yes"]).exit_code == 0
    assert target.read_bytes() == first
    (maps / "icons/new.svg").touch()
    result = runner.invoke(app, ["package", "build"])
    assert result.exit_code == 0, result.output
    with ZipFile(tmp_path / "dist/maps-1.2.zip") as archive:
        assert {
            "maps/icons/new.svg",
            "maps/icons/dark/map.svg",
            "maps/dialog.ui",
            "maps/scales.xml",
        } <= set(archive.namelist())
        assert (
            archive.read("maps/dialog.ui") == (maps / "dialog.ui").read_bytes()
        )
        assert "maps/ui_dialog.py" not in archive.namelist()


@pytest.mark.parametrize("generated", [True, False])
def test_existing_qt_modules_are_never_overwritten(maps, tmp_path, generated):
    target = tmp_path / "pyproject.toml"
    target.write_text(
        '[project]\nname="maps"\n[tool.qgsmith]\nexclude-files=["keep"]\n'
        '[tool.qgspb.forms]\ncompile=true\nui-files=["src/maps/dialog.ui"]\n'
        '[tool.qgspb.resources]\nqrc-files=["src/maps/icons.qrc"]\n'
    )
    (maps / "icons.qrc").write_text("<RCC><qresource/></RCC>")
    originals = {}
    for name, marker in [
        ("dialog.py", "PyQt6 UI code generator"),
        ("icons.py", "The Resource Compiler for PyQt5"),
    ]:
        content = (
            f"# Created by: {marker}\n# WARNING: generated\n"
            if generated
            else "# user code\n"
        )
        originals[maps / name] = content
        (maps / name).write_text(content)
    for _ in range(2):
        result = runner.invoke(app, ["project", "migrate", "--yes"])
        assert result.exit_code == 0, result.output
        exclusions = tomlkit.parse(target.read_text())["tool"]["qgsmith"][
            "exclude-files"
        ]
        expected = ["keep"]
        if generated:
            expected += ["src/maps/dialog.py", "src/maps/icons.py"]
        else:
            assert "Output conflict" in result.output
        assert exclusions == expected
        assert all(
            path.read_text() == data for path, data in originals.items()
        )


def test_translation_errors_do_not_cancel_migration(
    maps, tmp_path, monkeypatch
):
    target = tmp_path / "pyproject.toml"
    target.write_text(
        '[project]\nname="maps"\n[tool.qgspb.forms]\ncompile=true\n'
        'ui-files=[]\ntarget-prefix="ui_"\n'
        '[tool.qgsmith.translations]\nts-files=["src/maps/*.ts"]\n'
    )
    monkeypatch.setattr(Output, "can_prompt", lambda *_: True)
    result = runner.invoke(app, ["project", "migrate"], input="y\ny\n")
    assert result.exit_code == 0, result.output
    assert "I18N005" in result.stderr and "qgsmith i18n check" in result.stderr
    settings = tomlkit.parse(target.read_text())["tool"]["qgsmith"]
    assert settings["forms"]["filename"] == "ui_{stem}.py"
    assert settings["forms"]["compile"] is True
    assert settings["i18n"]["files"] == ["src/maps/*.ts"]
    assert (maps / "metadata.txt").exists()
    assert runner.invoke(app, ["i18n", "check"]).exit_code != 0


def test_nextgis_conflict_preserves_original(maps, tmp_path):
    target = tmp_path / "pyproject.toml"
    original = (
        '[project]\nname="maps"\n[tool.qgsmith.forms]\n'
        'ui-files=["src/maps/*.ui"]\ncompile=true\nfiles=["other.ui"]\n'
    )
    target.write_text(original)
    result = runner.invoke(app, ["project", "migrate", "--yes"])
    assert result.exit_code == 1, result.output
    assert target.read_text() == original


def test_current_copy_mode_does_not_trigger_nextgis_migration(maps, tmp_path):
    target = tmp_path / "pyproject.toml"
    original = (
        '[project]\nname="maps"\n[tool.qgsmith.forms]\n'
        'files=["src/maps/*.ui"]\ncompile=false\n'
    )
    target.write_text(original)
    result = runner.invoke(
        app, ["project", "migrate", "--from", "nextgis-setup", "--yes"]
    )
    assert result.exit_code == 1, result.output
    assert "No NextGIS setup configuration found" in result.output
    assert target.read_text() == original


def test_toml_only_and_unknown_setup(maps, tmp_path):
    target = tmp_path / "pyproject.toml"
    (maps / "metadata.txt").unlink()
    script = tmp_path / "setup.py"
    script.write_text('raise RuntimeError("never run")')
    target.write_text(
        '[project]\nname="maps"\nversion="1.0"\n'
        '[tool.qgsmith]\ndisplay-name="Maps"\n'
        'icon="icons/dark/map.svg"\n[tool.qgsmith.resources]\n'
        'qrc-files=[]\ntarget-suffix="_rc"\n'
    )
    result = runner.invoke(app, ["project", "migrate", "--yes", "--json"])
    assert result.exit_code == 0, result.output
    assert "setup.py" not in json.loads(result.stdout)["data"]["inputs"]
    settings = tomlkit.parse(target.read_text())["tool"]["qgsmith"]
    assert settings["icon"] == "src/maps/icons/dark/map.svg"
    assert settings["resources"]["filename"] == "{stem}_rc.py"
    assert script.exists()
