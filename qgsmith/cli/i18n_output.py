# SPDX-License-Identifier: GPL-2.0-or-later

"""Text and machine-readable views of translation reports."""

import json
from dataclasses import asdict, replace

import typer
from rich.console import Console

from qgsmith.cli.runtime import Output, result_json
from qgsmith.cli.runtime import message as diagnostic_text
from qgsmith.cli.tables import Column, print_rows
from qgsmith.features.i18n.model import Analysis, Diagnostic, Location


def location(loc: Location) -> str:
    return f"{loc.path}:{loc.line}:{loc.column or 1}" if loc.line else loc.path


def diagnostics(result: Analysis, output: Output) -> None:
    for issue in result.diagnostics:
        issue = _safe_diagnostic(issue)
        output.diagnostic(
            issue.level,
            f"{issue.code} at {location(issue.location)}: {issue.reason}",
            "yellow" if issue.level == "warning" else "red",
        )
        typer.echo(f"  {diagnostic_text(issue.fix)}", err=True)
        for related in issue.related:
            typer.echo(f"  See {diagnostic_text(location(related))}", err=True)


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


def plans(result: Analysis, *, details: bool, err: bool = False) -> None:
    for path, snapshot, comparison in result.catalogs.compared():
        plan = comparison.changes
        refresh = comparison.refresh
        summary = [f"{len(keys)} {kind}" for kind, keys in plan.items()]
        summary.append(f"{len(refresh)} metadata changes")
        if snapshot.language_changed:
            summary.append("fill missing language attributes")
        typer.echo(f"{path}: {', '.join(summary)}", err=err)
        if details:
            show_changes({**plan, "refresh": refresh}, err=err)
    if details:
        for pairs in result.catalogs.transfers.values():
            for old, new in pairs:
                typer.echo(f"Possible transfer: {old} -> {new}", err=err)


def show_changes(changes: dict, *, err: bool = False) -> None:
    for kind, keys in changes.items():
        if kind != "unchanged":
            for key in keys:
                typer.echo(f"  {kind}: {key}", err=err)


def statistics(result: Analysis, console: Console) -> None:
    counts_labels = ("Finished", "Unfinished", "Empty", "Vanished", "Obsolete")
    columns = (
        Column("Domain"),
        Column("Language"),
        Column("Catalog"),
        *(
            Column(label, numeric=True)
            for label in ("Total", *counts_labels, "Progress")
        ),
    )
    rows = []
    for path, snapshot, counts in result.catalogs.measured():
        total = counts["finished"] + counts["unfinished"]
        done = sum(entry.ready for entry in snapshot.catalog.entries.values())
        progress = f"{done / total:.1%}" if total else "-"
        values = [str(counts[label.lower()]) for label in counts_labels]
        identity = [snapshot.domain or "-", snapshot.catalog.language, path]
        rows.append([*identity, str(total), *values, progress])
    print_rows(console, columns, rows)


def print_json(
    command: str,
    result: Analysis,
    updated: list[str],
    token: str | None,
    *,
    envelope: bool = False,
) -> None:
    diagnostics = [_safe_diagnostic(item) for item in result.diagnostics]
    report = {
        "version": 1,
        "command": command,
        "complete": result.complete,
        "source_language": result.source_language,
        "diagnostics": diagnostics,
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
    if envelope:
        warnings = [item for item in diagnostics if item.level == "warning"]
        typer.echo(result_json(report, warnings, default=asdict))
    else:
        typer.echo(
            json.dumps(
                report, default=asdict, ensure_ascii=False, sort_keys=True
            )
        )


def _safe_diagnostic(issue: Diagnostic) -> Diagnostic:
    # Other reasons can contain literal source and translation keys.
    if issue.code == "I18N013":
        return replace(issue, reason=diagnostic_text(issue.reason))
    return issue
