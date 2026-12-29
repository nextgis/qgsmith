# SPDX-License-Identifier: GPL-2.0-or-later

"""Prepare project and standalone catalog exchange operations."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.infrastructure.filesystem.atomic import Replacement, commit_files

from ..catalogs.project import (
    CatalogAction,
    CatalogReader,
    analyze,
    configured_mode,
)
from ..catalogs.reader import Lookup, Snapshot
from ..config import locale
from ..model import Analysis
from .conversion import export
from .merge import CatalogMerge, merge_catalogs


@dataclass(frozen=True)
class PreparedExchange:
    """Keep validated outputs and unmatched project paths for CLI reporting."""

    files: Sequence[Replacement]
    missing: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        if not self.files:
            raise ValueError("No matching exchange catalogs")

    def write(self) -> None:
        """Create output directories and commit with per-file atomicity.

        Directories and earlier replacements survive a later failure.
        """
        for file in self.files:
            file.target.parent.mkdir(parents=True, exist_ok=True)
        commit_files(self.files)


@dataclass(frozen=True)
class _ExchangePolicy:
    """Resolve the primary lookup and constrain configured exchange peers.

    An empty domain denotes the default project domain. Only ``None``
    denotes an unconfigured file. Batch snapshots already carry the final
    lookup, so compare incoming ownership directly without a CLI override.
    """

    lookup: Lookup
    domain: str | None
    constraint: str | None = None

    def check_source(self, project: ProjectContext, source: Path) -> None:
        """Allow unconfigured inputs or inputs with the same owner and mode."""
        mode, owner = configured_mode(
            project, source.resolve(), self.constraint
        )
        if owner is not None and (
            mode is not self.lookup or owner != self.domain
        ):
            raise ValueError(f"Conflicting domain or lookup mode: {source}")

    def output_mode(self, project: ProjectContext, target: Path) -> Lookup:
        """Validate the target and inherit its mode for an unowned source."""
        mode, _ = configured_mode(project, target, self.constraint)
        return mode if self.domain is None else self.lookup

    @classmethod
    def resolve(
        cls, project: ProjectContext | None, path: Path, lookup: str | None
    ) -> "_ExchangePolicy":
        """Resolve an individual primary and its explicit lookup constraint."""
        if project is None:
            return cls(Lookup(lookup) if lookup else Lookup.AUTO, None)
        mode, owner = configured_mode(project, path, lookup)
        if owner is not None and mode is not Lookup.AUTO:
            lookup = mode.value
        return cls(mode, owner, lookup)


@dataclass(frozen=True)
class ExchangeCatalog:
    """Prepare exports from or merges into one primary, without writing.

    A batch supplies its analyzed snapshot. For individual files resolve
    ownership from the project, keeping the unnamed domain distinct from
    an unconfigured path. Outside a project only the requested lookup applies.
    """

    path: Path
    project: ProjectContext | None
    lookup: str | None = None
    snapshot: Snapshot | None = None

    def convert(self, target: Path, *, force: bool) -> Replacement:
        """Use the target's lookup only when the source has no owner."""
        check_exchange_target(target)
        policy = self._policy()
        mode = policy.lookup
        if self.project is not None and self.snapshot is None:
            mode = policy.output_mode(self.project, target)
        snapshot = self._read(policy)
        if self.path.resolve() == target.resolve():
            raise ValueError("Source and target must be different files")
        if target.exists() and not force:
            raise ValueError(
                f"Output file already exists: {target}. "
                "Choose another path or use --force."
            )
        original = target.read_bytes() if target.exists() else None
        file = export(self.path, target, mode, snapshot)
        return replace(file, original=original)

    def merge(self, sources: list[Path]) -> CatalogMerge:
        """Reject configured inputs outside the primary domain or lookup."""
        check_exchange_target(self.path)
        policy = self._policy()
        snapshot = self._read(policy)
        if self.project is not None:
            for source in sources:
                policy.check_source(self.project, source)
        return merge_catalogs(self.path, sources, policy.lookup, snapshot)

    def _policy(self) -> _ExchangePolicy:
        if self.snapshot is not None:
            return _ExchangePolicy(self.snapshot.policy, self.snapshot.domain)
        return _ExchangePolicy.resolve(self.project, self.path, self.lookup)

    def _read(self, policy: _ExchangePolicy) -> Snapshot | None:
        if self.snapshot is not None:
            return self.snapshot
        if self.project is None or policy.domain is None:
            return None
        if self.path.suffix not in (".ts", ".xlf", ".xliff"):
            return None
        reader = CatalogReader(self.project, Analysis(), "merge", None)
        return reader.exchange_snapshot(
            self.path, policy.lookup, policy.domain
        )


@dataclass(frozen=True)
class BatchExchange:
    """Match selected primary catalogs by domain, lookup and locale.

    Prepare the entire selection before exposing any writable result.
    """

    project: ProjectContext
    folder: Path
    domains: list[str] | None
    languages: list[str] | None

    def convert(self, suffix: str, *, force: bool) -> PreparedExchange:
        """Export selected catalogs without overwriting project catalogs."""
        files = []
        for primary, base in self._catalogs("stats"):
            target = base.with_suffix(f".{suffix}")
            if configured_mode(self.project, target, None)[1] is not None:
                raise ValueError(
                    f"Exchange output overlaps a project catalog: {target}"
                )
            files.append(primary.convert(target, force=force))
        return PreparedExchange(files)

    def merge(self) -> PreparedExchange:
        """Accept one incoming file per primary and report missing inputs."""
        files = []
        missing = []
        for primary, base in self._catalogs("merge"):
            found = self._incoming(base)
            if found:
                files.append(primary.merge(found))
            else:
                missing.append(primary.path.relative_to(self.project.root))
        return PreparedExchange(files, tuple(missing))

    def _base(self, snapshot: Snapshot) -> Path:
        domain = snapshot.domain or "@default"
        directory = self.folder / domain / snapshot.directory
        if directory.resolve() != directory:
            raise ValueError(f"Unsafe exchange directory: {directory}")
        language = locale(snapshot.catalog.language)
        if not re.fullmatch(r"[a-z0-9_]+", language):
            raise ValueError(f"Invalid catalog language: {language}")
        return directory / language

    def _catalogs(
        self, action: CatalogAction
    ) -> Iterator[tuple[ExchangeCatalog, Path]]:
        result = analyze(
            self.project,
            catalog_action=action,
            domain=self.domains,
            language=self.languages,
        )
        if not result.complete:
            raise ValueError(result.errors())
        for path, snapshot in result.catalogs.snapshots.items():
            primary = ExchangeCatalog(
                self.project.root / path, self.project, snapshot=snapshot
            )
            yield primary, self._base(snapshot)

    @staticmethod
    def _incoming(base: Path) -> list[Path]:
        found = [
            path
            for ext in (".po", ".ts", ".xlf", ".xliff")
            if (path := base.with_suffix(ext)).is_file()
        ]
        if len(found) > 1:
            raise ValueError(
                f"Ambiguous translations for {base.name} in {base.parent}"
            )
        return found


def check_exchange_target(target: Path) -> None:
    if target.resolve() != target or target.is_symlink():
        raise ValueError(f"Unsafe output path: {target}")
