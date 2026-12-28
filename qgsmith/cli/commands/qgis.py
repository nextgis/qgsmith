import typer

from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.qgis.discovery.providers import (
    QgisDiscoveryProviderFactory,
)
from qgsmith.features.qgis.probe import QgisProbe
from qgsmith.features.qgis.service import QgisDiscoveryService


def detect_qgis(
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print discovery details."
    ),
) -> None:
    """Discover validated QGIS runtimes and store them in configure.json."""
    project = ProjectLocator().discover()
    service = QgisDiscoveryService(
        QgisDiscoveryProviderFactory().for_current_platform(), QgisProbe()
    )
    report = service.discover_with_report()
    cache = ConfigurationCache(project.root)
    cache.write_discovered(report.environments)
    if verbose:
        for line in report.lines():
            typer.echo(line)
    if not report.environments:
        typer.echo(f"No usable QGIS runtime found. Updated: {cache.path}")
        if not verbose and report.failures:
            typer.echo(
                f"Run `qgsmith qgis detect -v` to see {len(report.failures)} "
                "failure(s)."
            )
        return
    typer.echo(
        f"Found {len(report.environments)} validated QGIS environment(s):"
    )
    for index, environment in enumerate(report.environments, start=1):
        typer.echo(
            f"{index}. QGIS {environment.version} "
            f"({environment.environment_type.value}, {environment.source})"
        )
        typer.echo(f"   QGIS:   {environment.command.executable}")
        typer.echo(f"   Python: {environment.python_command.executable}")
        typer.echo(f"   Prefix: {environment.prefix}")
        typer.echo(f"   Plugins: {environment.standard_plugins_path}")
        if environment.process_command is not None:
            typer.echo(f"   Process: {environment.process_command.executable}")
    typer.echo(f"Cache written: {cache.path}")
