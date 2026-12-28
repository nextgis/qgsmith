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
from qgsmith.features.build.staging import stage_forms


def compile_forms(
    ctx: typer.Context,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Generate configured Python modules under build/PROJECT."""
    with ctx.obj.progress("Compiling forms"):
        paths = [str(path) for path in stage_forms(invocation(ctx).project())]
    ctx.obj.detail(f"Generated {len(paths)} form module(s)")
    ctx.obj.result(
        {"paths": paths},
        "\n".join(paths)
        or "Form compilation disabled: set tool.qgsmith.forms.files",
    )
