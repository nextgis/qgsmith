# SPDX-License-Identifier: GPL-2.0-or-later

import shlex
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from qgsmith.cli.commands.profile import Isolated, User, profile_kind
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
    message,
)
from qgsmith.cli.selection import choose, choose_environment
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfile,
    QgisProfiles,
)
from qgsmith.features.profile.resolver import ProfileCatalog, ProfileNameError
from qgsmith.features.project.clean import CleanEntry, ProjectCleaner
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectContext, ProjectLocator
from qgsmith.features.project.creation.initializer import (
    CreateInputError,
    CreateOptions,
    CreationPlan,
    ProjectInitializer,
)
from qgsmith.features.project.info import ProjectInfo
from qgsmith.features.project.setup import (
    EditorSetupError,
    InitError,
    InitOptions,
    ProjectConfigurator,
)

_CREATE_SETUP_FAILURES = (typer.Abort, *EXPECTED)
_CREATE_TEMPLATES = {
    "minimal": "Plugin skeleton",
    "processing": "Processing provider and example algorithm",
    "dock": "Dock panel with a Plugins menu entry",
    "dialog": "Dialog opened from the Plugins menu",
}
_CREATE_LAYOUTS = {
    "root": "Python files at the project root",
    "src": "Python package under src/",
    "flat": "Python package alongside pyproject.toml",
}


def create_project(
    ctx: typer.Context,
    name: Annotated[
        str | None, typer.Argument(help="Plugin name and directory to create.")
    ] = None,
    template: str | None = typer.Option(
        None,
        "--template",
        help="minimal (default), processing, dock or dialog.",
    ),
    qgis_min: str | None = typer.Option(
        None,
        "--qgis-min-version",
        help="Minimum QGIS version (default: 3.40).",
    ),
    qgis_max: str | None = typer.Option(
        None,
        "--qgis-max-version",
        help="Maximum QGIS version (default: 4.99).",
    ),
    version: str | None = typer.Option(
        None, "--version", help="Initial plugin version (default: 0.1.0)."
    ),
    display_name: str | None = typer.Option(
        None, "--display-name", help="Name shown in QGIS (default: NAME)."
    ),
    description: str | None = typer.Option(
        None, "--description", help="Short description shown in QGIS."
    ),
    about: str | None = typer.Option(
        None, "--about", help="Long description shown in QGIS."
    ),
    author: str | None = typer.Option(
        None, "--author", help="Plugin author (default: TODO)."
    ),
    email: str | None = typer.Option(
        None, "--email", help="Author email (default: todo@example.com)."
    ),
    with_tests: bool | None = typer.Option(
        None, "--with-tests/--no-tests", help="Include a pytest smoke test."
    ),
    layout: str | None = typer.Option(
        None, "--layout", help="Source layout: flat, src or root (default)."
    ),
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS path, version or distribution for --setup."
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Existing profile for --setup."
    ),
    user: User = False,
    isolated: Isolated = False,
    setup: bool = typer.Option(
        False,
        "--setup/--no-setup",
        help="Prepare QGIS and editor settings; skipped by default.",
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Use defaults and require NAME; no prompts."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Create a QGIS plugin from a template without creating a venv."""
    command = invocation(ctx)
    output = ctx.obj
    interactive = output.can_prompt(no_input)
    kind = profile_kind(user, isolated)
    if not setup and (qgis or profile or kind):
        raise typer.BadParameter(
            "Use --setup with --qgis, --profile, --user or --isolated"
        )
    _validate_setup_profile(profile)
    if name is None and not interactive:
        raise typer.BadParameter("Specify NAME when input is unavailable")
    if name is None:
        name = typer.prompt("Project name", err=True)
    try:
        ProjectInitializer.source_package_name(name)
    except CreateInputError as error:
        raise typer.BadParameter(str(error), param_hint=error.hint) from error
    destination = command.explicit_project or command.cwd / name
    defaults = CreateOptions(name, layout="root")
    text_option = partial(_create_text, interactive)
    choice_option = partial(_create_choice, output, interactive)
    options = replace(
        defaults,
        template=choice_option(
            "template", template, _CREATE_TEMPLATES, defaults.template
        ),
        layout=choice_option(
            "layout", layout, _CREATE_LAYOUTS, defaults.layout
        ),
        version=text_option("Plugin version", version, defaults.version),
        display_name=text_option("Display name", display_name, name),
        description=text_option(
            "Description", description, defaults.metadata["description"]
        ),
        about=text_option("About", about, defaults.about),
        author=text_option("Author", author, defaults.author),
        email=text_option("Author email", email, defaults.email),
        qgis_min_version=text_option(
            "Minimum QGIS version", qgis_min, defaults.qgis_min_version
        ),
        qgis_max_version=text_option(
            "Maximum QGIS version", qgis_max, defaults.qgis_max_version
        ),
        with_tests=(
            typer.confirm("Include pytest smoke test?", err=True)
            if interactive and with_tests is None
            else bool(with_tests)
        ),
    )
    initializer = ProjectInitializer()
    try:
        plan = initializer.plan(destination, options)
    except CreateInputError as error:
        raise typer.BadParameter(str(error), param_hint=error.hint) from error
    if "-" in options.name:
        output.warning(
            f"Plugin name {options.name!r} contains a hyphen. QGIS supports "
            "this name, but Python import statements do not. "
            f"Consider using {plan.package_name!r} instead."
        )
    if interactive:
        _confirm_creation(output, plan, options, setup)
    root = initializer.write(plan, progress=output.detail)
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
                kind=kind,
            )
        except PartialFailure as error:
            raise PartialFailure(
                str(error),
                data={**data, **error.data},
                text=f"{text}\n{error.text}",
            ) from error
        except _CREATE_SETUP_FAILURES as error:
            retry = _setup_command(
                root, selector, profile, no_input=no_input, kind=kind
            )
            reason = message(error) or "Setup cancelled"
            raise PartialFailure(
                f"Setup failed: {reason}. Continue with: {retry}",
                data=data,
                text=text,
            ) from error
        data.update(_setup_data(project, configuration))
        text += "\n" + _setup_text(project, configuration)
    output.result(data, text)


