import re
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer
from tomlkit.exceptions import TOMLKitError

from qgsmith.features.i18n.model import Analysis, Location
from qgsmith.features.i18n.operations import (
    BatchExchange,
    CatalogUpdate,
    ExchangeCatalog,
    PreparedExchange,
    StagedDelivery,
    add_catalog,
    analyze_command,
)
from qgsmith.features.i18n.setup import RUNTIME_VERSION, RuntimeSetup
from qgsmith.project.context import (
    ProjectContext,
    ProjectLocator,
    ProjectNotFoundError,
)

from . import i18n_output as view

app = typer.Typer(
    help="Maintain Qt translation catalogs and compile plugin translations.",
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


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
) -> None:
    updated: list[str] = []
    token = None
    try:
        project = ProjectLocator().discover()
        result = analyze_command(
            project,
            command,
            domain,
            language,
            strict=strict,
            release=release,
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
                if update.token and approval is None and interactive(output):
                    confirm_removal(result)
                    approval = update.token
                updated = update.write(approval)
    except (ProjectNotFoundError, OSError, TOMLKitError, ValueError) as error:
        result = Analysis()
        result.issue(
            "I18N005",
            Location("pyproject.toml"),
            str(error),
            "Check the project configuration.",
        )
    if output == Format.json:
        view.print_json(command, result, updated, token)
    else:
        text_report(command, result, updated, dry_run)
        if release and result.complete:
            typer.echo(
                f"Release checks passed. Source IDs: {len(result.id_owners)}"
            )
        if token:
            args = ["qgsmith", "i18n", "update", "--no-obsolete"]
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
        raise typer.Exit(1)


def interactive(output: Format) -> bool:
    return output == Format.text and all(
        stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
    )


def confirm_removal(result: Analysis) -> None:
    view.plans(result, details=True)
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
) -> None:
    if command == "extract":
        view.messages(result)
    elif command == "stats" and result.catalogs.statistics:
        view.statistics(result)
    elif command in ("check", "update"):
        view.plans(result, details=dry_run)
    view.diagnostics(result)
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


@app.command()
def setup(
    domain: Domain = None,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Project-relative runtime package directory.",
        ),
    ] = None,
    check: bool = typer.Option(
        False, "--check", help="Fail on missing, modified or outdated copies."
    ),
    update: bool = typer.Option(
        False, "--update", help="Upgrade unmodified managed copies."
    ),
    dry_run: Preview = False,
) -> None:
    """Install the plugin runtime and configured independent domain copies."""
    if domain and output:
        raise typer.BadParameter("Choose --domain or --output")
    if check and (update or dry_run):
        raise typer.BadParameter("Use --check separately")
    try:
        project = ProjectLocator().discover()
        plans = RuntimeSetup(project, domain, output).run(
            check=check,
            update=update,
            dry_run=dry_run,
        )
    except (ValueError, OSError, ProjectNotFoundError, TOMLKitError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"Translation runtime {RUNTIME_VERSION}")
    for plan in plans:
        path = plan.directory.relative_to(project.root)
        state = "update" if plan.version else "install"
        if plan.current:
            state = "current"
        elif not (check or dry_run):
            state = "updated" if plan.version else "installed"
        typer.echo(f"{path}: {state} (previous: {plan.version or 'missing'})")
    if check and not all(plan.current for plan in plans):
        raise typer.Exit(1)


@app.command()
def add(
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
            help="New project-relative TS or XLIFF path; otherwise use "
            "the configured filename pattern.",
        ),
    ] = None,
    domain: Domain = None,
    locations: LocationMode = None,
    lookup: Mode = None,
) -> None:
    """Add a language by creating a new catalog from project sources."""
    try:
        project = ProjectLocator().discover()
        path, configured = add_catalog(
            project, language, domain or "", lookup, output, locations
        )
    except (
        ProjectNotFoundError,
        TOMLKitError,
        ValueError,
        OSError,
        SyntaxError,
    ) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"Created {path}")
    if not configured:
        typer.echo(
            f"Not configured: include {path} in your pyproject.toml "
            "i18n catalog files.",
            err=True,
        )


