# SPDX-License-Identifier: GPL-2.0-or-later

"""Prepare and publish project translation catalog changes."""

from dataclasses import dataclass, replace
from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import contained_path
from qgsmith.infrastructure.filesystem.atomic import CommitError, commit_files

from ..config import project_config
from ..model import Analysis, Location
from .editor import empty_catalog
from .project import CatalogReader, analyze, configured_mode
from .reader import Snapshot
from .storage import CatalogWrites


@dataclass
class CatalogUpdate:
    """Coordinate preview and publication for one analyzed project state.

    Pruning derives new comparisons without changing the original plans.
    Report from ``analysis`` on this object; its diagnostics are shared
    with the input analysis. Reanalyze after a failed or partial write.
    """

    root: Path
    analysis: Analysis
    prune: bool

    def __post_init__(self) -> None:
        if self.prune:
            review = self.analysis.catalogs
            self.analysis = replace(
                self.analysis, catalogs=review.pruning(self.analysis)
            )
        self._writes = CatalogWrites(self.root, self.analysis)
        self.token = self._writes.token

    def preview(self) -> str | None:
        """Validate the planned output without creating directories or files.

        :return: Removal token or ``None``. Check ``analysis.complete`` to
            distinguish a failed preview (I18N010) from no removals.
        """
        try:
            self._writes.prepare(self.token)
        except (ValueError, OSError, SyntaxError) as error:
            self._report_failure(error)
            return None
        return self.token

    def write(self, approval: str | None) -> list[str]:
        """Prepare again with the supplied approval and commit the batch.

        :param approval: Reviewed token for removals, otherwise ``None``.
        :return: Project-relative paths published, including any reported
            by a partial commit. Other handled failures return an empty list.
            Check ``analysis.complete`` for I18N010 even with a nonempty
            result. Created directories and published files are not undone.
        """
        try:
            files = self._writes.prepare(approval)
            for file in files:
                if file.original is None:
                    file.target.parent.mkdir(parents=True, exist_ok=True)
            paths = commit_files(files)
        except (ValueError, OSError, SyntaxError) as error:
            self._report_failure(error)
            paths = error.updated if isinstance(error, CommitError) else []
        return [path.relative_to(self.root).as_posix() for path in paths]

    def _report_failure(self, error: Exception) -> None:
        """Record the update error and recovery guidance on the analysis."""
        self.analysis.issue(
            "I18N010",
            Location("pyproject.toml"),
            str(error),
            "Review qgsmith i18n update --dry-run before retrying.",
        )


def catalog_path(
    project: ProjectContext, language: str, domain: str, lookup: str | None
) -> Path:
    settings = project_config(project).domains.get(domain)
    if not settings:
        raise ValueError("Specify a configured --domain")
    return settings.output(language, lookup)


def add_catalog(
    project: ProjectContext,
    language: str,
    domain: str,
    lookup: str | None,
    output: Path | None,
    locations: str | None = None,
) -> tuple[Path, bool]:
    path = output or catalog_path(project, language, domain, lookup)
    target = project.root / path
    name = contained_path(project.root, target)
    if path.is_absolute() or not target.resolve().is_relative_to(
        project.source_root
    ):
        raise ValueError("Expected a relative catalog path inside the plugin")
    if target.exists():
        raise ValueError(f"Catalog already exists: {name}")
    if not target.parent.is_dir():
        raise ValueError(
            f"Create the catalog directory first: {target.parent}"
        )
    policy, owner = configured_mode(project, target, lookup)
    result = analyze(project, locations=locations)
    if not result.complete:
        raise ValueError(result.errors())
    if (domain and domain not in result.domains) or (
        not domain and result.domains
    ):
        raise ValueError("Specify a configured --domain")
    catalog = empty_catalog(
        language, result.source_language, path.suffix != ".ts"
    )
    mode = (
        (result.locations or "absolute")
        if path.suffix == ".ts"
        else "absolute"
    )
    if path.suffix != ".ts" and locations:
        raise ValueError("--locations requires a TS output")
    snapshot = Snapshot(None, catalog, policy, domain, mode)
    reader = CatalogReader(project, result, "add", None)
    guards = reader.guards(name, snapshot)
    result.compare_catalog(name, snapshot)
    files = CatalogWrites(project.root, result).prepare()
    commit_files(guards + files)
    return path, owner is not None