def _create_choice(
    output: Output,
    interactive: bool,
    option: str,
    value: str | None,
    choices: dict[str, str],
    default: str,
) -> str:
    if value is not None:
        if value not in choices:
            raise typer.BadParameter(
                f"Choose {', '.join(choices)}", param_hint=f"--{option}"
            )
        return value
    if not interactive:
        return default
    labels = [f"{name} — {label}" for name, label in choices.items()]
    index = choose(
        output,
        f"Select a {option}",
        labels,
        default=tuple(choices).index(default),
    )
    return tuple(choices)[index]


def _create_text(
    interactive: bool, label: str, supplied: str | None, default: str
) -> str:
    if supplied is not None:
        return supplied
    if interactive:
        return typer.prompt(label, default=default, err=True)
    return default


def _confirm_creation(
    output: Output, plan: CreationPlan, options: CreateOptions, setup: bool
) -> None:
    console = output.console(stderr=True)
    console.print("Create QGIS plugin project", style="bold")
    details = (
        ("Directory", str(plan.root)),
        ("Python package", plan.package_name),
        ("QGIS plugin ID", options.name),
        ("Source directory", plan.source.relative_to(plan.root).as_posix()),
        ("Template", options.template),
        ("Pytest smoke test", "Included" if options.with_tests else "Skipped"),
        ("QGIS setup", "Requested" if setup else "Skipped"),
    )
    metadata = tuple(
        (key.replace("-", " ").capitalize(), value)
        for key, value in options.metadata.items()
    )
    for label, value in (*details, *metadata):
        console.print(f"  {label}: {message(value)}")
    typer.confirm("Create project?", err=True, abort=True)


def initialize_project(
    ctx: typer.Context,
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS executable path, version or distribution."
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Select an existing profile name."
    ),
    user: User = False,
    isolated: Isolated = False,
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
    kind = profile_kind(user, isolated)
    _validate_setup_profile(profile)
    command = invocation(ctx)
    project = command.project()
    configuration = _setup(
        project,
        command.qgis_selector(qgis),
        profile,
        no_vscode,
        no_input,
        ctx.obj,
        kind=kind,
    )

    ctx.obj.result(
        _setup_data(project, configuration),
        _setup_text(project, configuration),
    )


def info_project(
    ctx: typer.Context,
    json_output: Json = False,
    quiet: Quiet = False,
    color: ColorOption = Color.auto,
) -> None:
    """Show metadata, paths, components and saved QGIS selection read-only."""
    info = ProjectInfo.read(invocation(ctx).project())
    output = ctx.obj
    if info.selection_warning:
        output.warning(info.selection_warning)
    output.result(_info_data(info), "" if output.json else _info_text(info))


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
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Run all generators again.")
    ] = False,
    clean: Annotated[
        bool,
        typer.Option(
            "--clean", help="Remove verified build files before generation."
        ),
    ] = False,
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
        built, root = BuildDirectory(project, command.path(output)).build(
            force=force, clean=clean
        )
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


