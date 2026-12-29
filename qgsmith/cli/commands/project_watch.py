# SPDX-License-Identifier: GPL-2.0-or-later

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.commands._qgis_context import LaunchContext
from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    LogFile,
    LogLevel,
    OperationError,
    Output,
    Quiet,
    Verbose,
    invocation,
    message,
)
from qgsmith.features.profile.resolver import ProfileError
from qgsmith.features.project.configuration import ConfigurationError
from qgsmith.features.project.watch import ProjectWatch, WatchCycle
from qgsmith.features.qgis.launch import QgisLauncher
from qgsmith.features.qgis.probe import QgisProbeError
from qgsmith.features.qgis.processes import ProcessError, list_processes


def watch_project(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            metavar="PATH",
            help="Output directory (default: build.output or build/).",
        ),
    ] = None,
    no_reload: Annotated[
        bool, typer.Option("--no-reload", help="Build without plugin reload.")
    ] = False,
    run: Annotated[
        bool,
        typer.Option(
            "--run", help="Start QGIS if absent after a successful build."
        ),
    ] = False,
    qgis: Annotated[
        str | None,
        typer.Option("--qgis", metavar="SELECTOR", help="QGIS for --run."),
    ] = None,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile", "-p", metavar="NAME", help="Profile for --run."
        ),
    ] = None,
    user: Annotated[
        bool, typer.Option("--user", help="Use a user profile for --run.")
    ] = False,
    isolated: Annotated[
        bool,
        typer.Option("--isolated", help="Use an isolated profile for --run."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Do not prompt for a launch target."),
    ] = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Build once and rebuild after grouped edits until Ctrl+C."""
    command = invocation(ctx)
    project = command.project()
    presentation: Output = ctx.obj
    if not run and (
        qgis is not None or profile is not None or user or isolated
    ):
        raise typer.BadParameter("Specify --run to select a launch target")
    if user and isolated:
        raise typer.BadParameter("Specify either --user or --isolated")

    launch = (
        _LaunchRequest(qgis, profile, user, isolated, no_input)
        if run
        else None
    )
    watcher = ProjectWatch(
        project, command.path(output), log_file=command.path(log_file)
    )
    if not no_reload:
        presentation.warning(
            "Automatic plugin reload is unavailable. "
            "Reload the plugin in QGIS manually."
        )
    if not presentation.quiet:
        typer.echo(
            f"Watching {message(project.root)} (Ctrl+C to stop)", err=True
        )
    _watch(ctx, watcher, launch)


def _watch(
    ctx: typer.Context, watcher: ProjectWatch, launch: "_LaunchRequest | None"
) -> None:
    output: Output = ctx.obj
    changes = watcher.changes()
    launch_failed = False
    build_failed = False
    completed = False
    try:
        while True:
            with _activity(output, "Waiting for changes"):
                batch = next(changes)
            with _activity(output, "Building plugin"):
                cycle = watcher.build(batch)
            _show_cycle(output, cycle)
            build_failed = cycle.package is None
            completed = True
            if launch is not None and not build_failed:
                launch_failed = not launch.attempt(ctx)
                launch = None
    except KeyboardInterrupt:
        if not output.quiet:
            typer.echo("Stopped watching.", err=True)
        if (
            not completed
            or build_failed
            or launch_failed
            or launch is not None
        ):
            raise typer.Exit(1) from None


@contextmanager
def _activity(output: Output, stage: str) -> Iterator[None]:
    if output.can_animate(stderr=True):
        with output.progress(stage):
            yield
    else:
        output.stage = stage
        yield


def _show_cycle(output: Output, cycle: WatchCycle) -> None:
    for path in cycle.changes:
        output.detail(f"Changed: {path}")
    if cycle.package is None:
        reason = f"Build failed: {message(cycle.error)}. Watching for changes."
        output.log(logging.ERROR, reason)
        output.diagnostic("error", reason, "red")
        return
    path = message(cycle.package)
    suffix = f" ({len(cycle.changes)} changed)" if cycle.changes else ""
    typer.echo(f"Built {path}{suffix}")
    output.log(logging.INFO, f"Built {path}{suffix}")


@dataclass(frozen=True)
class _LaunchRequest:
    qgis: str | None
    profile: str | None
    user: bool
    isolated: bool
    no_input: bool

    def attempt(self, ctx: typer.Context) -> bool:
        output: Output = ctx.obj
        try:
            status = self._start_if_absent(ctx)
        except (OperationError, OSError, ValueError, typer.Abort) as error:
            reason = message(error) or "Launch cancelled."
            output.log(logging.ERROR, reason)
            output.diagnostic("error", f"QGIS launch skipped: {reason}", "red")
            return False
        typer.echo(status)
        return True

    def _start_if_absent(self, ctx: typer.Context) -> str:
        try:
            target = LaunchContext(ctx, require_project=True)
            environment = target.environment(self.qgis, no_input=self.no_input)
            profile = target.profile(
                environment,
                self.profile,
                user=self.user,
                isolated=self.isolated,
            )
            processes = list_processes()
        except (
            ConfigurationError,
            ProcessError,
            ProfileError,
            QgisProbeError,
        ) as error:
            raise OperationError(str(error)) from error
        uncertain = []
        for process in processes:
            if process.profile is not None and process.profile != profile.name:
                continue
            # A matching name is insufficient to identify the profile root.
            # Do not start a potential duplicate without the profile root.
            uncertain.append(str(process.pid))
        if uncertain:
            raise OperationError(
                f"Cannot rule out an existing QGIS for {profile} "
                f"(PID {', '.join(uncertain)})."
            )
        process = QgisLauncher(
            environment, target.invocation.cwd
        ).start_desktop(profile)
        return (
            f"Started QGIS (PID {process.pid}) with profile {message(profile)}"
        )
