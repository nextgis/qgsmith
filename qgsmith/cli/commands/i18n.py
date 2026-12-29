# SPDX-License-Identifier: GPL-2.0-or-later

import logging
import re
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer
from tomlkit.exceptions import TOMLKitError

from qgsmith.cli import i18n_output as view
from qgsmith.cli.runtime import (
    Color,
    ColorOption,
    Json,
    LogFile,
    LogLevel,
    OperationError,
    PartialFailure,
    Quiet,
    Verbose,
    invocation,
    message,
)
from qgsmith.cli.runtime import (
    Output as CommandOutput,
)
from qgsmith.cli.tables import Column
from qgsmith.features.build._generation import Generation
from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.build.publication import BuildPublication
from qgsmith.features.build.staging import StagedDelivery
from qgsmith.features.build.translation_checks import check_translation_release
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.catalogs.reader import Snapshot
from qgsmith.features.i18n.catalogs.removal import (
    plan_removal,
    remove_catalogs,
)
from qgsmith.features.i18n.catalogs.update import CatalogUpdate, add_catalog
from qgsmith.features.i18n.checks.project import analyze_command
from qgsmith.features.i18n.compilation.compiler import (
    Delivery,
    QtToolchain,
    RuntimeCatalog,
    catalog_partitions,
    qm_target,
)
from qgsmith.features.i18n.exchange.merge import CatalogMerge
from qgsmith.features.i18n.exchange.operations import (
    BatchExchange,
    ExchangeCatalog,
    PreparedExchange,
)
from qgsmith.features.i18n.model import Analysis, Location
from qgsmith.features.i18n.setup import RUNTIME_VERSION, RuntimeSetup
from qgsmith.features.project.context import (
    ProjectContext,
    ProjectNotFoundError,
)
from qgsmith.features.project.metadata import metadata_files
from qgsmith.infrastructure.filesystem.atomic import CommitError


class Format(str, Enum):
    text = "text"
    json = "json"


class Locations(str, Enum):
    absolute = "absolute"
    relative = "relative"
    none = "none"


LocationMode = Annotated[
    Locations | None,
    typer.Option(
        "--locations",
        help="TS line numbers: absolute, relative deltas, or none.",
    ),
]


class Lookup(str, Enum):
    text = "text"
    id = "id"


def locale_option(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(
        r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z]{4})?(?:[-_](?:[a-zA-Z]{2}|[0-9]{3}))?",
        value,
    ):
        raise typer.BadParameter(
            "Expected a language or locale such as ru, de_DE or zh-Hant-TW"
        )
    return value


Output = Annotated[
    Format, typer.Option("--format", "-f", help="Report format.")
]
Domain = Annotated[
    str | None,
    typer.Option("--domain", "-d", help="Select a named translation domain."),
]
Domains = Annotated[
    list[str] | None,
    typer.Option("--domain", "-d", help="Select a domain. Repeat to combine."),
]


def locales(values: list[str] | None) -> list[str] | None:
    for value in values or []:
        locale_option(value)
    return values


Language = Annotated[
    list[str] | None,
    typer.Option(
        "--language",
        "-l",
        callback=locales,
        help="Select a target language. Repeat to combine.",
    ),
]
Mode = Annotated[
    Lookup | None,
    typer.Option(
        "--lookup",
        help="Standalone lookup mode. TS defaults to automatic.",
    ),
]
Source = Annotated[Path | None, typer.Argument(help="Input catalog path.")]
Target = Annotated[
    Path | None, typer.Argument(help="Destination catalog path.")
]
Preview = Annotated[
    bool,
    typer.Option(
        "--dry-run", help="Validate and preview without writing files."
    ),
]


