"""Text and machine-readable views of translation reports."""

import json
from dataclasses import asdict

import typer

from qgsmith.features.i18n.model import Analysis, Location


def location(loc: Location) -> str:
    return f"{loc.path}:{loc.line}:{loc.column or 1}" if loc.line else loc.path


def diagnostics(result: Analysis) -> None:
    for issue in result.diagnostics:
        typer.echo(
            f"{location(issue.location)}: {issue.level} {issue.code}: "
            f"{issue.reason}",
            err=True,
        )
        typer.echo(f"  {issue.fix}", err=True)
        for related in issue.related:
            typer.echo(f"  See {location(related)}", err=True)


def messages(result: Analysis) -> None:
    for message in result.all_messages():
        prefix = f"[{message.domain}] " if message.domain else ""
        form = " [plural]" if message.numerus else ""
        typer.echo(f"{prefix}{message.key}{form}")
        if message.id:
            typer.echo(f"  {message.context}: {message.source or ''}")
        label = [f"#@ {message.label}"] if message.label else []
        for loc in message.locations:
            typer.echo(f"  {location(loc)}")
        for hint in label + message.extra_comments + message.annotations:
            typer.echo(f"  {hint}")


def plans(result: Analysis, *, details: bool) -> None:
    for path, snapshot, comparison in result.catalogs.compared():
        plan = comparison.changes
        refresh = comparison.refresh
        summary = [f"{len(keys)} {kind}" for kind, keys in plan.items()]
        summary.append(f"{len(refresh)} metadata changes")
        if snapshot.language_changed:
            summary.append("fill missing language attributes")
        typer.echo(f"{path}: {', '.join(summary)}")
        if details:
            show_changes({**plan, "refresh": refresh})
    if details:
        for pairs in result.catalogs.transfers.values():
            for old, new in pairs:
                typer.echo(f"Possible transfer: {old} -> {new}")


def show_changes(changes: dict) -> None:
    for kind, keys in changes.items():
        if kind != "unchanged":
            for key in keys:
                typer.echo(f"  {kind}: {key}")


def statistics(result: Analysis) -> None:
    rows = [
        [
            "Domain",
            "Language",
            "Catalog",
            "Total",
            "Finished",
            "Unfinished",
            "Empty",
            "Vanished",
            "Obsolete",
            "Progress",
        ]
    ]
    for path, snapshot, counts in result.catalogs.measured():
        total = counts["finished"] + counts["unfinished"]
        done = sum(entry.ready for entry in snapshot.catalog.entries.values())
        progress = f"{done / total:.1%}" if total else "-"
        values = [str(counts[k.lower()]) for k in rows[0][4:-1]]
        identity = [snapshot.domain or "-", snapshot.catalog.language, path]
        rows.append([*identity, str(total), *values, progress])
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    for row in rows:
        typer.echo(
            "  ".join(
                s.ljust(w) for s, w in zip(row, widths, strict=True)
            ).rstrip()
        )


def print_json(
    command: str,
    result: Analysis,
    updated: list[str],
    token: str | None,
) -> None:
    report = {
        "version": 1,
        "command": command,
        "complete": result.complete,
        "source_language": result.source_language,
        "diagnostics": result.diagnostics,
        "catalog_domains": result.catalogs.catalog_domains,
        "language_changes": [
            p
            for p, s in result.catalogs.snapshots.items()
            if s.language_changed
        ],
        "statistics": result.catalogs.statistics,
        "catalog_languages": {
            p: s.catalog.language for p, s in result.catalogs.snapshots.items()
        },
        "updated": updated,
        "confirm_removal": token,
    }
    if command != "stats":
        report.update(
            messages=result.all_messages(),
            catalogs=result.catalogs.plans,
            metadata_changes=result.catalogs.refresh,
            transfer_candidates=result.catalogs.transfers,
            id_catalogs=result.catalogs.id_catalogs,
        )
    typer.echo(
        json.dumps(report, default=asdict, ensure_ascii=False, sort_keys=True)
    )
