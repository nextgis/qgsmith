from pathlib import Path
from typing import Annotated

import typer

from qgsmith.features.plugin.installer import (
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.qgis.distribution import QgisDistribution


def install_plugin(
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution (default: active target from configure.json).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Install into this directory."),
    ] = None,
    editable: bool = typer.Option(
        False, "--editable", help="Link files to the source tree."
    ),
    force: bool = typer.Option(
        False, "--force", help="Overwrite an existing installation."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
) -> None:
    """Install the plugin into the configured QGIS target or an output."""
    project = ProjectLocator().discover()
    distribution = None
    if qgis is not None:
        try:
            distribution = QgisDistribution(qgis)
        except ValueError as error:
            raise ValueError(
                f"Unknown QGIS distribution: {qgis!r}; expected one of: "
                + ", ".join(item.value for item in QgisDistribution)
            ) from error
    path = PluginInstaller(project).install(
        InstallOptions(
            distribution=distribution,
            output=output,
            editable=editable,
            force=force,
            interactive=not yes,
        )
    )
    typer.echo(f"Installed {project.name} to {path}")


def uninstall_plugin(
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution (default: active target from configure.json).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Remove from this directory."),
    ] = None,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
) -> None:
    """Remove an installed plugin from the configured target or output."""
    project = ProjectLocator().discover()
    distribution = None
    if qgis is not None:
        try:
            distribution = QgisDistribution(qgis)
        except ValueError as error:
            raise ValueError(
                f"Unknown QGIS distribution: {qgis!r}; expected one of: "
                + ", ".join(item.value for item in QgisDistribution)
            ) from error
    path = PluginInstaller(project).uninstall(
        InstallOptions(
            distribution=distribution,
            output=output,
            interactive=not yes,
        )
    )
    typer.echo(f"Removed {project.name} from {path}")
