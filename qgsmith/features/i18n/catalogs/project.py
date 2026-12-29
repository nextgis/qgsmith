# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Collection, Iterator
from fnmatch import fnmatch
from functools import cached_property
from itertools import product
from pathlib import Path
from typing import Literal

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import contained_path
from qgsmith.infrastructure.filesystem.atomic import Replacement

from .._inputs import INPUT_ERRORS
from ..checks.quality import CatalogQuality
from ..config import (
    Configuration,
    Domain,
    filename,
    locale,
    project_config,
    validate_source_language,
)
from ..extraction.sources import SourceIndex
from ..model import Analysis, IdKey, Location, TextKey
from .editor import SourceMetadata, empty_catalog
from .locations import TsLocations
from .reader import Lookup, Snapshot, read_catalog, ts_entry
from .storage import PrimaryCatalogs

CatalogAction = Literal["extract", "compare", "stats", "merge", "update"]


class CatalogReader:
    """Read one selection, retaining unselected modes for locale fallback.

    Resolve Python sources lazily for ID-bearing TS files in stats and merge.
    A file error is reported locally; conflicting project settings abort the
    selection.
    """

    @cached_property
    def sources(self) -> Analysis:
        if self.action in ("compare", "update", "add"):
            return self.result
        return analyze(self.project)

    def __init__(
        self,
        project: ProjectContext,
        result: Analysis,
        action: CatalogAction | Literal["add"],
        languages: list[str] | None,
        *,
        config: Configuration | None = None,
    ):
        self.project = project
        self.result = result
        self.action = action
        self.config = config if config is not None else project_config(project)
        self.languages = set(map(locale, languages or []))
        self.seen: dict[str, tuple[str, Lookup]] = {}
        self.primary = PrimaryCatalogs()
        self.available: set[tuple[str, str, Lookup]] = set()

    def load(
        self, file: Path, policy: Lookup, domain: str, settings: Domain
    ) -> Snapshot:
        self.result.inputs.add(file)
        data = file.read_bytes()
        catalog = read_catalog(
            data, policy, resolve_ids=lambda: self.sources.id_owners.keys()
        )
        if catalog.root.tag == "TS" and catalog.language:
            path = file.relative_to(self.project.root)
            catalog.language = settings.declared_locale(path, catalog.language)
        return Snapshot(data, catalog, policy, domain)

    def exchange_snapshot(
        self, file: Path, policy: Lookup, domain: str
    ) -> Snapshot:
        settings = self.config.domains[domain]
        self._read_file(file, domain, policy, [], settings)
        if not self.result.complete:
            raise ValueError(self.result.errors())

        snapshot = self.result.catalogs.snapshots[
            contained_path(self.project.root, file)
        ]
        if policy is Lookup.ID and snapshot.catalog.root.tag == "TS":
            self.languages = {locale(snapshot.catalog.language)}
            self._read_companions(domain, settings)

        if not self.result.complete:
            raise ValueError(self.result.errors())
        self.validate(self.result.catalogs.snapshots.values())
        return snapshot

    def guards(self, name: str, candidate: Snapshot) -> list[Replacement]:
        """Guard all existing primaries against changes during an addition."""
        domains = self.config.domains
        owners = self._owners(name, candidate, domains)
        existing = []
        guards = []
        for file, (domain, policy) in owners.items():
            path = self._path(file)
            settings = domains[domain]
            snapshot = self.load(file, policy, domain, settings)
            self._languages(snapshot, settings, Path(path))
            existing.append(snapshot)
            data = snapshot.data
            assert data is not None
            self.primary.add(path, snapshot)
            guards.append(Replacement(file, data, data))
        self.validate(existing)
        self.primary.add(name, candidate)
        return guards

    def validate(self, snapshots: Collection[Snapshot]) -> None:
        if not any(
            s.catalog.root.tag == "TS"
            and s.catalog.root.find("context/message[@id]") is not None
            for s in snapshots
        ):
            return
        if not self.sources.complete and self.action in ("stats", "merge"):
            raise ValueError(
                "Cannot resolve TS identifiers: " + self.sources.errors()
            )
        _LookupValidation(self.sources).check(snapshots)

    def read(
        self,
        domains: dict[str, Domain],
        requested: list[str] | None,
    ) -> None:
        excluded = [
            pattern
            for name, config in domains.items()
            if requested and name not in requested
            for pattern, _ in config.patterns
        ]
        for domain, settings in domains.items():
            if requested and domain not in requested:
                continue
            if domain:
                self.result.domains.setdefault(domain, {})
            empty = self._read_domain(domain, settings, excluded)
            created = self._declared(domain, settings, domains)
            for pattern in empty:
                matched = any(matches_new_catalog(p, pattern) for p in created)
                if not matched:
                    self._empty_pattern(pattern)
        self.validate(self.result.catalogs.snapshots.values())
        if self.action in ("compare", "update"):
            self._check_coverage(domains, requested)
        if self.languages and self.result.complete:
            missing = self.languages - {
                locale(s.catalog.language)
                for s in self.result.catalogs.snapshots.values()
            }
            if missing:
                raise ValueError(
                    f"No catalog for language: {', '.join(sorted(missing))}"
                )

    def create(
        self,
        domain: str,
        settings: Domain,
        language: str,
        policy: Lookup,
        domains: dict[str, Domain],
    ) -> Path:
        candidates = {
            path
            for pattern, mode in settings.catalogs
            if mode == policy and (path := filename(pattern, language))
        }
        if len(candidates) != 1:
            raise ValueError(
                f"Expected one catalog template for {language} in {domain}"
            )
        relative = candidates.pop()
        target = self.project.root / relative
        path = contained_path(self.project.root, target)
        if (
            target.resolve() != target
            or not target.is_relative_to(self.project.source_root)
            or self.project.is_in_build_output(target)
            or target.exists()
            or path in self.seen
        ):
            raise ValueError(f"Unsafe or conflicting catalog target: {path}")
        for pattern, owner in self._patterns(domains):
            if owner != (domain, policy) and matches_new_catalog(
                relative, pattern
            ):
                raise ValueError(f"Conflicting catalog settings: {path}")
        self.seen[path] = (domain, policy)
        xliff = relative.suffix != ".ts"
        catalog = empty_catalog(language, self.result.source_language, xliff)
        snapshot = Snapshot(
            None,
            catalog,
            policy,
            domain,
            "absolute" if xliff else self.result.locations or "absolute",
        )
        self.primary.add(path, snapshot)
        self._record_modes(snapshot)
        self._compare_snapshot(path, snapshot, "absolute")
        return relative

    def _read_companions(self, domain: str, settings: Domain) -> None:
        for pattern, mode in settings.patterns:
            if mode is not Lookup.TEXT:
                continue
            for file in self._catalog_files(pattern):
                self._read_file(file, domain, mode, [], settings)

    def _owners(
        self, name: str, candidate: Snapshot, domains: dict[str, Domain]
    ) -> dict[Path, tuple[str, Lookup]]:
        owners: dict[Path, tuple[str, Lookup]] = {}
        for file, owner in self._claims(domains, name, candidate):
            if owners.setdefault(file, owner) != owner:
                raise ValueError(f"Conflicting catalog settings: {file}")
        return owners

    def _claims(
        self, domains: dict[str, Domain], name: str, candidate: Snapshot
    ) -> Iterator[tuple[Path, tuple[str, Lookup]]]:
        requested = (candidate.domain, candidate.policy)

        for pattern, owner in self._patterns(domains):
            matches = matches_new_catalog(Path(name), pattern)
            if matches and owner != requested:
                raise ValueError(f"Conflicting domain or lookup mode: {name}")

            for file in self._catalog_files(pattern):
                yield file, owner

    @staticmethod
    def _patterns(
        domains: dict[str, Domain],
    ) -> Iterator[tuple[str, tuple[str, Lookup]]]:
        for domain, settings in domains.items():
            for pattern, mode in settings.patterns:
                yield pattern, (domain, mode)

    def _path(self, file: Path) -> str:
        path = contained_path(self.project.root, file)
        source = self.project.source_root.resolve()
        if not file.resolve().is_relative_to(source):
            raise ValueError(f"Catalog outside plugin: {path}")
        return path

    def _check_coverage(
        self, domains: dict[str, Domain], selected: list[str] | None
    ) -> None:
        for domain in selected or domains:
            required = {Lookup.of(k) for k in self.result.for_domain(domain)}
            languages = self.primary.languages(domain)
            if not languages and not self.languages:
                languages.add("@none")
            self._check_languages(domain, languages, required)

    def _check_languages(
        self, domain: str, languages: set[str], required: set[Lookup]
    ) -> None:
        for language, mode in product(languages, required):
            if not self._covered(domain, language, mode):
                self._uncovered(domain, language, mode)

    def _covered(self, domain: str, language: str, mode: Lookup) -> bool:
        while language:
            if (domain, language, mode) in self.available:
                return True
            language = language.rpartition("_")[0]
        return False

    def _uncovered(self, domain: str, language: str, mode: Lookup) -> None:
        self.result.issue(
            "I18N016",
            Location("pyproject.toml"),
            f"No configured catalogs for {mode.value} lookup "
            f"in {domain or '@default'} / {language}",
            "Use automatic TS lookup or configure a separate catalog.",
        )

    def _read_domain(
        self, domain: str, settings: Domain, excluded: list[str]
    ) -> list[str]:
        empty = []
        patterns = settings.patterns
        for pattern, policy in patterns:
            files = self._catalog_files(pattern)
            if not files:
                if self.action == "update":
                    empty.append(pattern)
                else:
                    self._empty_pattern(pattern)
            for file in files:
                self._read_file(file, domain, policy, excluded, settings)
        # A wholly empty domain can be outside an explicit language selection.
        if (
            len(empty) == len(patterns)
            and settings.languages
            and self.languages
            and self.languages.isdisjoint(map(locale, settings.languages))
        ):
            return []
        return empty

    def _empty_pattern(self, pattern: str) -> None:
        self.result.issue(
            "I18N005",
            Location("pyproject.toml"),
            f"No catalog matches {pattern}",
            "Check the pattern or run qgsmith i18n add LANGUAGE.",
        )

    def _catalog_files(self, pattern: str) -> list[Path]:
        return sorted(
            path
            for path in self.project.root.glob(pattern)
            if not self.project.is_in_build_output(path)
        )

    def _declared(
        self, domain: str, settings: Domain, domains: dict[str, Domain]
    ) -> list[Path]:
        if settings.languages and not settings.catalogs:
            raise ValueError(f"No catalog patterns for {domain}")
        modes = dict.fromkeys(policy for _, policy in settings.catalogs)
        created = []
        for language in settings.languages:
            if self.languages and locale(language) not in self.languages:
                continue
            for mode in modes:
                if self.primary.covers(domain, language, mode):
                    continue
                if self.action != "update":
                    reason = f"Missing declared language {language}"
                    raise ValueError(reason + "; run i18n update")
                file = self.create(domain, settings, language, mode, domains)
                created.append(file)
        return created

    def _record_modes(self, snapshot: Snapshot) -> None:
        for mode in snapshot.modes:
            self.available.add(
                (snapshot.domain, locale(snapshot.catalog.language), mode)
            )

    def _read_file(
        self,
        file: Path,
        domain: str,
        policy: Lookup,
        excluded: list[str],
        settings: Domain,
    ) -> None:
        project, result = self.project, self.result
        if any(
            matches_new_catalog(file.relative_to(project.root), pattern)
            for pattern in excluded
        ):
            raise ValueError(f"Conflicting domains for {file}")
        path = self._path(file)
        if path in self.seen:
            if self.seen[path] != (domain, policy):
                raise ValueError(
                    f"Conflicting domains or lookup modes: {path}"
                )
            return
        self.seen[path] = (domain, policy)
        try:
            snapshot = self.load(file, policy, domain, settings)
            self._languages(snapshot, settings, Path(path))
            self._record_modes(snapshot)
            language = locale(snapshot.catalog.language)
            if not self.languages or language in self.languages:
                self._review(path, snapshot)
        except INPUT_ERRORS as error:
            result.failure(path, error)

    def _languages(
        self, snapshot: Snapshot, settings: Domain, path: Path
    ) -> None:
        catalog = snapshot.catalog
        if self.action in ("compare", "update"):
            if not catalog.language:
                catalog.language = settings.infer_language(path)
            snapshot.fill_languages(self.config.language)
        if catalog.source_language:
            snapshot.effective_source_language = self._source_locale(
                catalog.source_language,
                linguist_ts=(
                    catalog.root.tag == "TS" and bool(settings.languages)
                ),
            )

    def _source_locale(self, actual: str, *, linguist_ts: bool) -> str:
        """Use explicit config for fallback without rewriting XML spelling."""
        validate_source_language(actual)
        configured = self.config.language
        base = locale(configured)
        normalized = locale(actual)
        # Linguist can append a territory when saving a neutral locale.
        parent, _, territory = normalized.rpartition("_")
        expanded = parent == base and (
            len(territory) == 2 or territory.isdigit()
        )
        if self.config.explicit_source_language:
            if normalized != base and not expanded:
                raise ValueError(
                    f"Catalog source language {actual!r} conflicts with "
                    f"configured source-language {configured!r}"
                )
            return configured
        return configured if linguist_ts and expanded else actual

    def _review(self, path: str, snapshot: Snapshot) -> None:
        root = snapshot.catalog.root
        existing = "absolute"
        if self.action in ("compare", "update"):
            existing = TsLocations(root).expand()
        if root.tag == "TS":
            snapshot.locations = self.result.locations or existing
        try:
            self.primary.add(path, snapshot)
        except ValueError:
            self.result.catalogs.record(path, snapshot)
            raise
        if self.action in ("stats", "merge"):
            quality = (
                CatalogQuality(self.result, path)
                if self.action == "stats"
                else None
            )
            self.result.catalogs.record(path, snapshot, quality)
            return
        self._compare_snapshot(path, snapshot, existing)

    def _compare_snapshot(
        self, path: str, snapshot: Snapshot, existing: str
    ) -> None:
        result = self.result
        result.compare_catalog(
            path,
            snapshot,
            metadata=SourceMetadata(path, snapshot.locations),
            existing=existing,
            quality=CatalogQuality(result, path),
        )
        if not snapshot.accepts_ids or snapshot.catalog.root.tag != "TS":
            return
        plan = result.catalogs.plan(path)
        messages = result.for_domain(snapshot.domain)
        affected = list(plan.refresh)
        for kind in ("added", "changed", "restored"):
            affected.extend(plan.changes[kind])
        for key in (k for k in affected if isinstance(k, IdKey)):
            entry = snapshot.catalog.entries.get(key)
            change = SourceMetadata.label_change(entry, messages[key].label)
            if change:
                result.issue(
                    "I18N017",
                    Location(path),
                    f"{key}: {change}",
                    "Review the label in the update preview.",
                    warning=True,
                )


