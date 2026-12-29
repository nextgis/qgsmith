# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    Quiet,
    Verbose,
    invocation,
)
from qgsmith.cli.tables import Column
from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectNotFoundError
from qgsmith.features.qgis.distribution import (
    environment_distribution,
    installation_source,
    product_name,
)
from qgsmith.features.qgis.launch import QgisLauncher
from qgsmith.features.qgis.models import QgisCandidate, QgisEnvironment
from qgsmith.features.qgis.selection import same_command
from qgsmith.features.qgis.service import QgisDiscoveryService

from ._qgis_context import LaunchContext

_Selector = Annotated[
    str | None,
    typer.Argument(
        metavar="SELECTOR",
        help="List number, launcher path, Flatpak selector or unique version.",
    ),
]
_Qgis = Annotated[
    str | None,
    typer.Option(
        "--qgis",
        metavar="SELECTOR",
        help="Use a list number, path, version or Flatpak selector once.",
    ),
]
_NoInput = Annotated[
    bool,
    typer.Option(
        "--no-input", help="Fail if an installation choice is required."
    ),
]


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
    configuration = None
    try:
        project = invocation(ctx).project()
    except ProjectNotFoundError:
        pass
    else:
        cache = ConfigurationCache(project.root)
        if project.has_qgsmith_table or cache.path.is_file():
            configuration = cache.read_or_default()
    with output.progress("Discovering QGIS installations"):
        service = QgisDiscoveryService.for_current_platform()
        installations = service.installations()
    data = [
        {
            "executable": str(item.command.executable),
            "command": item.command.invocation(),
            "selector": item.command.installation_selector,
            "type": item.environment_type.value,
            "source": item.source,
            "version": item.version,
        }
        for item in installations
    ]
    columns = [
        Column(name)
        for name in ("#", "Name", "Version", "Path", "Distribution")
    ]
    if configuration is not None:
        columns.append(Column("Active"))
        saved = configuration.preferred_command
        for row, installation in zip(data, installations, strict=True):
            row["active"] = saved is not None and same_command(
                saved, installation.command
            )
    output.detail(
        "Discovery does not run QGIS or validate its Python environment."
    )
    if output.json:
        output.result(data, "")
        return
    scopes = defaultdict(set)
    refs = defaultdict(set)
    for entry in installations:
        if selector := entry.command.flatpak_selector:
            scope, ref = selector.split(":", 1)
            app_id = entry.command.arguments[-1]
            scopes[app_id].add(scope)
            refs[app_id].add(ref)
    rows = []
    for number, (item, entry) in enumerate(
        zip(data, installations, strict=True), 1
    ):
        path, distribution = _display_location(entry, scopes, refs)
        version = entry.version or "Unknown"
        cells = (str(number), product_name(entry), version, path, distribution)
        if "active" in item:
            cells += ("Yes" if item["active"] else "No",)
        rows.append(cells)
    output.table(
        data,
        tuple(columns),
        rows,
        empty="No QGIS installations found in the usual system locations.",
    )


def _display_location(
    entry: QgisCandidate,
    scopes: dict[str, set[str]],
    refs: dict[str, set[str]],
) -> tuple[str, str]:
    selector = entry.command.flatpak_selector
    if not selector:
        return str(entry.command.executable), installation_source(entry)
    scope, ref = selector.split(":", 1)
    app_id = entry.command.arguments[-1]
    path = ref if len(refs[app_id]) > 1 else app_id
    label = f"Flatpak ({scope})" if len(scopes[app_id]) > 1 else "Flatpak"
    return path, label


