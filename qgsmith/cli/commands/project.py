import shlex
from functools import partial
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
    Output,
    PartialFailure,
    Quiet,
    Verbose,
    invocation,
    message,
)
from qgsmith.cli.selection import choose, choose_environment
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.profile.probe import QgisProfile, QgisProfiles
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectContext, ProjectLocator
from qgsmith.features.project.creation.initializer import (
    CreateOptions,
    ProjectInitializer,
)
from qgsmith.features.project.creation.initializer import (
    InitError as CreationError,
)
from qgsmith.features.project.setup import (
    EditorSetupError,
    InitError,
    InitOptions,
    ProjectConfigurator,
)

_CREATE_SETUP_FAILURES = (typer.Abort, *EXPECTED)


def create_project(
    ctx: typer.Context,
    name: Annotated[
        str | None, typer.Argument(help="Plugin name and directory to create.")
    ] = None,
    qgis_min: str = typer.Option(
        "3.40", "--qgis-min-version", help="Minimum QGIS version."
    ),
    qgis_max: str = typer.Option(
        "4.99", "--qgis-max-version", help="Maximum QGIS version."
    ),
    with_tests: bool = typer.Option(
        False, "--with-tests", help="Include a pytest smoke test."
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Replace generated scaffold files."
    ),
    layout: str = typer.Option(
        "root", "--layout", help="Source layout: src or root."
    ),
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS path, version or distribution for --setup."
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Existing profile for --setup."
    ),
    setup: bool = typer.Option(
        False,
        "--setup/--no-setup",
        help="Prepare QGIS and editor settings after scaffolding.",
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Require NAME without asking questions."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Create a minimal QGIS plugin project without creating a venv."""
    command = invocation(ctx)
    if name is None:
        if not ctx.obj.can_prompt(no_input):
            raise typer.BadParameter("Specify NAME when input is unavailable")
        name = typer.prompt("Plugin name", err=True)
    try:
        ProjectInitializer.source_package_name(name)
    except CreationError as error:
        raise typer.BadParameter(str(error), param_hint="NAME") from error
    if layout not in ("root", "src"):
        raise typer.BadParameter("Choose src or root", param_hint="--layout")
    if not setup and (qgis or profile):
        raise typer.BadParameter("Use --setup with --qgis or --profile")
    destination = command.explicit_project or command.cwd / name
    output = ctx.obj
    root = ProjectInitializer().initialize(
        destination,
        CreateOptions(
            name=name,
            qgis_min_version=qgis_min,
            qgis_max_version=qgis_max,
            with_tests=with_tests,
            force=force,
            layout=layout,
            progress=output.detail,
        ),
    )
    data = {"path": str(root)}
    text = f"Created QGIS plugin project: {root}"
    if setup:
        selector = command.qgis_selector(qgis)
        try:
            project = ProjectLocator().at(root)
            configuration = _setup(
                project,
                selector,
                profile,
                False,
                no_input,
                output,
            )
        except PartialFailure as error:
            raise PartialFailure(
                str(error),
                data={**data, **error.data},
                text=f"{text}\n{error.text}",
            ) from error
        except _CREATE_SETUP_FAILURES as error:
            retry = _setup_command(root, selector, profile, no_input=no_input)
            reason = message(error) or "Setup cancelled"
            raise PartialFailure(
                f"Setup failed: {reason}. Continue with: {retry}",
                data=data,
                text=text,
            ) from error
        data.update(_setup_data(project, configuration))
        text += "\n" + _setup_text(project, configuration)
    output.result(data, text)


def initialize_project(
    ctx: typer.Context,
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS executable path, version or distribution."
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Select an existing profile name."
    ),
    no_vscode: bool = typer.Option(
        False, "--no-vscode", help="Skip writing VS Code settings."
    ),
    no_input: bool = typer.Option(
        False,
        "--no-input",
        help="Use an existing default profile without prompting.",
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Prepare QGIS and VS Code settings without modifying a venv."""
    command = invocation(ctx)
    project = command.project()
    configuration = _setup(
        project,
        command.qgis_selector(qgis),
        profile,
        no_vscode,
        no_input,
        ctx.obj,
    )

    ctx.obj.result(
        _setup_data(project, configuration),
        _setup_text(project, configuration),
    )


def build_project(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory (default: build.output or build/).",
            metavar="PATH",
        ),
    ] = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Build the plugin directory with generated metadata and components."""
    command = invocation(ctx)
    project = command.project()
    result = ctx.obj
    with result.progress(f"Building {project.package_name}"):
        built, root = BuildDirectory(project, command.path(output)).build()
    path = root / project.package_name
    files = built.paths()
    result.detail("Resolved plugin files: " + str(len(files)))
    result.success(
        {
            "path": str(path),
            "package": project.package_name,
            "fileCount": len(files),
        },
        "Built",
        f"{path} ({len(files)} files)",
    )


def _setup(
    project: ProjectContext,
    qgis: str | None,
    profile: str | None,
    no_vscode: bool,
    no_input: bool,
    output: Output,
) -> Configuration:
    interactive = output.can_prompt(no_input)

    def show_target(target: QgisTarget) -> None:
        if not output.quiet and not output.json:
            typer.echo(
                f"Use QGIS profile {target.profile} at {target.profile_dir}. "
                "This writes project settings only.",
                err=True,
            )

    try:
        return ProjectConfigurator(project).initialize(
            InitOptions(
                qgis=qgis,
                profile=profile,
                no_vscode=no_vscode,
                confirm_target=show_target,
                select_environment=partial(
                    choose_environment, output, project.name
                )
                if interactive
                else None,
                select_profile=partial(_choose_profile, output, project.name)
                if interactive
                else None,
            ),
            progress=output.detail,
            stage=output.progress,
        )
    except EditorSetupError as error:
        retry = _setup_command(project.root, qgis, profile, no_input=no_input)
        raise PartialFailure(
            f"VS Code setup failed: {message(error)}. Continue with: {retry}",
            data=_setup_data(project, error.configuration),
            text=_setup_text(project, error.configuration),
        ) from error


def _setup_data(project: ProjectContext, configuration: Configuration) -> dict:
    return {
        "configuration": str(ConfigurationCache(project.root).path),
        "target": configuration.active,
    }


def _setup_text(project: ProjectContext, configuration: Configuration) -> str:
    path = ConfigurationCache(project.root).path
    return (
        f"Configured QGIS target: {configuration.active}\n"
        f"Configuration written: {path}"
    )


def _setup_command(
    root: Path, qgis: str | None, profile: str | None, *, no_input: bool
) -> str:
    args = ["qgsmith", "--project", str(root), "project", "setup"]
    if qgis:
        args.extend(("--qgis", qgis))
    if profile:
        args.extend(("--profile", profile))
    if no_input:
        args.append("--no-input")
    return shlex.join(args)


def _choose_profile(
    output: Output, project: str, profiles: QgisProfiles
) -> QgisProfile:
    if not profiles.profiles:
        raise InitError("No existing QGIS profiles found")
    default = next(
        (
            index
            for index, item in enumerate(profiles.profiles)
            if item.name == "default"
        ),
        None,
    )
    index = choose(
        output,
        f"Select a QGIS profile for {project}",
        [f"{item.name}  {item.directory}" for item in profiles.profiles],
        default=default,
    )
    return profiles.profiles[index]
