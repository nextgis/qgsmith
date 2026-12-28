from pathlib import Path
from typing import Annotated

import typer

from qgsmith.features.package.packager import PackOptions, PluginPackager
from qgsmith.features.package.publishing.plan import plan
from qgsmith.features.package.publishing.policy import CHECKLIST
from qgsmith.features.package.publishing.service import (
    prepare_submission,
    prepare_target,
    publish,
    review_qgis,
    snapshot,
)
from qgsmith.features.package.validation.check import check
from qgsmith.features.project.context import ProjectLocator

Archive = Annotated[
    Path | None,
    typer.Argument(help="Plugin ZIP. Omit to build from the current project."),
]


def check_plugin(
    archive: Archive = None,
    qgis: bool = typer.Option(
        False,
        "--qgis",
        help="Check the QGIS policy, public links and Git sources.",
    ),
    offline: bool = typer.Option(
        False, "--offline", help="Skip public checks with --qgis."
    ),
) -> None:
    """Check ZIP layout, metadata, Python syntax, Bandit and secrets."""
    project = ProjectLocator().discover()
    artifact = check(project, archive)
    for warning in artifact.advisories:
        typer.echo(f"Advisory: {warning}", err=True)
    if qgis:
        review_qgis(project, artifact, typer.echo, online=not offline)
        for key, question in CHECKLIST.items():
            typer.echo(f"[ ] {key}: {question}")
    typer.echo(f"Checked {artifact.path} (SHA-256: {artifact.digest})")


def publish_plugin(
    ctx: typer.Context,
    archive: Archive = None,
    target: Annotated[
        list[str] | None,
        typer.Option(
            "--target", "-t", help="Named destination. Repeat to combine."
        ),
    ] = None,
    all_targets: bool = typer.Option(
        False, "--all", help="Select every configured destination."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Check the ZIP and show the plan offline."
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Replace a conflicting same-name ZIP on GitHub, GitLab or Repka.",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Confirm publication."
    ),
) -> None:
    """Publish one checked ZIP to selected repositories."""
    if bool(target) == all_targets:
        typer.echo(ctx.get_help(), err=True)
        raise typer.BadParameter("Specify --target or --all")
    project = ProjectLocator().discover()
    with snapshot(project, archive) as artifact:
        targets = plan(project, artifact, target or [], all_targets)
        if replace:
            if all(item.provider == "qgis" for item in targets):
                raise typer.BadParameter("QGIS replacement is unsupported")
            typer.echo("Replace conflicting ZIPs outside QGIS; keep Git tags.")
        typer.echo(f"{artifact.path.name} SHA-256: {artifact.digest}")
        for warning in artifact.advisories:
            typer.echo(f"Advisory: {warning}", err=True)
        for item in targets:
            typer.echo(item.describe())
        if dry_run:
            if any(item.provider == "qgis" for item in targets):
                review_qgis(project, artifact, typer.echo, online=False)
                for key, question in CHECKLIST.items():
                    typer.echo(f"[ ] {key}: {question}")
            return
        if not yes:
            typer.confirm("Publish this ZIP?", abort=True)

        def prepare(destination, checked):
            if destination.provider == "qgis":
                return prepare_submission(
                    project,
                    checked,
                    typer.echo,
                    lambda key, text: typer.confirm(
                        f"{key}: {text}", default=False
                    ),
                )
            return prepare_target(destination, checked, replace=replace)

        publish(targets, artifact, prepare, typer.echo)


def pack_plugin(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output", "-o", help="Output directory (default: dist/)."
        ),
    ] = None,
) -> None:
    """Build a distributable zip archive of the plugin."""
    project = ProjectLocator().discover()
    archive = PluginPackager(project).pack(PackOptions(output=output))
    typer.echo(str(archive))
