import typer

from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    Quiet,
    Verbose,
)
from qgsmith.cli.tables import Column
from qgsmith.features.qgis.service import QgisDiscoveryService


def list_qgis(
    ctx: typer.Context,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Find QGIS installations without probing runtimes or writing a cache."""
    output = ctx.obj
    with output.progress("Discovering QGIS installations"):
        service = QgisDiscoveryService.for_current_platform()
        installations = service.installations()
    data = [
        {
            "executable": str(item.command.executable),
            "type": item.environment_type.value,
            "source": item.source,
            "version": None,
        }
        for item in installations
    ]
    output.detail(
        "Discovery does not run QGIS or validate its Python environment."
    )
    rows = [
        (
            " ".join(candidate.command.invocation()),
            item["type"],
            item["source"],
            "Unknown",
        )
        for candidate, item in zip(installations, data, strict=True)
    ]
    output.table(
        data,
        (
            Column("Executable"),
            Column("Type"),
            Column("Source"),
            Column("Version"),
        ),
        rows,
        empty="No QGIS installations found in the usual system locations.",
    )