def report(
    ctx: typer.Context,
    command: str,
    output: Format,
    domain: list[str] | None,
    language: list[str] | None = None,
    *,
    strict: bool = False,
    release: bool = False,
    prune: bool = False,
    locations: Locations | None = None,
    dry_run: bool = False,
    approval: str | None = None,
    envelope: bool = False,
    no_input: bool = False,
) -> None:
    updated: list[str] = []
    token = None
    try:
        project = invocation(ctx).project()
        if release:
            with ctx.obj.progress(
                f"Checking release translations for {project.name}"
            ):
                result = check_translation_release(project, strict=strict)
        else:
            with ctx.obj.progress(
                f"Analyzing translations for {project.name}"
            ):
                result = analyze_command(
                    project,
                    command,
                    domain,
                    language,
                    strict=strict,
                    locations=locations,
                )
        snapshots = result.catalogs.snapshots
        if (
            locations
            and snapshots
            and all(s.catalog.root.tag != "TS" for s in snapshots.values())
        ):
            raise typer.BadParameter("--locations requires a TS catalog")
        if command == "update" and result.complete:
            update = CatalogUpdate(project.root, result, prune)
            result = update.analysis
            if dry_run:
                token = update.preview()
            else:
                if (
                    update.token
                    and approval is None
                    and ctx.obj.can_prompt(no_input)
                ):
                    confirm_removal(result)
                    approval = update.token
                with ctx.obj.progress("Updating translation catalogs"):
                    updated = update.write(approval)
    except (ProjectNotFoundError, OSError, TOMLKitError, ValueError) as error:
        result = Analysis()
        result.issue(
            "I18N005",
            Location("pyproject.toml"),
            message(error),
            "Check the project configuration.",
        )
    ctx.obj.detail(f"Analyzed {len(result.catalogs.snapshots)} catalog(s)")
    for issue in result.diagnostics:
        ctx.obj.log(
            logging.WARNING if issue.level == "warning" else logging.ERROR,
            f"{issue.code}: {issue.reason}",
        )
    if output == Format.json or envelope:
        view.print_json(command, result, updated, token, envelope=envelope)
    else:
        text_report(command, result, updated, dry_run, ctx.obj)
        if release and result.complete:
            typer.echo(
                f"Release checks passed. Source IDs: {len(result.id_owners)}"
            )
        if token:
            args = [
                "qgsmith",
                "--project",
                str(project.root),
                "i18n",
                "update",
                "--no-obsolete",
            ]
            if locations:
                args.extend(["--locations", locations.value])
            for name in domain or []:
                args.extend(["--domain", name])
            for name in language or []:
                args.extend(["--language", name])
            typer.echo(
                f"After review: {shlex.join(args)} --confirm-removal {token}"
            )
    if not result.complete:
        raise typer.Exit(3 if updated else 1)
    ctx.obj.log(logging.INFO, "Completed")


def confirm_removal(result: Analysis) -> None:
    view.plans(result, details=True, err=True)
    if not typer.confirm(
        "Permanently delete the listed inactive messages?",
        default=False,
        err=True,
    ):
        typer.echo("Update cancelled. No files written.", err=True)
        raise typer.Exit(1)


def text_report(
    command: str,
    result: Analysis,
    updated: list[str],
    dry_run: bool,
    output: CommandOutput,
) -> None:
    if command == "extract":
        view.messages(result)
    elif command == "stats":
        if result.catalogs.statistics:
            view.statistics(result, output.console())
        elif result.complete:
            typer.echo("No catalogs match the selected domains and languages.")
    elif command in ("check", "update"):
        view.plans(result, details=dry_run)
    view.diagnostics(result, output)
    if command == "check":
        errors = sum(d.level == "error" for d in result.diagnostics)
        warnings = len(result.diagnostics) - errors
        typer.echo(
            f"Messages: {len(result.all_messages())}, "
            f"catalogs: {len(result.catalogs.snapshots)}, "
            f"errors: {errors}, warnings: {warnings}"
        )
    if command != "update":
        return
    for path in updated:
        typer.echo(f"Updated {path}")
    if dry_run:
        typer.echo("Preview only. No files written.")
    elif result.complete and not updated:
        typer.echo("Catalogs are up to date.")


