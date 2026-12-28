import typer
from tomlkit.exceptions import TOMLKitError

from qgsmith.features.build.staging import stage_forms
from qgsmith.features.project.context import (
    ProjectLocator,
    ProjectNotFoundError,
)


def compile_forms() -> None:
    """Generate configured Python modules under build/PROJECT."""
    try:
        paths = stage_forms(ProjectLocator().discover())
    except (ValueError, OSError, ProjectNotFoundError, TOMLKitError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    if not paths:
        typer.echo("Form compilation disabled: set tool.qgsmith.forms.files")
    for path in paths:
        typer.echo(path)