def analyze(
    project: ProjectContext,
    *,
    domain: list[str] | None = None,
    language: list[str] | None = None,
    catalog_action: CatalogAction = "extract",
    locations: str | None = None,
    output: Path | None = None,
) -> Analysis:
    result = Analysis()
    try:
        config = project_config(project)
        result.source_language = config.language
        result.locations = locations or config.locations
        config.validate_selection(domain)
        if catalog_action in ("extract", "compare", "update"):
            SourceIndex(project, config, output=output).extract(result, domain)
        if catalog_action != "extract":
            reader = CatalogReader(
                project, result, catalog_action, language, config=config
            )
            reader.read(config.domains, domain)
    except INPUT_ERRORS as error:
        result.failure("pyproject.toml", error)
    return result


def matches_new_catalog(relative: Path, pattern: str) -> bool:
    """Match a project-relative file as a rooted glob would on disk."""
    parts = relative.parts
    segments = Path(pattern).parts
    if not segments or segments[-1] == "**" or pattern.endswith("/"):
        return False
    positions = {0}
    for segment in segments:
        if not positions:
            return False
        if segment == "**":
            positions = set(range(min(positions), len(parts) + 1))
        else:
            positions = {
                index + 1
                for index in positions
                if index < len(parts) and fnmatch(parts[index], segment)
            }
    return len(parts) in positions