def info_qgis(
    ctx: typer.Context,
    selector: _Selector = None,
    no_input: _NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Show installation paths and the detected QGIS and library versions."""
    context = LaunchContext(ctx)
    selected = context.environment(
        selector, no_input=no_input, param="SELECTOR"
    )
    data = _installation(selected)
    data.update(
        {
            "prefix": str(selected.prefix),
            "standardPluginsPath": str(selected.standard_plugins_path),
            "pythonCommand": selected.python_command.invocation(),
            "processCommand": (
                selected.process_command.invocation()
                if selected.process_command
                else None
            ),
            "pythonVersion": selected.python_version,
            "qtVersion": selected.qt_version,
            "pyqtVersion": selected.pyqt_version,
            "gdalVersion": selected.gdal_version,
            "geosVersion": selected.geos_version,
            "projVersion": selected.proj_version,
        }
    )
    rows = (
        ("QGIS version", selected.version),
        ("Executable", " ".join(selected.command.invocation())),
        ("Selector", data["selector"]),
        ("Distribution", data["distribution"]),
        ("Type", selected.environment_type.value),
        ("Source", selected.source),
        ("Prefix", str(selected.prefix)),
        ("Standard plugins", str(selected.standard_plugins_path)),
        ("Python executable", " ".join(selected.python_command.invocation())),
        ("Processing executable", " ".join(data["processCommand"] or ())),
        ("Python version", selected.python_version),
        ("Qt version", selected.qt_version),
        ("PyQt version", selected.pyqt_version),
        ("GDAL version", selected.gdal_version),
        ("GEOS version", selected.geos_version),
        ("PROJ version", selected.proj_version),
    )
    context.output.table(
        data,
        (Column("Field"), Column("Value")),
        [(label, value or "Unknown") for label, value in rows],
    )


def use_qgis(
    ctx: typer.Context,
    selector: _Selector = None,
    no_input: _NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Save the selected installation in the plugin project's configuration."""
    context = LaunchContext(ctx, require_project=True)
    selected = context.environment(
        selector,
        no_input=no_input,
        param="SELECTOR",
        change=True,
    )
    executable = selected.command.executable
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise OperationError(f"QGIS launcher is not executable: {executable}")
    cache = context.cache
    assert cache is not None
    config_path = cache.write(
        replace(context.configuration, installation=selected.command)
    )
    data = _installation(selected)
    data["configuration"] = str(config_path)
    context.output.success(
        data,
        "Selected",
        f"{product_name(selected)} {selected.version} for {context.label}\n"
        f"Selector: {selected.command.installation_selector}",
    )


def run_qgis(
    ctx: typer.Context,
    qgis_project: Annotated[
        Path | None,
        typer.Argument(
            metavar="QGIS_PROJECT", help="Open this .qgz or .qgs file."
        ),
    ] = None,
    qgis: _Qgis = None,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile",
            "-p",
            metavar="NAME",
            help="Use an existing profile (without NAME: saved or default).",
        ),
    ] = None,
    user: Annotated[
        bool, typer.Option("--user", help="Use a user profile.")
    ] = False,
    isolated: Annotated[
        bool,
        typer.Option("--isolated", help="Use an isolated project profile."),
    ] = False,
    no_plugins: Annotated[
        bool,
        typer.Option(
            "--no-plugins", help="Skip plugin restoration at startup."
        ),
    ] = False,
    no_splash: Annotated[
        bool, typer.Option("--no-splash", help="Hide the splash screen.")
    ] = False,
    wait: Annotated[
        bool,
        typer.Option("--wait", help="Wait for the launched process to exit."),
    ] = False,
    no_input: _NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Start QGIS Desktop; return after launch unless --wait is given."""
    context = LaunchContext(ctx)
    path = context.invocation.path(qgis_project)
    if path is not None and (
        path.suffix.lower() not in (".qgz", ".qgs") or not path.is_file()
    ):
        raise typer.BadParameter(
            f"QGIS project file not found or invalid: {path}",
            param_hint="QGIS_PROJECT",
        )
    selected = context.environment(qgis, no_input=no_input)
    directory = context.profile(
        selected, profile, user=user, isolated=isolated
    )
    launcher = QgisLauncher(selected, context.invocation.cwd)
    with context.output.progress(
        f"Starting QGIS {selected.version} ({directory.name})"
    ):
        process = launcher.start_desktop(
            directory,
            project=path,
            no_plugins=no_plugins,
            no_splash=no_splash,
            arguments=ctx.args,
            detached=not wait,
        )
    data = {"pid": process.pid, "profile": str(directory)}
    if wait:
        returncode = process.wait()
        if returncode:
            raise OperationError(
                f"QGIS exited with status {returncode} (PID {process.pid})"
            )
        context.output.success(data, "Exited", f"QGIS (PID {process.pid})")
    else:
        context.output.success(data, "Started", f"QGIS (PID {process.pid})")


def python_qgis(
    ctx: typer.Context,
    qgis: _Qgis = None,
    no_input: _NoInput = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Run QGIS Python with arguments after --; scripts initialize PyQGIS."""
    context = LaunchContext(ctx)
    selected = context.environment(qgis, no_input=no_input)
    result = QgisLauncher(selected, context.invocation.cwd).run_python(
        ctx.args
    )
    if result:
        raise typer.Exit(128 - result if result < 0 else result)


def shell_qgis(
    ctx: typer.Context,
    qgis: _Qgis = None,
    no_input: _NoInput = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Open a child shell with QGIS configured for that shell only."""
    context = LaunchContext(ctx)
    selected = context.environment(qgis, no_input=no_input)
    result = QgisLauncher(selected, context.invocation.cwd).run_shell()
    if result:
        raise typer.Exit(128 - result if result < 0 else result)


def _installation(environment: QgisEnvironment) -> dict:
    return {
        "command": environment.command.invocation(),
        "selector": environment.command.installation_selector,
        "distribution": environment_distribution(environment),
        "type": environment.environment_type.value,
        "source": environment.source,
        "version": environment.version,
    }