def clean_project(
    ctx: typer.Context,
    dist: Annotated[
        bool, typer.Option("--dist", help="Include owned ZIP archives.")
    ] = False,
    cache: Annotated[
        bool,
        typer.Option(
            "--cache", help="Include build cache if ownership is verified."
        ),
    ] = False,
    all_outputs: Annotated[
        bool,
        typer.Option("--all", help="Include both archives and build cache."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Show what would be removed without deleting files.",
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Confirm removal without asking."),
    ] = False,
    no_input: Annotated[
        bool,
        typer.Option(
            "--no-input", help="Do not read input; deletion requires --yes."
        ),
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Remove verified project build outputs after confirmation."""
    project = invocation(ctx).project()
    output: Output = ctx.obj
    cleaner = ProjectCleaner(
        project, dist=dist or all_outputs, cache=cache or all_outputs
    )
    with output.progress(f"Checking build outputs for {project.name}"):
        plan = cleaner.plan()
    if dry_run or not plan.files:
        output.result(
            _clean_data(dry_run, planned=plan.files, skipped=plan.skipped),
            _clean_text("Would remove", plan.files, plan.skipped),
        )
        return
    if not yes:
        if not output.can_prompt(no_input):
            raise typer.BadParameter(
                "Specify --yes to clean without input, or use --dry-run"
            )
        typer.echo(
            _clean_text("Would remove", plan.files, plan.skipped), err=True
        )
        if not typer.confirm("Delete these files?", default=False, err=True):
            raise OperationError("Clean cancelled")
    with output.progress(f"Cleaning build outputs for {project.name}"):
        result = cleaner.apply(plan)
    data = _clean_data(
        False,
        removed=result.removed,
        skipped=result.skipped,
        failed=result.failed,
    )
    text = _clean_text(
        "Removed", result.removed, result.skipped, result.failed
    )
    if result.failed:
        reason = (
            "Could not remove all selected files. "
            "Review the paths and rerun --dry-run."
        )
        if result.removed:
            raise PartialFailure(reason, data=data, text=text)
        output.result(data, text, complete=False)
        raise OperationError(reason)
    output.result(data, text)


def _clean_data(dry_run: bool, **groups: tuple[CleanEntry, ...]) -> dict:
    return {
        "dryRun": dry_run,
        **{
            key: [
                {
                    "scope": item.scope,
                    "path": str(item.path),
                    "reason": item.reason,
                }
                for item in groups.get(key, ())
            ]
            for key in ("planned", "removed", "skipped", "failed")
        },
    }


def _clean_text(
    action: str,
    entries: tuple[CleanEntry, ...],
    skipped: tuple[CleanEntry, ...],
    failed: tuple[CleanEntry, ...] = (),
) -> str:
    lines = [f"{action} {message(item.path)}" for item in entries]
    if not lines:
        lines.append(
            "No verified outputs to remove."
            if not failed
            else "No files removed."
        )
    lines.extend(
        f"Skipped {message(item.path)}: {message(item.reason)}"
        for item in skipped
    )
    lines.extend(
        f"Failed {message(item.path)}: {message(item.reason)}"
        for item in failed
    )
    return "\n".join(lines)


def _info_data(info: ProjectInfo) -> dict[str, object]:
    minimum, maximum = info.qgis_bounds or (None, None)
    target = info.target
    command = info.qgis_command
    return {
        "package": info.project.package_name,
        "version": info.version,
        "metadata": info.metadata,
        "paths": {
            "root": str(info.project.root),
            "source": str(info.project.source_root),
            "pyproject": str(info.project.root / "pyproject.toml"),
            "configuration": str(info.configuration),
            "build": str(info.build_directory),
            "dist": str(info.distribution_directory),
        },
        "compatibility": {
            "qgisMinimumVersion": minimum,
            "qgisMaximumVersion": maximum,
            "requiresPython": info.requires_python,
            "requiresPlugins": info.requires_plugins,
        },
        "qgis": {
            "distribution": target.distribution if target else None,
            "command": command.to_dict(),
        }
        if command is not None
        else None,
        "profile": {
            "name": target.profile,
            "type": target.selected_profile.kind.value,
            "path": str(target.profile_dir),
        }
        if target
        else None,
        # There is no DevTools integration to verify the current session.
        "devTools": {"status": "unknown"},
        "components": {
            "forms": info.forms,
            "resources": info.resources,
            "translations": info.catalogs,
        },
    }


def _info_text(info: ProjectInfo) -> str:
    project = info.project
    name = str(info.metadata.get("name", project.name))
    target = info.target
    command = info.qgis_command
    selection = "Unknown" if info.selection_warning else "Not selected"
    qgis = selection
    if command is not None:
        qgis = command.installation_selector
        if target is not None:
            qgis = (
                f"{target.distribution} ({shlex.join(command.invocation())})"
            )
    profile = (
        f"{target.profile} ({target.selected_profile.kind.value}, "
        f"{target.profile_dir})"
        if target
        else selection
    )
    bounds = " to ".join(info.qgis_bounds) if info.qgis_bounds else "Unknown"
    plugins = ", ".join(info.requires_plugins) or "None"
    lines = [
        name,
        f"  Package: {project.package_name}",
        f"  Version: {info.version or 'Unknown'}",
    ]
    for key, value in info.metadata.items():
        if key != "name":
            text = "\n    ".join(str(value).splitlines())
            lines.append(f"  {key[0].upper()}{key[1:]}: {text}")
    lines.extend(
        (
            "Paths",
            f"  Project: {project.root}",
            f"  Source: {project.source_root}",
            f"  Metadata configuration: {project.root / 'pyproject.toml'}",
            f"  Saved selection: {info.configuration}",
            f"  Build directory: {info.build_directory}",
            f"  ZIP directory: {info.distribution_directory}",
            "Compatibility",
            f"  QGIS: {bounds}",
            f"  Python: {info.requires_python or 'Not specified'}",
            f"  Required plugins: {plugins}",
            "Environment",
            f"  Selected QGIS: {qgis}",
            f"  Selected profile: {profile}",
            "  DevTools: Unknown",
            "Components",
            f"  Forms: {', '.join(info.forms) or 'None configured'}",
            f"  Resources: {', '.join(info.resources) or 'None configured'}",
        )
    )
    if info.catalogs:
        lines.append("  Translation catalog patterns:")
        for domain, patterns in info.catalogs.items():
            lines.append(f"    {domain or 'Default'}: {', '.join(patterns)}")
    else:
        lines.append("  Translation catalog patterns: None configured")
    return "\n".join(lines)


def _setup(
    project: ProjectContext,
    qgis: str | None,
    profile: str | None,
    no_vscode: bool,
    no_input: bool,
    output: Output,
    *,
    kind: ProfileKind | None = None,
) -> Configuration:
    interactive = output.can_prompt(no_input)

    def show_target(target: QgisTarget) -> None:
        if not output.quiet and not output.json:
            typer.echo(
                f"Use QGIS profile {target.profile} "
                f"({target.selected_profile.kind.value}) "
                f"at {target.profile_dir}. "
                "This writes project settings only.",
                err=True,
            )

    try:
        return ProjectConfigurator(project).initialize(
            InitOptions(
                qgis=qgis,
                profile=profile,
                profile_kind=kind,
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
        retry = _setup_command(
            project.root, qgis, profile, no_input=no_input, kind=kind
        )
        raise PartialFailure(
            f"VS Code setup failed: {message(error)}. Continue with: {retry}",
            data=_setup_data(project, error.configuration),
            text=_setup_text(project, error.configuration),
        ) from error


def _validate_setup_profile(profile: str | None) -> None:
    if profile is not None:
        try:
            ProfileCatalog.validate_name(profile)
        except ProfileNameError as error:
            raise typer.BadParameter(
                str(error), param_hint="--profile"
            ) from None


def _setup_data(project: ProjectContext, configuration: Configuration) -> dict:
    target = configuration.active_target
    return {
        "configuration": str(ConfigurationCache(project.root).path),
        "target": configuration.active,
        "profile": {
            "name": target.profile,
            "type": target.selected_profile.kind.value,
            "path": str(target.profile_dir),
        },
    }


def _setup_text(project: ProjectContext, configuration: Configuration) -> str:
    path = ConfigurationCache(project.root).path
    return (
        f"Configured QGIS target: {configuration.active}\n"
        f"Configuration written: {path}"
    )


def _setup_command(
    root: Path,
    qgis: str | None,
    profile: str | None,
    *,
    no_input: bool,
    kind: ProfileKind | None = None,
) -> str:
    args = ["qgsmith", "--project", str(root), "project", "setup"]
    if qgis:
        args.extend(("--qgis", qgis))
    if profile:
        args.extend(("--profile", profile))
    if kind is not None:
        args.append(f"--{kind.value}")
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
        [
            f"{item.name}  {item.kind.value}  {item.directory}"
            for item in profiles.profiles
        ],
        default=default,
    )
    return profiles.profiles[index]
