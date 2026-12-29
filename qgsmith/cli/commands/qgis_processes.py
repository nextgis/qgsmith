# SPDX-License-Identifier: GPL-2.0-or-later

from typing import Annotated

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
    message,
)
from qgsmith.cli.selection import choose
from qgsmith.cli.tables import Column
from qgsmith.features.qgis.processes import (
    ProcessError,
    ProcessService,
    QgisProcess,
    RestartError,
    list_processes,
)

Pid = Annotated[
    int | None,
    typer.Option("--pid", min=1, help="Select a QGIS process by PID."),
]
NoInput = Annotated[
    bool, typer.Option("--no-input", help="Disable interactive selection.")
]


def ps(
    ctx: typer.Context,
    json_output: Json = False,
    quiet: Quiet = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List the current Linux user's processes using the QGIS core library."""
    output: Output = ctx.obj
    with output.progress("Looking for processes using QGIS"):
        try:
            inventory = ProcessService().report()
        except ProcessError as error:
            raise OperationError(str(error)) from error
    records = inventory.records
    for warning in inventory.warnings:
        output.warning(warning)
    data = [_data(record) for record in records]
    output.table(
        data,
        (
            Column("PID", numeric=True),
            Column("Window title"),
            Column("Version"),
            Column("Profile"),
            Column("DevTools"),
        ),
        [
            (
                str(record.pid),
                _display(record.title),
                _display(record.version),
                _display(record.profile),
                {True: "Available", False: "Unavailable", None: "Unknown"}[
                    record.devtools
                ],
            )
            for record in records
        ],
        empty=(
            "No verified processes using QGIS; the inventory is incomplete."
            if inventory.warnings
            else "No processes using QGIS found for the current user."
        ),
    )


def stop(
    ctx: typer.Context,
    pid: Pid = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Ask QGIS to close on local X11. Respond to save prompts in QGIS."""
    output: Output = ctx.obj
    target = _select(output, pid, no_input)
    try:
        with output.progress(f"Waiting for QGIS PID {target.pid} to close"):
            ProcessService().stop(target)
    except ProcessError as error:
        raise OperationError(str(error)) from error
    output.success({"pid": target.pid}, "Closed", f"QGIS PID {target.pid}")


def restart(
    ctx: typer.Context,
    pid: Pid = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Relaunch native QGIS after a normal close on local X11.

    Respond to save prompts in QGIS. Startup options outside profiles,
    a local project, and plugin or splash suppression prevent the restart.
    """
    output: Output = ctx.obj
    target = _select(output, pid, no_input)
    try:
        with output.progress(f"Restarting QGIS PID {target.pid}"):
            new_pid = ProcessService().restart(target)
    except RestartError as error:
        raise PartialFailure(
            str(error),
            data={
                "closedPid": target.pid,
                "pid": error.replacement_pid,
            },
            text=f"Closed QGIS PID {target.pid}",
        ) from error
    except ProcessError as error:
        raise OperationError(str(error)) from error
    output.success(
        {"closedPid": target.pid, "pid": new_pid},
        "Started",
        f"QGIS PID {new_pid} after closing PID {target.pid}",
    )


def _list() -> tuple[QgisProcess, ...]:
    try:
        return list_processes()
    except ProcessError as error:
        raise OperationError(str(error)) from error


def _select(output: Output, pid: int | None, no_input: bool) -> QgisProcess:
    if pid is not None:
        try:
            record = ProcessService().find(pid)
        except ProcessError as error:
            raise OperationError(str(error)) from error
        if record is not None:
            return record
        raise typer.BadParameter(
            f"PID {pid} is not a detected QGIS instance. "
            "Run 'qgsmith qgis ps'.",
            param_hint="--pid",
        )
    records = _list()
    if not records:
        raise OperationError("No running QGIS Desktop processes found.")
    if len(records) == 1:
        return records[0]
    if not output.can_prompt(no_input):
        raise typer.BadParameter(
            "Multiple QGIS instances found. "
            "Run 'qgsmith qgis ps' and select a PID.",
            param_hint="--pid",
        )
    labels = [_choice_label(record) for record in records]
    return records[choose(output, "Select a QGIS instance", labels)]


def _choice_label(record: QgisProcess) -> str:
    labels = [f"{record.pid}  {_display(record.title)}"]
    if record.profile:
        labels.append(f"Profile: {_display(record.profile)}")
    if record.version:
        labels.append(f"QGIS {record.version}")
    if record.executable:
        labels.append(_display(str(record.executable)))
    return "  ·  ".join(labels)


def _data(record: QgisProcess) -> dict[str, object]:
    return {
        "pid": record.pid,
        "title": _display(record.title) if record.title else None,
        "version": record.version,
        "profile": _display(record.profile) if record.profile else None,
        "devTools": record.devtools,
        "executable": message(record.executable)
        if record.executable
        else None,
    }


def _display(value: str | None) -> str:
    text = (
        message(value).replace("\n", " ").replace("\t", " ") if value else ""
    )
    return text if text.strip() else "Unknown"
