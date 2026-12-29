# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
from typing import Annotated

import tomlkit
import typer

from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    Output,
    PartialFailure,
    Quiet,
    invocation,
)
from qgsmith.cli.selection import choose
from qgsmith.features.project.migration.plan import (
    MigrationPlan,
    ProjectMigration,
    Source,
)


def migrate(
    ctx: typer.Context,
    origin: Annotated[
        Source | None,
        typer.Option(
            "--from",
            help="Select a configuration or import only metadata.txt.",
        ),
    ] = None,
    source: Annotated[
        Path | None,
        typer.Option(
            "--source",
            help="Plugin directory relative to the current directory.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview additions without writing or deleting files.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Apply changes without prompting. Skip optional cleanup.",
        ),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option(
            "--no-input",
            help="Disable interactive selection and confirmation.",
        ),
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Import QGIS metadata, NextGIS setup, pb_tool or qgis-plugin-ci."""
    command = invocation(ctx)
    output: Output = ctx.obj
    migration = ProjectMigration(command.explicit_project or command.cwd)
    interactive = output.can_prompt(no_input)
    if origin is None:
        origin = _select(migration.choices(), output, interactive)
    plan = migration.prepare(origin, command.path(source))
    for warning in plan.warnings:
        output.warning(warning)
    inputs = [p.relative_to(plan.root).as_posix() for p in plan.inputs]
    preview = f"Import from: {', '.join(inputs)}\nTarget: {plan.target}\n"
    if plan.replaced:
        preview += "Replace: " + ", ".join(plan.replaced) + "\n"
    changed = bool(plan.additions or plan.replaced)
    preview += (
        tomlkit.dumps(plan.additions) if plan.additions else "No additions."
    )
    cleaned = False
    if not dry_run:
        if not yes and interactive:
            typer.echo(preview, err=True)
            if changed and not typer.confirm("Apply these changes?", err=True):
                raise OperationError("Migration cancelled")
        elif not yes and changed:
            raise typer.BadParameter(
                "Specify --yes to migrate without input, or use --dry-run"
            )
        plan.apply()
        if interactive and not yes and not plan.cleanup_blocked:
            cleaned = _cleanup(plan, inputs)
    data = {
        "path": str(plan.target),
        "inputs": inputs,
        "additions": plan.additions,
        "replaced": plan.replaced,
        "dryRun": dry_run,
        "cleaned": cleaned,
    }
    status = f"Updated {plan.target}" if changed else "No additions."
    if cleaned:
        status += "\nRemoved legacy inputs."
    output.result(data, preview if dry_run else status)


def _select(
    choices: list[Source], output: Output, interactive: bool
) -> Source:
    if len(choices) == 1:
        return choices[0]
    if not interactive:
        raise typer.BadParameter(
            "Choose a configuration with --from: "
            + ", ".join(item.value for item in choices)
        )
    index = choose(
        output,
        "Which configuration should be imported with metadata.txt?",
        [item.value for item in choices],
    )
    return choices[index]


def _cleanup(plan: MigrationPlan, inputs: list[str]) -> bool:
    sections = {
        "pyproject.toml": f" [tool.{plan.legacy_table}]",
        "setup.cfg": " [qgis-plugin-ci]",
    }
    targets = [
        name + sections.get(name, "")
        for name in inputs
        if name != "pyproject.toml" or plan.legacy_table
    ]
    if not targets:
        return False
    typer.echo("Remove: " + ", ".join(targets), err=True)
    if plan.warnings:
        typer.echo(
            "Some settings may be lost. Review the warnings before deleting.",
            err=True,
        )
    if not typer.confirm(
        "Delete these files or sections?", default=False, err=True
    ):
        return False
    try:
        plan.cleanup()
    except (OSError, ValueError) as error:
        raise PartialFailure(
            f"Project saved; cleanup incomplete: {error}",
            data={"path": str(plan.target), "cleaned": False},
        ) from error
    return True
