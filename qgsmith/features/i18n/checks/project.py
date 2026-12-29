# SPDX-License-Identifier: GPL-2.0-or-later

from qgsmith.features.project.context import ProjectContext

from ..catalogs.project import CatalogAction, analyze
from ..model import Analysis, Location


def analyze_command(
    project: ProjectContext,
    command: str,
    domain: list[str] | None,
    language: list[str] | None,
    *,
    strict: bool,
    locations: str | None,
) -> Analysis:
    actions: dict[str, CatalogAction] = {
        "check": "compare",
        "update": "update",
        "stats": "stats",
        "extract": "extract",
    }
    result = analyze(
        project,
        domain=domain,
        language=language,
        catalog_action=actions[command],
        locations=locations,
    )
    snapshots = result.catalogs.snapshots
    if (
        result.complete
        and not snapshots
        and (command in ("stats", "update") or strict)
    ):
        result.issue(
            "I18N005",
            Location("pyproject.toml"),
            "No configured catalogs",
            "Configure i18n.files and run qgsmith i18n add LANGUAGE.",
        )
    if strict:
        result.check_current()
    return result
