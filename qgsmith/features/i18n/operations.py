"""Project and standalone catalog operations used by the CLI."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from qgsmith.features.build_cmd.publication import BuildPublication
from qgsmith.features.forms.compiler import compile_forms
from qgsmith.project.context import ProjectContext
from qgsmith.project.paths import reject_python_cache

from ._catalogs import Lookup, Snapshot
from ._editor import empty_catalog
from ._exchange import export
from ._inputs import safe
from ._merge import merge_catalogs
from ._project import (
    CatalogAction,
    CatalogReader,
    analyze,
    matches_new_catalog,
)
from .compiler import Artifact, Delivery, bundle, compile_project
from .config import locale, project_config
from .model import Analysis, Location
from .storage import CatalogWrites, CommitError, Replacement, commit_files


@dataclass(frozen=True)
class StagedDelivery:
    """Keep the output directory and compilation selection consistent.

    Check every output before creating directories. Only flat projects may
    stage below the source root, and only under their build directory.
    """

    project: ProjectContext
    output: Path | None
    domains: list[str] | None
    languages: list[str] | None

    def compile(self, tool: str) -> tuple[Path, list[Artifact]]:
        """Publish the manifest and verified QMs with per-file atomicity."""
        destination = self._destination()
        artifacts = compile_project(
            self.project, tool, domain=self.domains, language=self.languages
        )
        build = self.project.output_directory("build", "build")
        package = build / self.project.package_name
        if destination == package:
            publication = BuildPublication(self.project, build)
            prefix = destination.relative_to(build)
        else:
            publication = BuildPublication(
                self.project, destination, standalone=True
            )
            prefix = Path()
        files = bundle(artifacts)
        for name in files:
            self._check_file(destination, name)
        with publication.locked():
            publication.publish(
                {prefix / name: data for name, data in files.items()}
            )
        return destination.relative_to(self.project.root), artifacts

    def _destination(self) -> Path:
        root = self.project.root
        build = self.project.output_directory("build", "build")
        path = (
            self.output or build.relative_to(root) / self.project.package_name
        )
        if self.domains or self.languages:
            if any(
                not re.fullmatch(r"[A-Za-z0-9_-]+", name)
                for name in self.domains or []
            ):
                raise ValueError("Invalid domain")
            path = (
                path
                / "selections"
                / ("+".join(sorted(set(self.domains or []))) or "@all")
                / ("+".join(sorted(set(self.languages or []))) or "@all")
            )
        destination = self.project.root / path
        reject_python_cache(destination)
        safe(self.project.root, destination)
        if path.is_absolute() or destination.resolve() != destination:
            raise ValueError("Choose a project-relative staging directory")
        return destination

    def _check_file(self, destination: Path, name: Path) -> None:
        path = destination / name
        root = self.project.root
        source = self.project.source_root
        reject_python_cache(path)
        safe(root, path)
        if path.resolve() != path or not path.is_relative_to(destination):
            raise ValueError(f"Unsafe output path: {path}")
        build = self.project.output_directory("build", "build")
        flat_build = source == root and path.is_relative_to(
            build / self.project.name
        )
        if path.is_relative_to(source) and not flat_build:
            raise ValueError(
                f"Choose a staging directory outside plugin sources: {path}"
            )


@dataclass(frozen=True)
class PreparedExchange:
    """Keep validated outputs and unmatched project paths for CLI reporting."""

    files: list[Replacement]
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

    def merge(self, sources: list[Path]) -> Replacement:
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


def configured_mode(
    project: ProjectContext, path: Path, lookup: str | None
) -> tuple[Lookup, str | None]:
    matches = {
        (mode, name)
        for name, settings in project_config(project).domains.items()
        for pattern, mode in settings.patterns
        if matches_new_catalog(project.root, path, pattern)
    }
    if len(matches) > 1 or (
        matches and lookup and next(iter(matches))[0].value != lookup
    ):
        raise ValueError(f"Conflicting domain or lookup mode: {path.name}")
    return next(
        iter(matches), (Lookup(lookup) if lookup else Lookup.AUTO, None)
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
    name = safe(project.root, target)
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


def check_exchange_target(target: Path) -> None:
    if target.resolve() != target or target.is_symlink():
        raise ValueError(f"Unsafe output path: {target}")


def analyze_command(
    project: ProjectContext,
    command: str,
    domain: list[str] | None,
    language: list[str] | None,
    *,
    strict: bool,
    release: bool,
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
    if release and result.complete:
        try:
            Delivery.prepare(result).compile(project, release=True)
            compile_forms(project, result.forms)
        except (ValueError, OSError, SyntaxError) as error:
            result.issue(
                "I18N013",
                Location("pyproject.toml"),
                str(error),
                "Check release coverage, original ID texts and Qt tools.",
            )
    return result
