# SPDX-License-Identifier: GPL-2.0-or-later

import logging
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer
from tomlkit.exceptions import TOMLKitError

from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    Quiet,
    Verbose,
    invocation,
    message,
)
from qgsmith.cli.tables import Column, print_rows
from qgsmith.features.build.project_checks import (
    ComponentCheck,
    ProjectCheck,
    checks,
)
from qgsmith.features.project.context import (
    ProjectLocator,
    ProjectNotFoundError,
)


def check_project(
    ctx: typer.Context,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict", help="Treat warnings and stale catalogs as errors."
        ),
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
) -> None:
    """Check readiness for packaging without writing build or project files."""
    command = invocation(ctx)
    locator = ProjectLocator()
    project = None
    failure = None
    try:
        project = (
            locator.at(command.explicit_project)
            if command.explicit_project is not None
            else locator.discover(command.cwd)
        )
    except (ValueError, OSError, TOMLKitError, ProjectNotFoundError) as error:
        failure = error
    if project is None:
        results = checks()
        results[0].report(str(failure))
        for component in results[1:]:
            component.skip("Project configuration could not be loaded")
    else:
        results = ProjectCheck(project, strict=strict).run(ctx.obj.progress)
    root = (
        project.root
        if project is not None
        else command.explicit_project or command.cwd
    )
    _report(ctx, root, results)


def _report(
    ctx: typer.Context, root: Path, results: Sequence[ComponentCheck]
) -> None:
    output = ctx.obj
    complete = not any(component.failed for component in results)
    if not output.json:
        print_rows(
            output.console(),
            (Column("Component"), Column("Status")),
            [(item.name, item.status) for item in results],
        )
    for component in results:
        _diagnostics(ctx, component)
    output.result(
        {
            "project": str(root),
            "complete": complete,
            "components": [_component_data(item) for item in results],
        },
        "Project checks passed." if complete else "Project checks failed.",
        complete=complete,
    )
    if not complete:
        raise typer.Exit(1)


def _component_data(item: ComponentCheck) -> dict:
    return {
        "name": item.name,
        "status": item.status,
        "diagnostics": [
            {**asdict(finding), "reason": message(finding.reason)}
            for finding in item.findings
        ],
    }


def _diagnostics(ctx: typer.Context, component: ComponentCheck) -> None:
    for finding in component.findings:
        reason = message(f"{component.name}: {finding.reason}")
        if finding.level == "warning":
            ctx.obj.warning(reason)
        elif finding.level == "error":
            ctx.obj.log(logging.ERROR, reason)
            if not ctx.obj.json:
                ctx.obj.diagnostic("error", reason, "red")
