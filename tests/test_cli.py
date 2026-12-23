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


def test_init_help_is_available() -> None:
    result = CliRunner().invoke(app, ["init", "--help"])

    assert result.exit_code == 0, result.output
    assert "--qgis" in result.output
    assert "--no-venv" in result.output
