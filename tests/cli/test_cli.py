from pathlib import Path

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app


def test_mvp_commands_have_help() -> None:
    runner = CliRunner()
    for arguments in (
        ("qgis", "detect", "--help"),
        ("config", "pre-commit", "--help"),
        ("config", "vscode", "--help"),
    ):
        result = runner.invoke(app, list(arguments))
        assert result.exit_code == 0, result.output
        assert "Usage:" in result.output


def test_short_help_is_available() -> None:
    result = CliRunner().invoke(app, ["qgis", "detect", "-h"])

    assert result.exit_code == 0, result.output


def test_create_help_is_available() -> None:
    result = CliRunner().invoke(app, ["create", "--help"])

    assert result.exit_code == 0, result.output
    assert "--qgis-min-version" in result.output
    assert "--with-tests" in result.output


def test_create_creates_project_via_cli(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "create",
            str(tmp_path),
            "--name",
            "my-plugin",
            "--layout",
            "src",
            "--with-tests",
            "--no-init",
        ],
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "pyproject.toml").is_file()
    assert (tmp_path / "src" / "my_plugin" / "__init__.py").is_file()
    assert (tmp_path / "tests" / "test_plugin.py").is_file()


def test_create_uses_cwd_when_no_path_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    result = runner.invoke(app, ["create", "--name", "my-plugin", "--no-init"])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "pyproject.toml").is_file()


def test_init_help_is_available() -> None:
    result = CliRunner().invoke(app, ["init", "--help"])

    assert result.exit_code == 0, result.output
    assert "--qgis" in result.output
    assert "--no-venv" in result.output
