import shlex
from collections.abc import Callable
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
from qgsmith.cli.selection import choose_environment
from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.selection import QgisEnvironmentSelector
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.features.tools.editor import QgisPythonEditorConfigurationFactory
from qgsmith.features.tools.gitignore import (
    GithubGitignoreSource,
    GitignoreConfigurator,
)
from qgsmith.features.tools.pre_commit import (
    PreCommitConfigurator,
    PreCommitHookInstaller,
)
from qgsmith.features.tools.ruff import RuffConfigurator
from qgsmith.features.tools.vscode import VscodeConfigurator


def setup_tools(
    ctx: typer.Context,
    names: Annotated[
        list[str],
        typer.Argument(
            metavar="NAME...",
            help="Tools to configure: vscode, pre-commit, gitignore, ruff.",
        ),
    ],
    install: bool | None = typer.Option(
        None,
        "--install/--no-install",
        help="Install pre-commit hooks after updating configuration.",
    ),
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS executable path, version or distribution for VS Code.",
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Do not prompt for a QGIS environment."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Configure selected tools and update project configuration files."""
    if set(names) - {"pre-commit", "vscode", "gitignore", "ruff"}:
        raise typer.BadParameter(
            "Choose vscode, pre-commit, gitignore or ruff", param_hint="NAME"
        )
    if (install is not None and "pre-commit" not in names) or (
        qgis is not None and "vscode" not in names
    ):
        raise typer.BadParameter(
            "Use --install/--no-install with pre-commit and --qgis with vscode"
        )
    command = invocation(ctx)
    project = command.project()
    output = ctx.obj
    qgis = command.qgis_selector(qgis)
    actions = {
        "vscode": lambda: configure_vscode(
            project,
            qgis,
            output=output,
            interactive=output.can_prompt(no_input),
        ),
        "pre-commit": lambda: (PreCommitConfigurator(project.root).update(),),
        "gitignore": lambda: (
            GitignoreConfigurator(
                project.root, GithubGitignoreSource()
            ).update(),
        ),
        "ruff": lambda: (RuffConfigurator(project.root).update(),),
    }
    completed: dict[str, list[str]] = {}
    hooks_installed = False
    selected = list(dict.fromkeys(names))
    try:
        for name in selected:
            _apply_tool(name, actions[name], completed, output)
            if name == "pre-commit" and install is True:
                _install_hooks(project, output)
                hooks_installed = True
    except EXPECTED as error:
        if not completed:
            raise
        remaining = selected[selected.index(name) :]
        retry = _retry_command(project, remaining, qgis, install is True)
        raise PartialFailure(
            f"{name}: {message(error)}. Continue with: {retry}",
            data={"completed": completed, "hooksInstalled": hooks_installed},
            text=_tool_results(completed, hooks_installed),
        ) from error
    output.result(
        {"completed": completed, "hooksInstalled": hooks_installed},
        _tool_results(completed, hooks_installed),
    )


def _apply_tool(
    name: str,
    action: Callable[[], tuple[Path, ...]],
    completed: dict[str, list[str]],
    output: Output,
) -> None:
    if name == "gitignore":
        with output.progress("Downloading gitignore templates"):
            paths = action()
    else:
        paths = action()
    completed[name] = [str(path) for path in paths]
    output.detail(f"{name}: {', '.join(completed[name])}")


def _install_hooks(project: ProjectContext, output: Output) -> None:
    with output.progress("Installing pre-commit hooks"):
        PreCommitHookInstaller(project.root).install()


def _retry_command(
    project: ProjectContext,
    remaining: list[str],
    qgis: str | None,
    install: bool,
) -> str:
    retry = [
        "qgsmith",
        "--project",
        str(project.root),
        "tools",
        "setup",
        *remaining,
    ]
    if qgis is not None and "vscode" in remaining:
        retry.extend(("--qgis", qgis))
    if install and "pre-commit" in remaining:
        retry.append("--install")
    return shlex.join(retry)


def _tool_results(
    completed: dict[str, list[str]], hooks_installed: bool
) -> str:
    lines = [
        f"Updated {path}" for paths in completed.values() for path in paths
    ]
    if hooks_installed:
        lines.append("Installed pre-commit hooks.")
    return "\n".join(lines)


def configure_vscode(
    project: ProjectContext,
    environment: str | None,
    *,
    output: Output,
    interactive: bool,
) -> tuple[Path, Path]:
    """Configure VS Code for a freshly discovered QGIS runtime."""
    configuration = ConfigurationCache(project.root).read_or_default()
    with output.progress("Discovering QGIS runtimes"):
        report = (
            QgisDiscoveryService.for_current_platform().discover_with_report()
        )
    selected_environment = QgisEnvironmentSelector(report.environments).select(
        environment,
        preferred=configuration.preferred_command,
        choose=partial(
            choose_environment,
            output,
            project.name,
            configuration.preferred_command,
        )
        if interactive
        else None,
    )
    return VscodeConfigurator(project).update(
        QgisPythonEditorConfigurationFactory(project).create(
            selected_environment
        )
    )