def setup(
    ctx: typer.Context,
    domain: Domain = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Runtime package directory inside the selected project.",
        ),
    ] = None,
    check: bool = typer.Option(
        False, "--check", help="Fail on missing, modified or outdated copies."
    ),
    update: bool = typer.Option(
        False, "--update", help="Upgrade unmodified managed copies."
    ),
    dry_run: Preview = False,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Install the plugin runtime and configured independent domain copies."""
    if domain and output:
        raise typer.BadParameter("Choose --domain or --output")
    if check and (update or dry_run):
        raise typer.BadParameter("Use --check separately")
    try:
        command = invocation(ctx)
        project = command.project()
        stage = f"Preparing translation runtime for {project.name}"
        with ctx.obj.progress(stage):
            plans = RuntimeSetup(
                project, domain, command.project_output(project, output)
            ).run(check=check, update=update, dry_run=dry_run)
    except CommitError as error:
        if not error.updated:
            raise
        paths = [str(path) for path in error.updated]
        raise PartialFailure(
            f"{message(error)}. Check the runtime copies with "
            "i18n setup --check before retrying.",
            data={"updated": paths},
            text="\n".join(f"Updated {path}" for path in paths),
        ) from error
    except (ValueError, OSError, ProjectNotFoundError, TOMLKitError) as error:
        raise OperationError(message(error)) from error
    items = []
    lines = [f"Translation runtime {RUNTIME_VERSION}"]
    for plan in plans:
        path = str(plan.directory.relative_to(project.root))
        state = "update" if plan.version else "install"
        if plan.current:
            state = "current"
        elif not (check or dry_run):
            state = "updated" if plan.version else "installed"
        items.append({"path": path, "state": state, "previous": plan.version})
        lines.append(
            f"{path}: {state} (previous: {plan.version or 'missing'})"
        )
    ctx.obj.result(
        {"version": RUNTIME_VERSION, "copies": items},
        "\n".join(lines),
        complete=not check or all(plan.current for plan in plans),
    )
    if check and not all(plan.current for plan in plans):
        raise typer.Exit(1)


def add(
    ctx: typer.Context,
    language: Annotated[
        str,
        typer.Argument(
            callback=locale_option,
            help="Target language or locale, e.g. ru_RU.",
        ),
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="New TS or XLIFF path inside the project; otherwise use "
            "the configured filename pattern.",
        ),
    ] = None,
    domain: Domain = None,
    locations: LocationMode = None,
    lookup: Mode = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Add a language by creating a new catalog from project sources."""
    try:
        command = invocation(ctx)
        project = command.project()
        stage = f"Preparing {language} catalog for {project.name}"
        with ctx.obj.progress(stage):
            path, configured = add_catalog(
                project,
                language,
                domain or "",
                lookup,
                command.project_output(project, output),
                locations,
            )
    except (
        ProjectNotFoundError,
        TOMLKitError,
        ValueError,
        OSError,
        SyntaxError,
    ) as error:
        raise OperationError(message(error)) from error
    if not configured:
        ctx.obj.warning(
            f"Not configured: include {path} in your pyproject.toml "
            "i18n catalog files."
        )
    ctx.obj.result(
        {"path": str(path), "configured": configured}, f"Created {path}"
    )