def configured_mode(
    project: ProjectContext, path: Path, lookup: str | None
) -> tuple[Lookup, str | None]:
    default = Lookup(lookup) if lookup else Lookup.AUTO
    if not path.is_relative_to(project.root):
        return default, None
    relative = path.relative_to(project.root)
    matches = {
        (mode, name)
        for name, settings in project_config(project).domains.items()
        for pattern, mode in settings.patterns
        if matches_new_catalog(relative, pattern)
    }
    if len(matches) > 1 or (
        matches and lookup and next(iter(matches))[0].value != lookup
    ):
        raise ValueError(f"Conflicting domain or lookup mode: {path.name}")
    return next(iter(matches), (default, None))


class _LookupValidation:
    """Resolve ambiguous TS IDs against sources and companion text catalogs."""

    def __init__(self, sources: Analysis):
        self.sources = sources

    def check(self, snapshots: Collection[Snapshot]) -> None:
        text_keys = {
            (s.domain, locale(s.catalog.language)): {
                key
                for key, entry in s.catalog.entries.items()
                if isinstance(key, TextKey) and not entry.inactive
            }
            for s in snapshots
            if s.policy is Lookup.TEXT
        }
        for snapshot in snapshots:
            if snapshot.catalog.root.tag != "TS":
                continue
            slot = snapshot.domain, locale(snapshot.catalog.language)
            separate = (
                text_keys.get(slot, set())
                if snapshot.policy is Lookup.ID
                else set()
            )
            self._check(snapshot, separate)

    def _check(self, snapshot: Snapshot, separate: set[TextKey]) -> None:
        domain = snapshot.domain
        messages = self.sources.for_domain(domain).keys() - separate
        owners = self.sources.id_owners
        for context in snapshot.catalog.root.findall("context"):
            for item in context.findall("message[@id]"):
                identifier = item.get("id", "")
                if IdKey(identifier) not in snapshot.catalog.entries:
                    continue
                if ts_entry(context, item, Lookup.TEXT).key in messages:
                    raise ValueError(f"Ambiguous text/ID lookup: {identifier}")
        for key, entry in snapshot.catalog.entries.items():
            identifier = entry.element.get("id")
            if not identifier:
                continue
            if isinstance(key, TextKey):
                if identifier in owners or not key.context:
                    raise ValueError(f"Ambiguous text/ID lookup: {identifier}")
            elif owners.get(identifier, domain) != domain:
                raise ValueError(f"ID collision across domains: {identifier}")
