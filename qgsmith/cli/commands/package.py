# SPDX-License-Identifier: GPL-2.0-or-later

import json
import sys
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import typer

from qgsmith.cli.runtime import (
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
from qgsmith.features.package.inspection import PackageInfo
from qgsmith.features.package.packager import PackOptions, PluginPackager
from qgsmith.features.package.publishing.plan import plan
from qgsmith.features.package.publishing.policy import CHECKLIST
from qgsmith.features.package.publishing.service import (
    PartialPublication,
    prepare_submission,
    prepare_target,
    publish,
    review_qgis,
    snapshot,
)
from qgsmith.features.package.validation.check import Artifact, check
from qgsmith.features.project.context import ProjectContext

Archive = Annotated[
    Path | None,
    typer.Argument(help="Plugin ZIP. Omit to build from the current project."),
]


def check_plugin(
    ctx: typer.Context,
    archive: Archive = None,
    target: Annotated[
        list[str] | None,
        typer.Option(
            "--target",
            "-t",
            help="Named publication target; repeat to combine.",
        ),
    ] = None,
    offline: bool = typer.Option(
        False, "--offline", help="Skip public link and Git source checks."
    ),
    strict: bool = typer.Option(
        False, "--strict", help="Reject metadata warnings."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Check ZIP layout, metadata, Python syntax, Bandit and secrets."""
    command = invocation(ctx)
    project = command.project()
    path = command.path(archive)
    with TemporaryDirectory() if path is None else nullcontext() as directory:
        if path is None:
            with ctx.obj.progress(f"Building ZIP for {project.package_name}"):
                path = PluginPackager(project).pack_temporary(
                    Path(directory).resolve()
                )
        _check_archive(project, path, target, offline, ctx.obj, strict)


def _check_archive(
    project: ProjectContext,
    path: Path,
    target: list[str] | None,
    offline: bool,
    output: Output,
    strict: bool,
) -> None:
    with output.progress("Checking plugin ZIP"):
        artifact = check(project, path, strict=strict)
    for warning in artifact.advisories:
        output.warning(warning)
    targets = plan(project, artifact, target, False) if target else []
    review = []
    if any(item.provider == "qgis" for item in targets):
        with (
            output.progress("Verifying public QGIS release sources")
            if not offline
            else nullcontext()
        ):
            review_qgis(
                project,
                artifact,
                lambda line: review.append(message(line)),
                online=not offline,
            )
        review.extend(
            f"[ ] {key}: {question}" for key, question in CHECKLIST.items()
        )
    output.result(
        {
            "path": str(artifact.path),
            "sha256": artifact.digest,
            "review": review,
        },
        "\n".join(
            [*review, f"Checked {artifact.path} (SHA-256: {artifact.digest})"]
        ),
    )


def publish_plugin(
    ctx: typer.Context,
    archive: Archive = None,
    target: Annotated[
        list[str] | None,
        typer.Option(
            "--target", "-t", help="Named destination. Repeat to combine."
        ),
    ] = None,
    all_targets: bool = typer.Option(
        False, "--all", help="Select every configured destination."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Check the ZIP and show the plan offline."
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Replace a conflicting same-name ZIP on GitHub, GitLab or Repka.",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Confirm publication."
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Do not ask questions."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Publish one checked ZIP to selected repositories."""
    if bool(target) == all_targets:
        raise typer.BadParameter("Specify --target or --all")
    command = invocation(ctx)
    project = command.project()
    original = command.path(archive)
    statuses: list[str] = []
    try:
        with snapshot(project, original, stage=ctx.obj.progress) as artifact:
            _publish(
                project,
                artifact,
                target or [],
                all_targets,
                dry_run,
                replace,
                yes,
                no_input,
                ctx.obj,
                statuses,
            )
    except PartialPublication as error:
        retained = (
            f"Verified ZIP: {error.verified_archive}\n"
            "After checking the failed destination, retry only the "
            "remaining targets using the verified ZIP."
            if error.verified_archive
            else "Could not retain the verified ZIP."
        )
        raise PartialFailure(
            f"{message(error)}\n{retained}\nSHA-256: {error.digest}",
            data={
                "status": statuses,
                "unconfirmed": error.unconfirmed,
                "notAttempted": error.not_attempted,
                "verifiedZip": str(error.verified_archive)
                if error.verified_archive
                else None,
                "sha256": error.digest,
            },
        ) from error


def _publish(
    project: ProjectContext,
    artifact: Artifact,
    target: list[str],
    all_targets: bool,
    dry_run: bool,
    replace: bool,
    yes: bool,
    no_input: bool,
    output: Output,
    statuses: list[str],
) -> None:
    targets = plan(project, artifact, target or [], all_targets)
    interactive = output.can_prompt(no_input) and not dry_run
    plan_to_stderr = interactive and not sys.stdout.isatty()
    if replace and all(item.provider == "qgis" for item in targets):
        raise typer.BadParameter("QGIS replacement is unsupported")
    plan_lines = [f"{artifact.path.name} SHA-256: {artifact.digest}"]
    if replace:
        plan_lines.append(
            "Replace conflicting ZIPs outside QGIS; keep Git tags."
        )
    plan_lines.extend(message(item.describe()) for item in targets)
    for warning in artifact.advisories:
        output.warning(warning)
    data = {
        "sha256": artifact.digest,
        "targets": [item.name for item in targets],
        "plan": plan_lines,
    }
    if dry_run:
        if any(item.provider == "qgis" for item in targets):
            review_qgis(
                project,
                artifact,
                lambda line: plan_lines.append(message(line)),
                online=False,
            )
            plan_lines.extend(
                f"[ ] {key}: {question}" for key, question in CHECKLIST.items()
            )
        output.result(data, "\n".join(plan_lines))
        return
    if not interactive and any(item.provider == "qgis" for item in targets):
        raise typer.BadParameter(
            "An interactive terminal is required for the QGIS checklist"
        )
    if not yes and not interactive:
        raise typer.BadParameter(
            "Use --yes to confirm publication without input"
        )
    if not output.json:
        for line in plan_lines:
            typer.echo(line, err=plan_to_stderr)
    if not yes:
        typer.confirm("Publish this ZIP?", abort=True, err=True)

    def prepare(destination, checked):
        if destination.provider == "qgis":
            return prepare_submission(
                project,
                checked,
                lambda text: typer.echo(message(text), err=plan_to_stderr),
                lambda key, text: typer.confirm(
                    f"{key}: {text}", default=False, err=True
                ),
                stage=output.progress,
            )
        with output.progress(f"Checking destination {destination.name}"):
            return prepare_target(destination, checked, replace=replace)

    def report_status(text: str) -> None:
        text = message(text)
        statuses.append(text)
        output.detail(text)
        if not output.json:
            typer.echo(text)

    publish(targets, artifact, prepare, report_status, stage=output.progress)
    output.result({**data, "status": statuses}, "")


def pack_plugin(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Output directory (default: package.output or dist/).",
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
    release: Annotated[
        bool,
        typer.Option(
            "--release",
            help="Build without a Git suffix; reject a version tag off HEAD.",
        ),
    ] = False,
    check_archive: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Validate the resulting ZIP, including security checks.",
        ),
    ] = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Allow uncommitted changes.")
    ] = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Build a distributable ZIP and retain the shared plugin build."""
    command = invocation(ctx)
    project = command.project()
    result = ctx.obj
    packager = PluginPackager(project)
    dirty = packager.has_changes()
    if dirty:
        result.warning("Git working tree contains uncommitted changes.")
        if not yes:
            if not result.can_prompt(False):
                raise typer.BadParameter(
                    "Use --yes to build with uncommitted changes"
                )
            typer.confirm("Build the ZIP anyway?", abort=True, err=True)
    with result.progress(f"Building ZIP for {project.package_name}"):
        archive = packager.pack(
            PackOptions(
                output=command.path(output),
                force=force,
                clean=clean,
                dirty=dirty,
                release=release,
            )
        )
    info = PackageInfo.read(archive)
    if check_archive:
        with result.progress("Checking plugin ZIP"):
            artifact = check(project, archive)
        for warning in artifact.advisories:
            result.warning(warning)
    result.detail(f"SHA-256: {info.digest}")
    result.success(
        _info_data(info),
        "Built",
        f"{info.path} ({len(info.files)} files, {info.size} bytes)",
    )


def info_package(
    ctx: typer.Context,
    archive: Annotated[
        Path,
        typer.Argument(metavar="ARCHIVE", help="Existing plugin ZIP to read."),
    ],
    files: Annotated[
        bool, typer.Option("--files", help="List archive members.")
    ] = False,
    tree: Annotated[
        bool, typer.Option("--tree", help="Show archive members as a tree.")
    ] = False,
    json_output: Json = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Inspect an existing plugin ZIP without extracting or installing it."""
    if files and tree:
        raise typer.BadParameter("Choose one of --files and --tree")
    info = PackageInfo.read((invocation(ctx).cwd / archive).resolve())
    for warning in info.warnings:
        ctx.obj.warning(warning)
    data = _info_data(info)
    lines = [
        f"{data['name']} {data['version']}",
        f"Archive: {info.path}",
        f"Files: {len(info.files)} ({info.size} bytes compressed; "
        f"{info.unpacked_size} bytes unpacked)",
        f"QGIS: {data['qgisMinimumVersion'] or 'Unknown'} – "
        f"{data['qgisMaximumVersion'] or 'Unknown'}",
        f"SHA-256: {info.digest}",
    ]
    if info.build_info:
        lines.append(
            "Build: " + json.dumps(info.build_info, ensure_ascii=False)
        )
    if files or tree:
        data["files"] = list(info.files)
        lines.extend(_file_tree(info.files) if tree else info.files)
    ctx.obj.result(data, "\n".join(lines))


def _info_data(info: PackageInfo) -> dict[str, object]:
    return {
        "path": str(info.path),
        "package": info.package,
        "name": info.metadata.get("name", info.package),
        "version": info.metadata.get("version"),
        "qgisMinimumVersion": info.metadata.get("qgisminimumversion"),
        "qgisMaximumVersion": info.metadata.get("qgismaximumversion"),
        "fileCount": len(info.files),
        "size": info.size,
        "unpackedSize": info.unpacked_size,
        "sha256": info.digest,
        "buildInfo": info.build_info,
    }


def _file_tree(files: tuple[str, ...]) -> list[str]:
    seen = set()
    lines = []
    for path in files:
        parts = path.split("/")
        for index, name in enumerate(parts):
            key = tuple(parts[: index + 1])
            if key not in seen:
                seen.add(key)
                lines.append(
                    "  " * index
                    + name
                    + ("/" if index < len(parts) - 1 else "")
                )
    return lines
