# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.runtime import (
    EXPECTED,
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    Output,
    PartialFailure,
    Quiet,
    Verbose,
    invocation,
)
from qgsmith.cli.selection import choose
from qgsmith.features.plugin.devtools import plugin_session
from qgsmith.features.plugin.installer import (
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.plugin.session import (
    PluginSession,
    ProcessSelectionError,
    SessionAction,
    SessionError,
    SessionOutcomeUnknown,
    SessionProcess,
)
from qgsmith.features.plugin.status import ProfilePluginStatus
from qgsmith.features.plugin.target import (
    resolve_plugin_autoload,
    resolve_plugin_profile,
)
from qgsmith.features.profile.probe import QgisProfile
from qgsmith.features.project.context import ProjectContext

Qgis = Annotated[
    str | None,
    typer.Option(help="QGIS path, version or distribution (default: saved)."),
]
Profile = Annotated[
    str | None,
    typer.Option("--profile", "-p", help="Use this existing QGIS profile."),
]
User = Annotated[bool, typer.Option(help="Use a user profile.")]
Isolated = Annotated[
    bool, typer.Option(help="Use an isolated project profile.")
]
Pid = Annotated[
    int | None, typer.Option(min=1, help="Target this running QGIS PID.")
]
NoInput = Annotated[bool, typer.Option(help="Do not ask questions.")]


def install_plugin(
    ctx: typer.Context,
    qgis: Qgis = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Install into this directory."),
    ] = None,
    editable: bool = typer.Option(
        False, "--editable", "-e", help="Link files to the source tree."
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Overwrite an existing installation."
    ),
    now: Annotated[
        bool, typer.Option(help="Also load or reload in running QGIS.")
    ] = False,
    profile: Profile = None,
    user: User = False,
    isolated: Isolated = False,
    pid: Pid = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Install the plugin into the configured QGIS target or an output."""
    command = invocation(ctx)
    project = command.project()
    output = command.path(output)
    target, process = _installation_session(
        ctx, project, output, qgis, profile, user, isolated, pid, no_input, now
    )
    action = SessionAction.LOAD
    if process is not None:
        session, selected = process
        with _session_errors():
            if session.loaded(selected):
                action = SessionAction.RELOAD
    options = InstallOptions(
        qgis=command.qgis_selector(qgis),
        output=target.plugins_directory if target else output,
        editable=editable,
        force=force,
    )
    ctx.obj.detail(f"Installing {project.package_name}")
    with ctx.obj.progress("Building and installing plugin"):
        path = PluginInstaller(project).install(options)
    _finish_now(
        ctx.obj,
        {"path": str(path), "package": project.name},
        "Installed",
        f"{project.name} to {path}",
        process,
        now,
        action,
    )


def uninstall_plugin(
    ctx: typer.Context,
    qgis: Qgis = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Remove from this directory."),
    ] = None,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
    no_input: NoInput = False,
    now: Annotated[
        bool, typer.Option(help="Unload in running QGIS before removal.")
    ] = False,
    profile: Profile = None,
    user: User = False,
    isolated: Isolated = False,
    pid: Pid = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Remove an installed plugin from the configured target or output."""
    if not yes and not ctx.obj.can_prompt(no_input):
        raise typer.BadParameter("Specify --yes to uninstall without input")
    command = invocation(ctx)
    project = command.project()
    output = command.path(output)
    target, process = _installation_session(
        ctx, project, output, qgis, profile, user, isolated, pid, no_input, now
    )
    unloaded = False

    def approve(path: Path) -> bool:
        if yes:
            return True
        return typer.confirm(
            f"Remove {project.name} from {path}? "
            "This deletes the installed files",
            default=False,
            err=True,
        )

    def unload() -> None:
        nonlocal unloaded
        if process is not None:
            session, selected = process
            try:
                session.run(selected, SessionAction.UNLOAD)
            except SessionError as error:
                raise OperationError(
                    f"{_session_message(error)} Plugin files were kept."
                ) from error
            unloaded = True

    ctx.obj.detail(f"Checking ownership of {project.package_name}")
    try:
        path = PluginInstaller(project).uninstall(
            InstallOptions(
                qgis=command.qgis_selector(qgis),
                output=target.plugins_directory if target else output,
            ),
            confirm=approve,
            before_remove=unload if process is not None else None,
        )
    except EXPECTED as error:
        if unloaded and process is not None:
            _, selected = process
            raise PartialFailure(
                f"Could not complete plugin removal: {error}",
                data={
                    "package": project.name,
                    "pid": selected.pid,
                    "session": "unload",
                },
                text=f"Unloaded {project.name} in PID {selected.pid}",
            ) from error
        raise
    data: dict[str, object] = {"path": str(path), "package": project.name}
    text = f"{project.name} from {path}"
    if unloaded and process is not None:
        _, selected = process
        data.update({"session": "unload", "pid": selected.pid})
        text += f"; unloaded in PID {selected.pid}"
    _finish_now(ctx.obj, data, "Removed", text, None, now and not unloaded)


def plugin_info(
    ctx: typer.Context,
    qgis: Qgis = None,
    profile: Profile = None,
    user: User = False,
    isolated: Isolated = False,
    pid: Pid = None,
    no_input: NoInput = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Show installation, autoload and live-session state of the plugin."""
    project = invocation(ctx).project()
    package = project.package_name
    target = _profile(ctx, project, qgis, profile, user, isolated)
    settings = resolve_plugin_autoload(
        project, target, qgis=invocation(ctx).qgis_selector(qgis)
    )
    status = ProfilePluginStatus.read(target, package, settings)
    session = plugin_session(target.directory, package)
    loaded = None
    running = None
    selected = None
    with _session_errors():
        try:
            selected = _select(ctx.obj, session, pid, no_input)
            running = selected is not None
            if selected is not None:
                loaded = session.loaded(selected)
        except SessionError as error:
            ctx.obj.warning(str(error))
    ctx.obj.result(
        {
            "package": package,
            "profile": {"name": target.name, "path": str(target.directory)},
            "path": str(status.path),
            "source": str(project.source_root),
            "mode": status.mode,
            "version": status.version,
            "installed": status.installed,
            "enabled": status.enabled,
            "loaded": loaded,
            "running": running,
            "pid": selected.pid if selected else None,
        },
        "\n".join(
            (
                package,
                f"  Profile:   {target.name} ({target.directory})",
                f"  Plugin:    {status.path}",
                f"  Source:    {project.source_root}",
                f"  Mode:      {status.mode or 'Unknown'}",
                f"  Version:   {status.version or 'Unknown'}",
                f"  Installed: {'Yes' if status.installed else 'No'}",
                "  Enabled:   "
                + _state(status.enabled, "Enabled", "Disabled"),
                "  Loaded:    "
                + ("Not running" if running is False else _state(loaded)),
            )
        ),
    )


def autoload_command(enabled: bool) -> Callable[..., None]:
    """Bind the enable or disable command to the desired profile flag."""

    def command(
        ctx: typer.Context,
        qgis: Qgis = None,
        profile: Profile = None,
        user: User = False,
        isolated: Isolated = False,
        now: Annotated[
            bool, typer.Option(help="Also apply the change in running QGIS.")
        ] = False,
        pid: Pid = None,
        no_input: NoInput = False,
        json_output: Json = False,
        quiet: Quiet = False,
        verbose: Verbose = False,
        color: ColorOption = Color.auto,
        log_file: LogFile = None,
        log_level: LogLevel = None,
    ) -> None:
        _validate_pid(pid, now)
        project = invocation(ctx).project()
        package = project.package_name
        target = _profile(ctx, project, qgis, profile, user, isolated)
        process = (
            _prepare_now(ctx, target, package, pid, no_input) if now else None
        )
        settings = resolve_plugin_autoload(
            project, target, qgis=invocation(ctx).qgis_selector(qgis)
        )
        if settings is None:
            raise OperationError(
                f"QGIS settings file could not be identified in "
                f"{target.directory}; select a supported QGIS installation "
                "with `qgsmith qgis use` or initialize the profile in QGIS."
            )
        settings.set_enabled(enabled)
        _finish_now(
            ctx.obj,
            {
                "package": package,
                "profile": str(target.directory),
                "enabled": enabled,
            },
            "Enabled" if enabled else "Disabled",
            f"autoload for {package} in {target.name}",
            process,
            now,
            SessionAction.LOAD if enabled else SessionAction.UNLOAD,
        )

    verb = "Enable" if enabled else "Disable"
    command.__doc__ = f"{verb} plugin autoload in the selected QGIS profile."
    return command


def session_command(action: SessionAction) -> Callable[..., None]:
    """Bind a command that requires a confirmed QGIS session action."""

    def command(
        ctx: typer.Context,
        qgis: Qgis = None,
        profile: Profile = None,
        user: User = False,
        isolated: Isolated = False,
        pid: Pid = None,
        no_input: NoInput = False,
        json_output: Json = False,
        quiet: Quiet = False,
        verbose: Verbose = False,
        color: ColorOption = Color.auto,
        log_file: LogFile = None,
        log_level: LogLevel = None,
    ) -> None:
        project = invocation(ctx).project()
        package = project.package_name
        target = _profile(ctx, project, qgis, profile, user, isolated)
        session = plugin_session(target.directory, package)
        with _session_errors():
            process = _select(ctx.obj, session, pid, no_input)
            if process is None:
                raise OperationError(
                    f"No QGIS process is running for {target.directory}."
                )
            session.run(process, action)
        ctx.obj.success(
            {"package": package, "pid": process.pid, "session": action.value},
            f"{action.value.capitalize()}ed",
            f"{package} in PID {process.pid}",
        )

    command.__doc__ = (
        f"{action.value.capitalize()} the plugin in running QGIS."
    )
    return command


def _profile(
    ctx: typer.Context,
    project: ProjectContext,
    qgis: str | None,
    profile: str | None,
    user: bool,
    isolated: bool,
) -> QgisProfile:
    if user and isolated:
        raise typer.BadParameter("Specify either --user or --isolated.")
    scope = True if isolated else False if user else None
    return resolve_plugin_profile(
        project,
        qgis=invocation(ctx).qgis_selector(qgis),
        name=profile,
        isolated=scope,
    )


def _installation_session(
    ctx: typer.Context,
    project: ProjectContext,
    output: Path | None,
    qgis: str | None,
    profile: str | None,
    user: bool,
    isolated: bool,
    pid: int | None,
    no_input: bool,
    now: bool,
) -> tuple[QgisProfile | None, tuple[PluginSession, SessionProcess] | None]:
    _validate_pid(pid, now)
    override_profile = profile is not None or user or isolated
    if output is not None and (now or override_profile):
        raise typer.BadParameter(
            "--output cannot be combined with --now or profile options."
        )
    if not now and not override_profile:
        return None, None
    target = _profile(ctx, project, qgis, profile, user, isolated)
    process = (
        _prepare_now(ctx, target, project.package_name, pid, no_input)
        if now
        else None
    )
    return target, process


def _validate_pid(pid: int | None, now: bool) -> None:
    if pid is not None and not now:
        raise typer.BadParameter("--pid requires --now.")


def _prepare_now(
    ctx: typer.Context,
    target: QgisProfile,
    package: str,
    pid: int | None,
    no_input: bool,
) -> tuple[PluginSession, SessionProcess] | None:
    session = plugin_session(target.directory, package)
    with _session_errors():
        process = _select(ctx.obj, session, pid, no_input)
        if process is not None:
            session.check(process)
            return session, process
    return None


def _select(
    output: Output,
    session: PluginSession,
    pid: int | None,
    no_input: bool,
) -> SessionProcess | None:
    def select(items: tuple[SessionProcess, ...]) -> SessionProcess:
        index = choose(
            output,
            "Select a QGIS process",
            [
                f"{item.pid}  {item.title or 'Unknown window'}"
                for item in items
            ],
        )
        return items[index]

    return session.select(
        pid, choose=select if output.can_prompt(no_input) else None
    )


def _finish_now(
    output: Output,
    data: dict[str, object],
    label: str,
    text: str,
    process: tuple[PluginSession, SessionProcess] | None,
    now: bool,
    action: SessionAction = SessionAction.UNLOAD,
) -> None:
    if now and process is None:
        data["session"] = "skipped"
        output.warning(
            "No matching QGIS process is running; session action skipped."
        )
    if process is not None:
        session, selected = process
        data["pid"] = selected.pid
        try:
            session.run(selected, action)
        except SessionError as error:
            unknown = isinstance(error, SessionOutcomeUnknown)
            data["session"] = "unknown" if unknown else "failed"
            raise PartialFailure(
                _session_message(error), data=data, text=f"{label} {text}"
            ) from error
        data["session"] = action.value
        text += f"; {action.value} confirmed in PID {selected.pid}"
    output.success(data, label, text)


@contextmanager
def _session_errors() -> Iterator[None]:
    try:
        yield
    except ProcessSelectionError as error:
        raise typer.BadParameter(str(error)) from error
    except SessionError as error:
        raise OperationError(_session_message(error)) from error


def _session_message(error: SessionError) -> str:
    if isinstance(error, SessionOutcomeUnknown):
        return f"Session outcome unknown: {error}. Check QGIS before retrying."
    return str(error)


def _state(value: bool | None, yes: str = "Yes", no: str = "No") -> str:
    if value is None:
        return "Unknown"
    return yes if value else no