@app.command()
def update(
    locations: LocationMode = None,
    format: Output = Format.text,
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
) -> None:
    """Write catalog changes from sources. Use --dry-run to preview."""
    if (dry_run or not no_obsolete) and confirm_removal is not None:
        raise typer.BadParameter(
            "--confirm-removal requires --no-obsolete without --dry-run"
        )
    report(
        "update",
        format,
        domain,
        language,
        dry_run=dry_run,
        approval=confirm_removal,
        prune=no_obsolete,
        locations=locations,
    )


@app.command()
def check(
    format: Output = Format.text,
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
) -> None:
    """Validate sources and translations and summarize differences."""
    if release and (domain or language):
        raise typer.BadParameter(
            "--release requires the entire project; omit filters"
        )
    report("check", format, domain, language, strict=strict, release=release)


@app.command()
def stats(
    format: Output = Format.text,
    domain: Domains = None,
    language: Language = None,
) -> None:
    """Show catalog progress, resolving ambiguous TS IDs from sources."""
    report("stats", format, domain, language)


@app.command("compile")
def compile_catalogs(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Project-relative staging root (default: build/PROJECT). "
            "Filters use separate subdirectories.",
        ),
    ] = None,
    domain: Domains = None,
    language: Language = None,
    tool: str = typer.Option(
        "lrelease", "--lrelease", help="Qt lrelease executable."
    ),
) -> None:
    """Compile QM files and a translator manifest in a staging directory."""
    try:
        project = ProjectLocator().discover()
        delivery = StagedDelivery(project, output, domain, language)
        root, artifacts = delivery.compile(tool)
    except (
        ProjectNotFoundError,
        TOMLKitError,
        OSError,
        ValueError,
        SyntaxError,
    ) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    for artifact in artifacts:
        typer.echo(
            f"{artifact.mode} {artifact.language}: {root / artifact.path}"
        )
    typer.echo(f"Manifest: {root / 'i18n/catalogs.json'}")


@contextmanager
def exchange_project() -> Iterator[tuple[ProjectContext | None, Path]]:
    """Resolve standalone paths from the working directory outside projects."""
    try:
        project = ProjectLocator().discover()
    except ProjectNotFoundError:
        project = None
    try:
        yield project, project.root if project else Path.cwd()
    except (ValueError, OSError, SyntaxError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error


def finish_exchange(
    prepared: PreparedExchange, action: str, dry_run: bool
) -> None:
    if not dry_run:
        prepared.write()
    for path in prepared.missing:
        typer.echo(f"No incoming catalog for {path}")
    for file in prepared.files:
        label = action if file.original != file.data else "No changes to"
        state = "changed" if file.original != file.data else "unchanged"
        if dry_run and file.summary:
            state += "; " + ", ".join(f"{key}: {n}" for key, n in file.summary)
        typer.echo(
            f"{label} {file.target}"
            if not dry_run
            else f"Preview: {file.target} ({state})"
        )


@app.command()
def convert(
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
) -> None:
    """Convert SOURCE TARGET or export with --to FORMAT -o DIRECTORY."""
    with exchange_project() as (project, root):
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
        finish_exchange(prepared, "Converted to", dry_run)


@app.command()
def merge(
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
            metavar="[SOURCE...]",
            help="One or more TS, XLIFF or PO files. Omit for batch mode.",
        ),
    ] = None,
    lookup: Mode = None,
    dry_run: Preview = False,
    domain: Domains = None,
    language: Language = None,
) -> None:
    """Merge TARGET SOURCE... or import a batch with merge DIRECTORY."""
    with exchange_project() as (project, root):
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
        finish_exchange(prepared, "Merged translations into", dry_run)


@app.command()
def extract(format: Output = Format.text, domain: Domains = None) -> None:
    """List messages and locations without reading or writing catalogs."""
    report("extract", format, domain)
