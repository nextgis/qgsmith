"""Register and run the qgsmith command-line application."""

import typer

from qgsmith.cli.commands import (
    forms,
    i18n,
    package,
    plugin,
    project,
    qgis,
    tools,
)

_CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}

app = typer.Typer(
    help="QGIS plugin development helper.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
qgis_app = typer.Typer(
    help="Discover and inspect QGIS runtimes.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
config_app = typer.Typer(
    help="Configure project development tools.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
i18n_app = typer.Typer(
    help="Maintain Qt translation catalogs and compile plugin translations.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
forms_app = typer.Typer(
    help="Compile Qt Designer forms.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
app.add_typer(qgis_app, name="qgis")
app.add_typer(config_app, name="config")
app.add_typer(i18n_app, name="i18n")
app.add_typer(forms_app, name="forms")

forms_app.command("compile")(forms.compile_forms)
app.command("check")(package.check_plugin)
app.command("publish")(package.publish_plugin)
app.command("create")(project.create_project)
app.command("init")(project.initialize_project)
app.command("install")(plugin.install_plugin)
app.command("uninstall")(plugin.uninstall_plugin)
app.command("pack")(package.pack_plugin)
qgis_app.command("detect")(qgis.detect_qgis)
config_app.command("pre-commit")(tools.configure_pre_commit)
config_app.command("vscode")(tools.configure_vscode)
i18n_app.command("setup")(i18n.setup)
i18n_app.command("add")(i18n.add)
i18n_app.command("update")(i18n.update)
i18n_app.command("check")(i18n.check)
i18n_app.command("stats")(i18n.stats)
i18n_app.command("compile")(i18n.compile_catalogs)
i18n_app.command("convert")(i18n.convert)
i18n_app.command("merge")(i18n.merge)
i18n_app.command("extract")(i18n.extract)


def main() -> None:
    """Run the qgsmith command-line application."""
    try:
        app()
    except (OSError, RuntimeError, ValueError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise SystemExit(1) from None