def list_catalogs(
    ctx: typer.Context,
    domain: Domains = None,
    language: Language = None,
    tool: str = typer.Option(
        "lrelease", "--lrelease", help="Qt lrelease executable to compare."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List configured catalogs and the state of their compiled outputs."""
    project = invocation(ctx).project()
    result = analyze(
        project, domain=domain, language=language, catalog_action="stats"
    )
    if not result.complete:
        raise ValueError(result.errors())
    root = project.output_directory("build", "build")
    publication = BuildPublication(project, root)
    planned = _qm_inventory(project, publication, tool)
    snapshots = result.catalogs.snapshots
    active_ids = {
        snapshot.domain
        for snapshot in snapshots.values()
        if next(snapshot.catalog.active_ids(), None) is not None
    }
    if any(snapshot.accepts_ids for snapshot in snapshots.values()):
        sources = analyze(project, domain=domain)
        if sources.complete:
            active_ids.update(sources.id_owners.values())
    rows = [
        _catalog_row(project, publication, path, snapshot, active_ids, planned)
        for path, snapshot in snapshots.items()
    ]
    text = [
        (row["language"], row["domain"] or "-", row["catalog"], row["status"])
        for row in rows
    ]
    ctx.obj.table(
        rows,
        (
            Column("Language"),
            Column("Domain"),
            Column("Catalog"),
            Column("Compilation"),
        ),
        text,
        empty="No catalogs configured.",
    )


def _qm_inventory(
    project: ProjectContext, publication: BuildPublication, tool: str
) -> dict[str, dict[Path, str]]:
    result = analyze(
        project, catalog_action="compare", output=publication.root
    )
    if not result.complete or not (
        result.catalogs.snapshots or result.id_owners
    ):
        return {}
    generation = Generation(project, publication, reuse=False)
    inputs = result.inputs | metadata_files(project)
    package = Path(project.package_name)
    qt = QtToolchain(tool)
    try:
        delivery = Delivery.prepare(result)
        planned = {name: {} for name in delivery.catalogs}
        for name, path, part in delivery.catalog_inputs(project):
            target = package / path
            data = RuntimeCatalog(part.catalog).render()
            planned[name][target] = generation.status(
                target, **PluginBuilder.qm_fingerprint(inputs, data, qt)
            )
    except ValueError:
        # A readable catalog can still fail delivery validation. Do not mark
        # its existing output current when no compilable plan can be made.
        return {}
    return planned


def _catalog_row(
    project: ProjectContext,
    publication: BuildPublication,
    path: str,
    snapshot: Snapshot,
    active_ids: set[str],
    planned: dict[str, dict[Path, str]],
) -> dict:
    if path in planned:
        statuses = planned[path]
    else:
        relative = (project.root / path).relative_to(project.source_root)
        parts = catalog_partitions(
            snapshot, ids_active=snapshot.domain in active_ids
        )
        targets = [
            Path(project.package_name) / qm_target(relative, part.policy)
            for part in parts
        ]
        statuses = {
            target: publication.target_status(target, None)
            for target in targets
        }
    outputs = [
        {
            "path": str((publication.root / target).relative_to(project.root)),
            "status": status,
        }
        for target, status in statuses.items()
    ]
    status = (
        ", ".join(dict.fromkeys(item["status"] for item in outputs))
        or "not compiled"
    )
    return {
        "language": snapshot.catalog.language,
        "domain": snapshot.domain,
        "catalog": path,
        "status": status,
        "outputs": outputs,
    }


def remove_language(
    ctx: typer.Context,
    language: Annotated[
        str,
        typer.Argument(
            callback=locale_option, help="Exact language or locale to remove."
        ),
    ],
    domain: Domains = None,
    dry_run: Preview = False,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Confirm removal of the listed catalogs."
    ),
    no_input: bool = typer.Option(
        False, "--no-input", help="Do not ask for confirmation."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Permanently remove selected source catalogs after confirmation."""
    project = invocation(ctx).project()
    plan = plan_removal(project, language, domain)
    entries = [
        {
            "path": str(entry.guard.target),
            "domain": entry.domain,
            "language": entry.language,
            "messages": entry.messages,
        }
        for entry in plan
    ]
    lines = [
        f"{item['path']} ({item['messages']} messages; "
        f"domain: {item['domain'] or 'default'})"
        for item in entries
    ]
    if dry_run:
        ctx.obj.result(
            {"catalogs": entries, "removed": []},
            "\n".join([*lines, "Preview only. No catalogs removed."]),
        )
        return
    if not yes:
        if not ctx.obj.can_prompt(no_input):
            raise typer.BadParameter(
                "Specify --yes to remove catalogs without input, "
                "or use --dry-run"
            )
        typer.echo("\n".join(lines), err=True)
        if not typer.confirm(
            "Permanently delete these source catalogs and their translations?",
            default=False,
            err=True,
        ):
            raise OperationError("Removal cancelled. No catalogs removed.")
    try:
        removed = remove_catalogs(plan)
    except CommitError as error:
        if not error.updated:
            raise
        raise PartialFailure(
            f"{message(error)}. Check the remaining catalogs before retrying.",
            data={
                "catalogs": entries,
                "removed": list(map(str, error.updated)),
            },
            text="\n".join(f"Removed {path}" for path in error.updated),
        ) from error
    note = (
        "Review i18n files and languages in pyproject.toml "
        "before updating or rebuilding."
    )
    ctx.obj.result(
        {
            "catalogs": entries,
            "removed": list(map(str, removed)),
            "nextStep": note,
        },
        "\n".join([*(f"Removed {path}" for path in removed), note]),
    )


def update(
    ctx: typer.Context,
    locations: LocationMode = None,
    format: Output = Format.text,
    json_output: Json = False,
    domain: Domains = None,
    language: Language = None,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview changes without writing files."
    ),
    no_obsolete: bool = typer.Option(
        False,
        "--no-obsolete",
        help="Permanently remove inactive messages after confirmation.",
    ),
    confirm_removal: str | None = typer.Option(
        None,
        "--confirm-removal",
        help="Approve removals using the token from --dry-run.",
    ),
    no_input: bool = typer.Option(
        False,
        "--no-input",
        help="Require an approval token without prompting.",
    ),
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Write catalog changes from sources. Use --dry-run to preview."""
    if (dry_run or not no_obsolete) and confirm_removal is not None:
        raise typer.BadParameter(
            "--confirm-removal requires --no-obsolete without --dry-run"
        )
    report(
        ctx,
        "update",
        Format.json if json_output else format,
        domain,
        language,
        dry_run=dry_run,
        approval=confirm_removal,
        prune=no_obsolete,
        locations=locations,
        envelope=json_output,
        no_input=no_input,
    )


def check(
    ctx: typer.Context,
    format: Output = Format.text,
    json_output: Json = False,
    domain: Domains = None,
    language: Language = None,
    release: bool = typer.Option(
        False,
        "--release",
        help="Verify release catalogs, coverage and compiled ID fallbacks.",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Fail if catalogs need an update, including source locations.",
    ),
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Validate sources and translations and summarize differences."""
    if release and (domain or language):
        raise typer.BadParameter(
            "--release requires the entire project; omit filters"
        )
    report(
        ctx,
        "check",
        format,
        domain,
        language,
        strict=strict,
        release=release,
        envelope=json_output,
    )


def stats(
    ctx: typer.Context,
    format: Output = Format.text,
    json_output: Json = False,
    domain: Domains = None,
    language: Language = None,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Show catalog progress, resolving ambiguous TS IDs from sources."""
    report(ctx, "stats", format, domain, language, envelope=json_output)


def compile_catalogs(
    ctx: typer.Context,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Staging root (default: build/PROJECT in the selected "
            "project). Filters use separate subdirectories.",
        ),
    ] = None,
    domain: Domains = None,
    language: Language = None,
    tool: str = typer.Option(
        "lrelease", "--lrelease", help="Qt lrelease executable."
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Compile QM files and a translator manifest in a staging directory."""
    try:
        command = invocation(ctx)
        project = command.project()
        delivery = StagedDelivery(
            project, command.path(output), domain, language
        )
        with ctx.obj.progress(f"Compiling translations for {project.name}"):
            root, artifacts = delivery.compile(tool)
    except CommitError as error:
        if not error.updated:
            raise
        paths = [str(path) for path in error.updated]
        raise PartialFailure(
            f"{message(error)}. Fix the output error and rerun i18n compile "
            "with the same selection.",
            data={"updated": paths},
            text="\n".join(f"Updated {path}" for path in paths),
        ) from error
    except (
        ProjectNotFoundError,
        TOMLKitError,
        OSError,
        ValueError,
        SyntaxError,
    ) as error:
        raise OperationError(message(error)) from error
    manifest = str(root / "i18n/catalogs.json")
    ctx.obj.result(
        {
            "paths": [str(root / artifact.path) for artifact in artifacts],
            "manifest": manifest,
        },
        "\n".join(
            [
                *(
                    f"{artifact.mode} {artifact.language}: "
                    f"{root / artifact.path}"
                    for artifact in artifacts
                ),
                f"Manifest: {manifest}",
            ]
        ),
    )


@contextmanager
def exchange_project(
    ctx: typer.Context,
) -> Iterator[tuple[ProjectContext | None, Path]]:
    """Resolve standalone paths from the working directory outside projects."""
    try:
        project = invocation(ctx).project()
    except ProjectNotFoundError:
        project = None
    try:
        yield project, invocation(ctx).cwd
    except (ValueError, OSError, SyntaxError) as error:
        raise OperationError(message(error)) from error


def finish_exchange(
    prepared: PreparedExchange,
    action: str,
    dry_run: bool,
    output: CommandOutput,
) -> None:
    if not dry_run:
        try:
            with output.progress("Writing translation catalogs"):
                prepared.write()
        except CommitError as error:
            if not error.updated:
                raise
            paths = [str(path) for path in error.updated]
            raise PartialFailure(
                f"{message(error)}. Review the remaining files with "
                "--dry-run before retrying.",
                data={"updated": paths},
                text="\n".join(f"{action} {path}" for path in paths),
            ) from error
    lines = [f"No incoming catalog for {path}" for path in prepared.missing]
    files = []
    for file in prepared.files:
        changed = file.original != file.data
        summary = file.summary if isinstance(file, CatalogMerge) else {}
        path = str(file.target)
        files.append({"path": path, "changed": changed, "summary": summary})
        lines.append(_exchange_line(path, action, dry_run, changed, summary))
    output.result(
        {
            "files": files,
            "missing": [str(path) for path in prepared.missing],
            "dryRun": dry_run,
        },
        "\n".join(lines),
    )


def _exchange_line(
    path: str,
    action: str,
    dry_run: bool,
    changed: bool,
    summary: dict,
) -> str:
    if not dry_run:
        label = action if changed else "No changes to"
        return f"{label} {path}"
    state = "changed" if changed else "unchanged"
    if summary:
        state += "; " + ", ".join(f"{key}: {n}" for key, n in summary)
    return f"Preview: {path} ({state})"


def convert(
    ctx: typer.Context,
    source: Source = None,
    target: Target = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Batch output directory."),
    ] = None,
    to: Annotated[
        str | None,
        typer.Option("--to", help="Batch format: po, pot, ts, xlf, xliff."),
    ] = None,
    domain: Domains = None,
    language: Language = None,
    dry_run: Preview = False,
    lookup: Mode = None,
    force: bool = typer.Option(
        False,
        "--force",
        help="Replace an existing output file after validation.",
    ),
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Convert SOURCE TARGET or export with --to FORMAT -o DIRECTORY."""
    with exchange_project(ctx) as (project, root):
        if source and target is not None:
            if output or to or domain or language:
                raise typer.BadParameter(
                    "Use filters and --to/--output only for batch exchange"
                )
            primary = ExchangeCatalog(root / source, project, lookup)
            file = primary.convert(root / target, force=force)
            prepared = PreparedExchange([file])
        else:
            if not output or lookup:
                raise typer.BadParameter(
                    "Specify SOURCE TARGET or --to FORMAT -o DIRECTORY"
                )
            if source or to not in ("po", "pot", "ts", "xlf", "xliff"):
                raise typer.BadParameter(
                    "Specify --to po|pot|ts|xlf|xliff and --output DIRECTORY"
                )
            if not project:
                raise ValueError("Batch exchange requires a project")
            batch = BatchExchange(project, root / output, domain, language)
            prepared = batch.convert(to, force=force)
        finish_exchange(prepared, "Converted to", dry_run, ctx.obj)


def merge(
    ctx: typer.Context,
    target: Annotated[
        Path,
        typer.Argument(
            metavar="TARGET",
            help="Existing TS or XLIFF file to update, or a batch directory.",
        ),
    ],
    sources: Annotated[
        list[Path] | None,
        typer.Argument(
            metavar="SOURCE...",
            help="One or more TS, XLIFF or PO files. Omit for batch mode.",
        ),
    ] = None,
    lookup: Mode = None,
    dry_run: Preview = False,
    domain: Domains = None,
    language: Language = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """Merge TARGET SOURCE... or import a batch with merge DIRECTORY."""
    with exchange_project(ctx) as (project, root):
        if sources:
            if domain or language:
                raise typer.BadParameter(
                    "Use filters and --to/--output only for batch exchange"
                )
            primary = ExchangeCatalog(root / target, project, lookup)
            file = primary.merge([root / path for path in sources])
            prepared = PreparedExchange([file])
        else:
            if lookup or not (root / target).is_dir():
                raise typer.BadParameter(
                    "Specify TARGET SOURCE... or a batch directory"
                )
            if not project:
                raise ValueError("Batch exchange requires a project")
            batch = BatchExchange(project, root / target, domain, language)
            prepared = batch.merge()
        finish_exchange(prepared, "Merged translations into", dry_run, ctx.obj)


def extract(
    ctx: typer.Context,
    format: Output = Format.text,
    domain: Domains = None,
    json_output: Json = False,
    quiet: Quiet = False,
    verbose: Verbose = False,
    color: ColorOption = Color.auto,
    log_file: LogFile = None,
    log_level: LogLevel = None,
) -> None:
    """List messages and locations without reading or writing catalogs."""
    report(ctx, "extract", format, domain, envelope=json_output)
