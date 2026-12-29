# SPDX-License-Identifier: GPL-2.0-or-later

from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.project.build_state import FileIdentity
from qgsmith.features.project.context import ProjectContext
from qgsmith.infrastructure.filesystem.atomic import CommitError, Replacement

from .project import analyze
from .reader import Snapshot


@dataclass(frozen=True)
class CatalogRemoval:
    """Bind a removal decision to the exact reviewed catalog files."""

    guard: Replacement
    identity: FileIdentity
    domain: str
    language: str
    messages: int

    @classmethod
    def review(cls, target: Path, snapshot: Snapshot) -> "CatalogRemoval":
        data = snapshot.data
        assert data is not None
        guard = Replacement(target, data, data)
        guard.verify()
        return cls(
            guard,
            FileIdentity.at(target, data),
            snapshot.domain,
            snapshot.catalog.language,
            len(snapshot.catalog.entries),
        )

    def verify(self) -> None:
        self.guard.verify()
        target = self.guard.target
        if not self.identity.matches(target, target.read_bytes()):
            raise ValueError(f"Catalog changed since review: {target}")


def plan_removal(
    project: ProjectContext, language: str, domains: list[str] | None
) -> list[CatalogRemoval]:
    """Review one exact locale without modifying catalogs."""
    result = analyze(
        project, domain=domains, language=[language], catalog_action="stats"
    )
    if not result.complete:
        raise ValueError(result.errors())
    plan = [
        CatalogRemoval.review(project.root / path, snapshot)
        for path, snapshot in result.catalogs.snapshots.items()
    ]
    if not plan:
        raise ValueError(f"No configured catalog for {language}")
    return plan


def remove_catalogs(plan: list[CatalogRemoval]) -> list[Path]:
    """Verify the complete reviewed set before removing any catalog."""
    for entry in plan:
        entry.verify()
    removed = []
    try:
        for entry in plan:
            entry.verify()
            entry.guard.target.unlink()
            removed.append(entry.guard.target)
    except KeyboardInterrupt as error:
        if not removed:
            raise
        raise CommitError(
            RuntimeError("Removal interrupted"), removed
        ) from error
    except (ValueError, OSError) as error:
        raise CommitError(error, removed) from error
    return removed
