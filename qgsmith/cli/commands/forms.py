# SPDX-License-Identifier: GPL-2.0-or-later

from os.path import abspath
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.commands._qgis_context import LaunchContext
from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    Output,
    Quiet,
    Verbose,
    invocation,
)
from qgsmith.cli.tables import Column
from qgsmith.features.build.staging import ComponentBuild, stage_forms
from qgsmith.features.forms.preview import FormPreviewError, PreviewRuntime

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
    """Stage configured forms as Python modules or original .ui files."""
    project = invocation(ctx).project()
    compile_enabled = project.settings("forms").get("compile", True)
    action = "Compiling forms" if compile_enabled else "Copying forms"
    if project.settings("forms").get("overrides"):
        action = "Processing forms"
    with ctx.obj.progress(action):
        paths = [
            str(path) for path in stage_forms(project, _paths(ctx, files))
        ]
    ctx.obj.detail(f"Staged {len(paths)} form file(s)")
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
    """List Designer sources, build targets and status."""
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
    """Validate Designer forms and test configured compilation."""
    check_components(ctx, "forms", files)


def preview_form(
    ctx: typer.Context,
    file: Annotated[
        Path, typer.Argument(metavar="FILE", help="Qt Designer .ui file.")
    ],
    qgis: Annotated[
        str | None,
        typer.Option(
            "--qgis", metavar="SELECTOR", help="Select a QGIS runtime."
        ),
    ] = None,
    no_input: Annotated[
        bool, typer.Option("--no-input", help="Do not prompt to select QGIS.")
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Open a trusted Designer form in QGIS Python until its window closes.

    Uses temporary QGIS settings. Custom widgets can load Python code.
    """
    call = invocation(ctx)
    form = Path(abspath(call.cwd / file))
    if form.suffix.lower() != ".ui" or not form.is_file():
        raise typer.BadParameter(
            f"Choose an existing Qt Designer .ui file: {form}",
            param_hint="FILE",
        )

    output: Output = ctx.obj
    runtime = _preview_runtime(ctx, qgis, no_input)
    output.detail(f"Using QGIS {runtime.version} at {runtime.executable}")
    try:
        stage = f"Previewing {form} (close the window to finish)"
        with output.progress(stage):
            runtime.show(form)
    except FormPreviewError as error:
        raise OperationError(str(error)) from error
    output.success({"file": str(form)}, "Preview closed:", str(form))


def _preview_runtime(
    ctx: typer.Context, selector: str | None, no_input: bool
) -> PreviewRuntime:
    """Resolve the QGIS Python runtime before launching the form itself."""
    selected = LaunchContext(ctx).environment(
        selector, no_input=no_input, service=PreviewRuntime.discovery()
    )
    return PreviewRuntime(selected)


def check_components(
    ctx: typer.Context, component: str, files: list[Path] | None
) -> None:
    with ctx.obj.progress(f"Checking {component}"):
        paths = ComponentBuild(invocation(ctx).project()).run(
            component, _paths(ctx, files)
        )
    kind = "file" if component == "forms" else "module"
    ctx.obj.result(
        {"paths": [str(path) for path in paths]},
        f"Checked {len(paths)} {component} {kind}(s)",
    )


def show_components(
    ctx: typer.Context, component: str, files: list[Path] | None
) -> None:
    rows = ComponentBuild(invocation(ctx).project()).inventory(
        component, _paths(ctx, files)
    )
    target = "Target" if component == "forms" else "Module"
    columns = (Column("Source"), Column(target), Column("Status"))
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
