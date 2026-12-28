from pathlib import Path
from typing import Annotated

import typer

from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.project.creation.initializer import (
    CreateOptions,
    ProjectInitializer,
)
from qgsmith.features.project.setup import (
    InitError,
    InitOptions,
    ProjectConfigurator,
)


def create_project(
    path: Annotated[Path, typer.Argument(help="Directory to create.")] = Path(
        "."
    ),
    name: str | None = typer.Option(None, "--name"),
    qgis_min: str = typer.Option("3.40", "--qgis-min-version"),
    qgis_max: str = typer.Option("4.99", "--qgis-max-version"),
    with_tests: bool = typer.Option(False, "--with-tests"),
    force: bool = typer.Option(False, "--force"),
    layout: str = typer.Option(
        "root",
        "--layout",
        help="Source layout: 'src' (src/<package>) or 'root' (<package>).",
    ),
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution to configure (vanilla, nextgis, ...).",
    ),
    profile: str | None = typer.Option(None, "--profile"),
    no_init: bool = typer.Option(
        False, "--no-init", help="Skip the init step after scaffolding."
    ),
    no_venv: bool = typer.Option(False, "--no-venv"),
    no_vscode: bool = typer.Option(False, "--no-vscode"),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print configuration details."
    ),
) -> None:
    """Create a QGIS plugin project and prepare it for development."""
    project_name = (name or path.resolve().name).strip()
    root = ProjectInitializer().initialize(
        path,
        CreateOptions(
            name=project_name,
            qgis_min_version=qgis_min,
            qgis_max_version=qgis_max,
            with_tests=with_tests,
            force=force,
            layout=layout,
            progress=typer.echo if verbose else None,
        ),
    )
    typer.echo(f"Created QGIS plugin project: {root}")
    if no_init:
        typer.echo("Run `qgsmith init` to prepare the project.")
        return
    project = ProjectLocator().discover(root)
    try:
        configuration = ProjectConfigurator(project).initialize(
            InitOptions(
                distribution=qgis,
                profile=profile,
                no_venv=no_venv,
                no_vscode=no_vscode,
            ),
            progress=typer.echo if verbose else None,
        )
    except InitError as error:
        typer.echo(f"Scaffold created, but init failed: {error}", err=True)
        typer.echo("Run `qgsmith init` later to finish preparation.")
        return
    typer.echo(f"Configured QGIS target: {configuration.active}")
    typer.echo("Next: run `qgsmith install` to load the plugin in QGIS.")


def initialize_project(
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS distribution to configure."
    ),
    profile: str | None = typer.Option(None, "--profile"),
    no_venv: bool = typer.Option(False, "--no-venv"),
    no_vscode: bool = typer.Option(False, "--no-vscode"),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print configuration details."
    ),
) -> None:
    """Prepare an existing project: QGIS, profile, venv, VS Code."""
    project = ProjectLocator().discover()
    configurator = ProjectConfigurator(project)
    configuration = configurator.initialize(
        InitOptions(
            distribution=qgis,
            profile=profile,
            no_venv=no_venv,
            no_vscode=no_vscode,
        ),
        progress=typer.echo if verbose else None,
    )
    typer.echo(f"Configured QGIS target: {configuration.active}")
    typer.echo(
        f"Configuration written: {ConfigurationCache(project.root).path}"
    )
