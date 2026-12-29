"""Register and run the qgsmith command-line application."""

from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.commands import (
    forms,
    i18n,
    package,
    plugin,
    project,
    project_check,
    qgis,
    resources,
    tools,
)
from qgsmith.cli.help import HelpCommand, HelpGroup
from qgsmith.cli.runtime import Invocation

app = typer.Typer(
    name="qgsmith",
    cls=HelpGroup,
    help="QGIS plugin development toolkit.",
    epilog=(
        "qgsmith project create maps --no-setup\n"
        "qgsmith --project ./maps project build"
    ),
    invoke_without_command=True,
    no_args_is_help=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    add_completion=False,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"qgsmith {version('qgsmith')}")
        raise typer.Exit()


@app.callback()
def root(
    ctx: typer.Context,
    project_dir: Annotated[
        Path | None,
        typer.Option(
            "--project", metavar="PATH", help="Use the plugin project in PATH."
        ),
    ] = None,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_show_version,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    cwd = Path.cwd()
    ctx.obj = Invocation(
        cwd, cwd / project_dir if project_dir is not None else None
    )
    _group_help(ctx)


def _group_help(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


def _group(
    name: str, summary: str, actions: tuple[tuple[str, Callable, str], ...]
) -> None:
    group = typer.Typer(
        cls=HelpGroup,
        help=summary,
        callback=_group_help,
        invoke_without_command=True,
        no_args_is_help=False,
        rich_markup_mode=None,
    )
    for action, callback, example in actions:
        group.command(
            action, cls=HelpCommand, epilog=f"qgsmith {name} {example}"
        )(callback)
    app.add_typer(group, name=name)


_group(
    "project",
    "Create, configure and build plugin projects.",
    (
        (
            "create",
            project.create_project,
            "create\n"
            "qgsmith project create maps --template processing --layout src "
            "--no-input --no-setup",
        ),
        ("setup", project.initialize_project, "setup --profile default"),
        ("info", project.info_project, "info --json"),
        ("check", project_check.check_project, "check --strict --json"),
        ("build", project.build_project, "build --json"),
        ("clean", project.clean_project, "clean --all --dry-run"),
    ),
)
_group(
    "plugin",
    "Install and manage the project plugin.",
    (
        ("install", plugin.install_plugin, "install -e -o sandbox"),
        ("uninstall", plugin.uninstall_plugin, "uninstall -o sandbox"),
    ),
)
_group(
    "package",
    "Build, inspect and publish plugin packages.",
    (
        ("build", package.pack_plugin, "build -o artifacts"),
        ("info", package.info_package, "info dist/maps-0.1.0.zip --tree"),
        ("check", package.check_plugin, "check dist/maps-0.1.0.zip"),
        ("publish", package.publish_plugin, "publish --all --dry-run"),
    ),
)
_group(
    "tools",
    "Configure development tools.",
    (
        ("list", tools.list_tools, "list --json"),
        ("setup", tools.setup_tools, "setup --all --dry-run"),
        ("check", tools.check_tools, "check ruff pre-commit"),
    ),
)
_group(
    "qgis",
    "Discover QGIS installations.",
    (("list", qgis.list_qgis, "list --json"),),
)
_group(
    "forms",
    "Manage Qt Designer forms.",
    (
        ("list", forms.list_forms, "list --json"),
        ("check", forms.check_forms, "check"),
        ("compile", forms.compile_forms, "compile"),
    ),
)
_group(
    "resources",
    "Manage Qt resource collections.",
    (
        ("list", resources.list_resources, "list --json"),
        ("check", resources.check_resources, "check"),
        ("compile", resources.compile_resources, "compile"),
    ),
)
_group(
    "i18n",
    "Manage translations and language catalogs.",
    (
        ("setup", i18n.setup, "setup"),
        ("add", i18n.add, "add de"),
        ("list", i18n.list_catalogs, "list --json"),
        ("remove", i18n.remove_language, "remove de --dry-run"),
        ("update", i18n.update, "update --dry-run"),
        ("check", i18n.check, "check"),
        ("stats", i18n.stats, "stats"),
        ("compile", i18n.compile_catalogs, "compile"),
        ("convert", i18n.convert, "convert de.ts de.xlf"),
        ("merge", i18n.merge, "merge de.ts de.xlf"),
        ("extract", i18n.extract, "extract"),
    ),
)


def main() -> None:
    """Run the qgsmith command-line application."""
    app(prog_name="qgsmith")
