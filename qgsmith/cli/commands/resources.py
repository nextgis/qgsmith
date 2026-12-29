# SPDX-License-Identifier: GPL-2.0-or-later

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
from qgsmith.features.build.staging import ComponentBuild

from .forms import Inputs, _paths, check_components, show_components


def list_resources(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List Qt resource collections, members and generated modules."""
    show_components(ctx, "resources", files)


def check_resources(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Validate configured resources and test rcc without publishing."""
    check_components(ctx, "resources", files)


def compile_resources(
    ctx: typer.Context,
    files: Inputs = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Compile configured resources under build/PROJECT."""
    with ctx.obj.progress("Compiling resources"):
        paths = [
            str(path)
            for path in ComponentBuild(invocation(ctx).project()).run(
                "resources", _paths(ctx, files), write=True
            )
        ]
    ctx.obj.result(
        {"paths": paths}, "\n".join(paths) or "No resources configured."
    )
