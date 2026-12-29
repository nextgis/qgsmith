from os.path import abspath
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
from qgsmith.cli.tables import Column
from qgsmith.features.build.staging import ComponentBuild, stage_forms

Inputs = Annotated[
    list[Path] | None,
    typer.Argument(
        metavar="FILE...", help="Configured input paths. Omit to use all."
    ),
]


def _paths(ctx: typer.Context, files: list[Path] | None) -> list[Path]:
    cwd = invocation(ctx).cwd
    return [Path(abspath(cwd / path)) for path in files or []]


def compile_forms(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Generate configured Python modules under build/PROJECT."""
    with ctx.obj.progress("Compiling forms"):
        paths = [
            str(path)
            for path in stage_forms(
                invocation(ctx).project(), _paths(ctx, files)
            )
        ]
    ctx.obj.detail(f"Generated {len(paths)} form module(s)")
    ctx.obj.result(
        {"paths": paths},
        "\n".join(paths)
        or "Form compilation disabled: set tool.qgsmith.forms.files",
    )


def list_forms(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List Designer sources, generated modules and build status."""
    show_components(ctx, "forms", files)


def check_forms(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Validate Designer forms and test compilation without publishing."""
    check_components(ctx, "forms", files)


def check_components(
    ctx: typer.Context, component: str, files: list[Path] | None
) -> None:
    with ctx.obj.progress(f"Checking {component}"):
        paths = ComponentBuild(invocation(ctx).project()).run(
            component, _paths(ctx, files)
        )
    ctx.obj.result(
        {"paths": [str(path) for path in paths]},
        f"Checked {len(paths)} {component} module(s)",
    )


def show_components(
    ctx: typer.Context, component: str, files: list[Path] | None
) -> None:
    rows = ComponentBuild(invocation(ctx).project()).inventory(
        component, _paths(ctx, files)
    )
    columns = (Column("Source"), Column("Module"), Column("Status"))
    text = [(row["source"], row["target"], row["status"]) for row in rows]
    if component == "resources":
        columns += (Column("Bytes", numeric=True), Column("Qt path"))
        text = [
            (
                *summary,
                str(entry["size"]),
                f"{entry['source']} → {entry['qtPath']}",
            )
            for summary, row in zip(text, rows, strict=True)
            for entry in row["entries"]
            or [{"size": 0, "source": "", "qtPath": "(empty)"}]
        ]
    ctx.obj.table(rows, columns, text, empty=f"No {component} configured.")
