# SPDX-License-Identifier: GPL-2.0-or-later

import json
from zipfile import ZipFile

import pytest
from tomlkit import parse
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.commands import project
from qgsmith.cli.runtime import Output

runner = CliRunner()


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_hyphen_warning_preserves_name(tmp_path, monkeypatch, flags):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["project", "create", "my-plugin", "--no-input", *flags]
    )
    assert result.exit_code == 0, result.output
    if flags:
        (message,) = json.loads(result.stdout)["warnings"]
    else:
        message = result.stderr
    assert message.count("contains a hyphen") == 1
    assert "my_plugin" in message
    config = parse((tmp_path / "my-plugin/pyproject.toml").read_text())
    assert config["project"]["name"] == "my-plugin"


@pytest.mark.parametrize(
    "layout,source", [("flat", "maps"), ("src", "src/maps"), ("root", ".")]
)
def test_layout_builds_same_plugin(tmp_path, monkeypatch, layout, source):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "project",
            "create",
            "maps",
            "--layout",
            layout,
            "--no-input",
            "--no-setup",
            "--with-tests",
        ],
    )
    assert result.exit_code == 0, result.output
    root = tmp_path / "maps"
    assert (root / source / "__init__.py").is_file()
    if layout != "root":
        (root / "maintenance.py").touch()
    result = runner.invoke(app, ["--project", "maps", "package", "build"])
    assert result.exit_code == 0, result.output
    with ZipFile(root / "dist/maps-0.1.0.zip") as archive:
        assert {n for n in archive.namelist() if n.endswith(".py")} == {
            "maps/__init__.py",
            "maps/plugin.py",
        }


def test_dotted_plugin_directory_is_rejected_before_creation(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["project", "create", "map.tools", "--no-input"]
    )

    assert result.exit_code == 2, result.output
    assert "map_tools" in result.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "template", ["minimal", "processing", "dock", "dialog"]
)
def test_create_without_input(tmp_path, monkeypatch, template):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Output, "can_prompt", lambda self, flag: not flag)

    def unexpected_setup(*args, **kwargs):
        pytest.fail("--no-setup must bypass QGIS and profile configuration")

    monkeypatch.setattr(project, "_setup", unexpected_setup)
    result = runner.invoke(
        app,
        [
            "project",
            "create",
            "map-tools",
            "--template",
            template,
            "--no-input",
            "--no-setup",
            "--json",
            "--with-tests",
            "--layout",
            "src",
            "--display-name",
            'Map "Tools"',
            "--description",
            "Paths \\ and maps",
            "--about",
            "Line one\nLine two",
            "--version",
            "1.2.0rc1",
            "--author",
            "A. Developer",
            "--email",
            "dev@example.org",
        ],
    )

    root = tmp_path / "map-tools"
    assert result.exit_code == 0, result.output
    assert not result.stderr
    assert json.loads(result.stdout)["data"] == {"path": str(root)}
    assert (root / "src/map_tools/plugin.py").is_file()
    assert (root / "tests/test_plugin.py").is_file()
    assert not (root / ".venv").exists()
    data = parse((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == "1.2.0rc1"
    assert data["project"]["authors"][0] == {
        "name": "A. Developer",
        "email": "dev@example.org",
    }
    settings = data["tool"]["qgsmith"]
    assert settings["display-name"] == 'Map "Tools"'
    assert settings["description"] == "Paths \\ and maps"
    assert settings["about"] == "Line one\nLine two"
    assert settings.get("has-processing-provider", False) == (
        template == "processing"
    )


@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_wizard_can_select_each_template(tmp_path, monkeypatch, number):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Output, "can_prompt", lambda self, flag: True)
    result = runner.invoke(
        app,
        ["project", "create", "--no-setup"],
        input=f"map-tools\n{number}\n2\n" + "\n" * 8 + "y\ny\n",
    )

    assert result.exit_code == 0, result.output
    assert "Python package: map_tools" in result.stderr
    assert "Source directory: src/map_tools" in result.stderr
    assert "QGIS setup: Skipped" in result.stderr
    for template in ("minimal", "processing", "dock", "dialog"):
        assert template in result.stderr
    assert (tmp_path / "map-tools/tests/test_plugin.py").is_file()
    plugin = tmp_path / "map-tools/src/map_tools/plugin.py"
    expected = ("class Plugin", "def initProcessing", "QDockWidget", "QDialog")
    assert expected[number - 1] in plugin.read_text(encoding="utf-8")


@pytest.mark.parametrize("confirmation", ["n\n", ""])
@pytest.mark.parametrize("columns", ["40", "80"])
def test_wizard_cancellation_preserves_unrelated_files(
    tmp_path, monkeypatch, confirmation, columns
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", columns)
    monkeypatch.setattr(Output, "can_prompt", lambda self, flag: True)
    root = tmp_path / "_ tools" / "custom checkout"
    root.mkdir(parents=True)
    original = root / "notes.md"
    original.write_text("Existing file", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "--project",
            str(root),
            "project",
            "create",
            "map-tools",
            "--template",
            "dialog",
            "--layout",
            "root",
            "--no-tests",
        ],
        input="\n" * 8 + confirmation,
    )

    assert result.exit_code == 1, result.output
    assert "Create project?" in result.stderr
    directory = result.stderr.split("  Directory: ", 1)[1]
    displayed_path = directory.split("\n  Python package:", 1)[0]
    assert displayed_path.replace("\n", "") == str(root.resolve())
    assert list(root.iterdir()) == [original]
    assert original.read_text(encoding="utf-8") == "Existing file"


@pytest.mark.parametrize("interactive", [False, True])
def test_create_lists_all_conflicts_and_suggests_setup(
    tmp_path, monkeypatch, interactive
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Output, "can_prompt", lambda self, flag: interactive)
    root = tmp_path / "maps"
    root.mkdir()
    existing = {
        root / "README.md": "Old readme",
        root / "pyproject.toml": "[project]\nname = 'maps'\n",
        root / "plugin.py": "Old plugin",
    }
    for path, content in existing.items():
        path.write_text(content, encoding="utf-8")
    options = [] if interactive else ["--no-input"]
    result = runner.invoke(
        app, ["project", "create", "maps", *options], input="\n" * 11 + "y\n"
    )

    assert result.exit_code == 1, result.output
    assert "project setup" in result.stderr
    assert "Create project?" not in result.stderr
    assert set(root.iterdir()) == set(existing)
    for path, content in existing.items():
        assert path.name in result.stderr
        assert path.read_text(encoding="utf-8") == content


def test_create_rejects_removed_force_option(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["project", "create", "maps", "--force"])

    assert result.exit_code == 2, result.output
    assert "No such option: --force" in result.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("options", "hint"),
    [
        (["--template", "unknown"], "--template"),
        (["--description", ""], "--description"),
        (["--version", "not-a-version"], "--version"),
        (["--qgis-min-version", "10.0"], "--qgis-min-version"),
        (["--no-setup", "--profile", "development"], "Use --setup"),
    ],
)
def test_invalid_create_options_write_nothing(
    tmp_path, monkeypatch, options, hint
):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["project", "create", "maps", "--no-input", *options]
    )
    assert result.exit_code == 2, result.output
    assert hint in result.stderr
    assert not list(tmp_path.iterdir())


def test_missing_name_without_input_prints_create_help(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["project", "create", "--no-input"])
    assert result.exit_code == 2, result.output
    assert "Specify NAME" in result.stderr
    assert "project create [NAME]" in result.stderr
    assert not list(tmp_path.iterdir())
