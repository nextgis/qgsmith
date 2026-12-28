from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    Quiet,
    Verbose,
    invocation,
)
from qgsmith.features.plugin.installer import (
    InstallOptions,
    PluginInstaller,
)


def install_plugin(
    ctx: typer.Context,
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS path, version or distribution (default: active target).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Install into this directory."),
    ] = None,
    editable: bool = typer.Option(
        False, "--editable", "-e", help="Link files to the source tree."
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Overwrite an existing installation."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Install the plugin into the configured QGIS target or an output."""
    command = invocation(ctx)
    project = command.project()
    options = InstallOptions(
        qgis=command.qgis_selector(qgis),
        output=command.path(output),
        editable=editable,
        force=force,
    )
    ctx.obj.detail(f"Installing {project.package_name}")
    with ctx.obj.progress("Building and installing plugin"):
        path = PluginInstaller(project).install(options)
    ctx.obj.success(
        {"path": str(path), "package": project.name},
        "Installed",
        f"{project.name} to {path}",
    )


def uninstall_plugin(
    ctx: typer.Context,
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS path, version or distribution (default: active target).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Remove from this directory."),
    ] = None,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Do not read input; requires --yes."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Remove an installed plugin from the configured target or output."""
    if not yes and not ctx.obj.can_prompt(no_input):
        raise typer.BadParameter("Specify --yes to uninstall without input")
    command = invocation(ctx)
    project = command.project()

    def approve(path: Path) -> bool:
        if yes:
            return True
        return typer.confirm(
            f"Remove {project.name} from {path}? "
            "This deletes the installed files",
            default=False,
            err=True,
        )

    ctx.obj.detail(f"Checking ownership of {project.package_name}")
    path = PluginInstaller(project).uninstall(
        InstallOptions(
            qgis=command.qgis_selector(qgis),
            output=command.path(output),
        ),
        confirm=approve,
    )
    ctx.obj.success(
        {"path": str(path), "package": project.name},
        "Removed",
        f"{project.name} from {path}",
    )
