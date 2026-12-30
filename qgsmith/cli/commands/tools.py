# SPDX-License-Identifier: GPL-2.0-or-later

import shlex
import shutil
from collections.abc import Callable, Iterable
from difflib import unified_diff
from functools import partial
from pathlib import Path
from stat import S_IMODE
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
from qgsmith.cli.tables import Column
from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.models import QgisEnvironment
from qgsmith.features.qgis.selection import QgisEnvironmentSelector
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.features.tools.ci import PluginWorkflow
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
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter

_TOOLS = ("vscode", "ruff", "pre-commit", "gitignore")
Names = Annotated[
    list[str] | None,
    typer.Argument(
        metavar="NAME...", help="Tools: vscode, ruff, pre-commit, gitignore."
    ),
]


def list_tools(
    ctx: typer.Context,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List supported tools, availability and project configuration."""
    _report_tools(ctx, None, check=False)


def check_tools(
    ctx: typer.Context,
    names: Names = None,
    ci: str | None = typer.Option(
        None, "--ci", help="Check CI files: forgejo, github or gitlab."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Check selected tool configuration locally without changing files."""
    if ci is not None:
        if ci not in PluginWorkflow.workflows or names:
            raise typer.BadParameter(
                "Use --ci forgejo, github or gitlab separately"
            )
        project = invocation(ctx).project()
        paths = PluginWorkflow(project, ci).paths
        _verify_paths(paths)
        missing = [
            str(p.relative_to(project.root)) for p in paths if not p.is_file()
        ]
        ctx.obj.result(
            {"missing": missing},
            "Missing: " + ", ".join(missing)
            if missing
            else f"{ci} CI files present.",
        )
        if missing:
            raise typer.Exit(1)
        return
    _report_tools(ctx, names, check=True)


def _report_tools(
    ctx: typer.Context, names: list[str] | None, *, check: bool
) -> None:
    project = invocation(ctx).project()
    rows = [_tool_status(project, name) for name in _selected(names)]
    if not check:
        for provider, path in PluginWorkflow.workflows.items():
            if (project.root / path).is_file():
                rows.append(_ci_status(project, provider, path))
    text = [
        (row["name"], row["availability"], row["configuration"], row["detail"])
        for row in rows
    ]
    ctx.obj.table(
        rows,
        (
            Column("Tool"),
            Column("Availability"),
            Column("Configuration"),
            Column("Details"),
        ),
        text,
    )
    if check and any(
        row["configuration"] != "configured"
        or row["availability"] == "missing"
        for row in rows
    ):
        raise typer.Exit(1)


def _ci_status(project: ProjectContext, provider: str, path: Path) -> dict:
    files = PluginWorkflow(project, provider).paths
    _verify_paths(files)
    return {
        "name": provider,
        "availability": "remote",
        "executable": None,
        "configuration": "configured"
        if all(p.is_file() for p in files)
        else "needs setup",
        "detail": str(path),
    }


def _tool_status(project: ProjectContext, name: str) -> dict:
    executable = shutil.which(
        "code"
        if name == "vscode"
        else ("git" if name == "gitignore" else name)
    )
    availability = (
        "available"
        if executable
        else ("unknown" if name == "vscode" else "missing")
    )
    detail = ""
    try:
        configured = _is_configured(project, name)
        state = "configured" if configured else "needs setup"
    except (ValueError, OSError) as error:
        state, detail = "invalid", message(error)
    if not detail and state != "configured":
        detail = f"Run qgsmith tools setup {name}"
    elif not detail and availability == "missing":
        detail = f"Install {'git' if name == 'gitignore' else name} on PATH"
    return {
        "name": name,
        "availability": availability,
        "executable": executable,
        "configuration": state,
        "detail": detail,
    }


def _is_configured(project: ProjectContext, name: str) -> bool:
    if name == "vscode":
        _verify_paths(
            (
                project.root / ".vscode/settings.json",
                project.root / ".vscode/launch.json",
            )
        )
        return VscodeConfigurator(project).configured()
    tool = _configurator(project, name)
    _verify_paths((tool.path,))
    return tool.configured()


def setup_tools(
    ctx: typer.Context,
    names: Names = None,
    ci: str | None = typer.Option(
        None, "--ci", help="Generate CI for forgejo, github or gitlab."
    ),
    release: bool = typer.Option(
        False, "--release", help="Publish tested ZIPs on version tags."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Allow replacement of existing CI files."
    ),
    all_tools: bool = typer.Option(
        False, "--all", help="Configure all supported tools."
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the plan without writing files or installing hooks.",
    ),
    diff: bool = typer.Option(
        False,
        "--diff",
        help="Show changes to configuration files without applying them.",
    ),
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
    if ci is not None:
        if (
            ci not in PluginWorkflow.workflows
            or names
            or all_tools
            or install is not None
            or qgis is not None
        ):
            raise typer.BadParameter(
                "Use --ci forgejo, github or gitlab separately"
            )
        _setup_ci(
            invocation(ctx).project(),
            ctx.obj,
            ci=ci,
            release=release,
            yes=yes,
            no_input=no_input,
            dry_run=dry_run,
            diff=diff,
        )
        return
    if release or yes:
        raise typer.BadParameter("--release and --yes require --ci")
    if bool(names) == all_tools:
        raise typer.BadParameter("Specify tool names or --all")
    names = _selected(names)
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
        "pre-commit": lambda: _update_tool(project, "pre-commit"),
        "gitignore": lambda: _update_tool(project, "gitignore"),
        "ruff": lambda: _update_tool(project, "ruff"),
    }
    if dry_run or diff:
        _preview(
            project, names, qgis, output, diff=diff, install=install is True
        )
        return
    completed: dict[str, list[str]] = {}
    hooks_installed = False
    selected = names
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


def _setup_ci(
    project: ProjectContext,
    output: Output,
    *,
    ci: str,
    release: bool,
    yes: bool,
    no_input: bool,
    dry_run: bool,
    diff: bool,
) -> None:
    files = PluginWorkflow(project, ci).files(release=release)
    reports = [
        _file_diff(project.root, path, text) for path, text in files.items()
    ]
    changes = {
        p: t
        for (p, t), report in zip(files.items(), reports, strict=True)
        if report["changed"]
    }
    names = [p.relative_to(project.root).as_posix() for p in changes]
    if dry_run or diff:
        item = {
            "tool": ci,
            **({"files": reports} if diff else {"paths": names}),
        }
        output.result(
            {"tools": [item]},
            "\n".join([*_preview_lines(item), "No changes applied."]),
        )
        return
    existing = [name for name in names if (project.root / name).exists()]
    if existing and not yes:
        note = "Updating CI may overwrite your changes: " + ", ".join(existing)
        if not output.can_prompt(no_input):
            raise typer.BadParameter(
                note + ". Review --diff and use --yes to continue."
            )
        typer.confirm(
            note + ". Continue?", default=False, abort=True, err=True
        )
    if changes:
        _verify_paths(changes)
        AtomicTextWriter().write_many(tuple(changes.items()))
    output.result(
        {"completed": {ci: names}}, "\n".join(names) or "No changes."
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
    selected = _editor_environment(
        project, environment, output, interactive=interactive
    )
    return VscodeConfigurator(project).configure(
        QgisPythonEditorConfigurationFactory(project), selected
    )


def _editor_environment(
    project: ProjectContext,
    selector: str | None,
    output: Output,
    *,
    interactive: bool = False,
) -> QgisEnvironment:
    configuration = ConfigurationCache(project.root).read_or_default()
    with output.progress("Discovering QGIS runtimes"):
        report = (
            QgisDiscoveryService.for_current_platform().discover_with_report()
        )
    return QgisEnvironmentSelector(report.environments).select(
        selector,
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


def _selected(names: list[str] | None) -> list[str]:
    if set(names or ()) - set(_TOOLS):
        raise typer.BadParameter(
            "Choose vscode, pre-commit, gitignore or ruff", param_hint="NAME"
        )
    return list(dict.fromkeys(names or _TOOLS))


def _verify_paths(paths: Iterable[Path]) -> None:
    for path in paths:
        if path.resolve() != path or (path.exists() and not path.is_file()):
            raise ValueError(f"Unsafe tool configuration path: {path}")


def _preview(
    project: ProjectContext,
    names: list[str],
    selector: str | None,
    output: Output,
    *,
    diff: bool,
    install: bool,
) -> None:
    if diff:
        result = [
            _tool_diff(project, name, selector, output) for name in names
        ]
    else:
        result = [
            {"tool": name, "paths": _planned_paths(project.root, name)}
            for name in names
        ]
    note = (
        "Would install pre-commit hooks with --install."
        if install
        else "No hooks requested."
    )
    lines = [line for item in result for line in _preview_lines(item)]
    output.result(
        {"tools": result, "hooksRequested": install},
        "\n".join([*lines, note, "No changes applied."]),
    )


def _planned_paths(root: Path, name: str) -> list[str]:
    paths = {
        "vscode": [
            ".vscode/settings.json",
            ".vscode/launch.json",
            ".qgsmith/python-* (if needed)",
        ],
        "ruff": ["pyproject.toml"],
        "pre-commit": [".pre-commit-config.yaml"],
        "gitignore": [".gitignore"],
    }
    return [str(root / path) for path in paths[name]]


def _tool_diff(
    project: ProjectContext, name: str, selector: str | None, output: Output
) -> dict:
    if name == "vscode":
        selected = _editor_environment(project, selector, output)
        config, wrapper = QgisPythonEditorConfigurationFactory(project).plan(
            selected
        )
        files = [
            _file_diff(project.root, path, text)
            for path, text in VscodeConfigurator(project).changes(config)
        ]
        if wrapper is not None:
            files.append(
                _file_diff(
                    project.root,
                    wrapper.path,
                    wrapper.content,
                    mode=wrapper.mode,
                )
            )
    else:
        tool = _configurator(project, name)
        _verify_paths((tool.path,))
        if name == "gitignore":
            with output.progress("Downloading gitignore templates"):
                text = tool.render()
        else:
            text = tool.render()
        files = [_file_diff(project.root, tool.path, text)]
    return {"tool": name, "files": files}


def _configurator(
    project: ProjectContext, name: str
) -> RuffConfigurator | PreCommitConfigurator | GitignoreConfigurator:
    if name == "ruff":
        return RuffConfigurator(project.root)
    if name == "pre-commit":
        return PreCommitConfigurator(project.root)
    return GitignoreConfigurator(project.root, GithubGitignoreSource())


def _file_diff(
    root: Path, path: Path, desired: str, *, mode: int | None = None
) -> dict:
    _verify_paths((path,))
    exists = path.exists()
    old = path.read_text(encoding="utf-8") if exists else ""
    name = path.relative_to(root).as_posix()
    mode_diff = []
    if mode is not None:
        current = S_IMODE(path.stat().st_mode) if exists else None
        if current != mode:
            mode_diff.append(f"Mode change: {name}")
            if current is None:
                mode_diff.append(f"new file mode {mode:04o}")
            else:
                mode_diff.extend(
                    (f"old mode {current:04o}", f"new mode {mode:04o}")
                )
    diff = unified_diff(
        _diff_lines(old),
        _diff_lines(desired),
        fromfile=f"a/{name}" if exists else "/dev/null",
        tofile=f"b/{name}",
        lineterm="",
    )
    return {
        "path": name,
        "diff": "\n".join((*mode_diff, *diff)),
        "changed": old != desired or not exists or bool(mode_diff),
    }


def _diff_lines(text: str) -> list[str]:
    lines = text.splitlines()
    if lines and not text.endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file"
    return lines


def _preview_lines(item: dict) -> list[str]:
    if "paths" in item:
        return [f"{item['tool']}: {path}" for path in item["paths"]]
    if not item["files"]:
        return [f"{item['tool']}: no changes"]
    return [
        item["tool"] + ":",
        *(
            file["diff"] or f"Unchanged: {file['path']}"
            for file in item["files"]
        ),
    ]


def _update_tool(project: ProjectContext, name: str) -> tuple[Path, ...]:
    tool = _configurator(project, name)
    _verify_paths((tool.path,))
    return (tool.update(),)
