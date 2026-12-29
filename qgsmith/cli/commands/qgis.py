import os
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
)
from qgsmith.cli.tables import Column
from qgsmith.features.qgis.distribution import environment_distribution
from qgsmith.features.qgis.launch import QgisLauncher
from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.features.qgis.service import QgisDiscoveryService

from ._qgis_context import LaunchContext

_Selector = Annotated[
    str | None,
    typer.Argument(
        metavar="SELECTOR",
        help="Launcher path, unique version or selector from qgis list.",
    ),
]
_Qgis = Annotated[
    str | None,
    typer.Option(
        "--qgis",
        metavar="SELECTOR",
        help="Use a launcher path, unique version or Flatpak selector once.",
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
    output.detail(
        "Discovery does not run QGIS or validate its Python environment."
    )
    rows = [
        (
            item["selector"],
            item["type"],
            item["source"],
            item["version"] or "Unknown",
        )
        for item in data
    ]
    output.table(
        data,
        (
            Column("Selector"),
            Column("Type"),
            Column("Source"),
            Column("Version"),
        ),
        rows,
        empty="No QGIS installations found in the usual system locations.",
    )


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
        f"QGIS {selected.version} at "
        f"{' '.join(selected.command.invocation())} for {context.label}",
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
