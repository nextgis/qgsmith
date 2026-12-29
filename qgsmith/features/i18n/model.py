# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

if TYPE_CHECKING:
    from .catalogs.editor import SourceMetadata
    from .catalogs.reader import Snapshot
    from .checks.quality import CatalogQuality


@dataclass(frozen=True)
class TextKey:
    context: str
    source: str
    disambiguation: str | None = None

    def can_transfer_to(self, new: "TextKey") -> bool:
        """Suggest exact moves or bounded fuzzy matches in one context."""
        if self.disambiguation != new.disambiguation:
            return False
        if self.source == new.source:
            return True
        if (
            self.context != new.context
            or max(len(self.source), len(new.source)) > 1024
        ):
            return False
        return SequenceMatcher(None, self.source, new.source).ratio() >= 0.75

    def __str__(self) -> str:
        qualifier = f" [{self.disambiguation}]" if self.disambiguation else ""
        return f"{self.context}: {self.source}{qualifier}"


@dataclass(frozen=True)
class IdKey:
    id: str

    def __str__(self) -> str:
        return self.id


Key = TextKey | IdKey


@dataclass(frozen=True)
class Location:
    path: str
    line: int | None = None
    column: int | None = None


@dataclass
class Message:
    """Represent a source definition with its occurrences and annotations."""

    context: str
    source: str | None
    disambiguation: str | None = None
    numerus: bool = False
    id: str | None = None
    locations: list[Location] = field(default_factory=list)
    extra_comments: list[str] = field(default_factory=list)
    annotations: list[str] = field(default_factory=list)
    domain: str = ""
    label: str | None = None

    @property
    def key(self) -> Key:
        if self.id is not None:
            return IdKey(self.id)
        return TextKey(
            self.context, self.source or "", self.disambiguation or None
        )


@dataclass(frozen=True)
class Diagnostic:
    """Describe a single finding with optional related source positions."""

    code: str
    level: str
    location: Location
    reason: str
    fix: str
    related: tuple[Location, ...] = ()

    def __str__(self) -> str:
        return (
            f"{self.location.path}:{self.location.line or '-'}: {self.code}: "
            f"{self.reason} {self.fix}"
        )


@dataclass
class CatalogPlan:
    """Classify keys and suggest transfers without applying translations."""

    changes: dict[str, list[Key]] = field(
        default_factory=lambda: {
            kind: []
            for kind in (
                "added",
                "unchanged",
                "restored",
                "changed",
                "vanished",
            )
        }
    )
    transfers: list[tuple[Key, Key]] = field(default_factory=list)
    refresh: list[Key] = field(default_factory=list)

    def suggest_transfers(self) -> None:
        self.transfers = [
            (old, new)
            for new in self.changes["added"]
            if isinstance(new, TextKey)
            for old in self.changes["vanished"]
            if isinstance(old, TextKey) and old.can_transfer_to(new)
        ]

    def pruning(self, removed: set[Key]) -> "CatalogPlan":
        changes = {
            **self.changes,
            "vanished": [],
            "removed": sorted(removed, key=repr),
        }
        return CatalogPlan(changes, self.transfers, self.refresh)

    def stale(self) -> bool:
        return bool(
            self.refresh
            or any(
                keys
                for kind, keys in self.changes.items()
                if kind != "unchanged"
            )
        )


@dataclass
class _ReviewedCatalog:
    """Keep the available results for one path, including partial reads."""

    snapshot: "Snapshot"
    plan: CatalogPlan | None = None
    counts: dict[str, int] | None = None

    def inspect(self, quality: "CatalogQuality") -> None:
        self.counts = quality.inspect(self.snapshot.catalog)

    def compare(
        self,
        analysis: "Analysis",
        path: str,
        metadata: "SourceMetadata | None",
        existing: str,
    ) -> None:
        """Keep successful refresh findings even if a later check fails."""
        self.plan = CatalogPlan()
        self.snapshot.compare(analysis, path, self.plan)
        if metadata is not None:
            messages = analysis.for_domain(self.snapshot.domain)
            keys = self.plan.changes["unchanged"]
            changes = metadata.refresh(
                self.snapshot.catalog, messages, keys, existing
            )
            self.plan.refresh.extend(changes)

    def pruning(self, analysis: "Analysis") -> "_ReviewedCatalog":
        if self.plan is None:
            return self
        active = analysis.for_domain(self.snapshot.domain)
        removed = self.snapshot.catalog.entries.keys() - active.keys()
        return replace(self, plan=self.plan.pruning(removed))


@dataclass
class CatalogReview:
    """Own one result per path and the first active ID owner per locale.

    Report dictionaries are projections. A snapshot remains reportable when
    validation fails; only compared catalogs participate in removal plans.
    """

    _items: dict[str, _ReviewedCatalog] = field(default_factory=dict)
    _owners: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def id_catalogs(self) -> dict[str, dict[str, str]]:
        return {lang: ids.copy() for lang, ids in self._owners.items()}

    @property
    def snapshots(self) -> dict[str, "Snapshot"]:
        return {p: c.snapshot for p, c in self._items.items()}

    @property
    def statistics(self) -> dict[str, dict[str, int]]:
        return {p: counts for p, _, counts in self.measured()}

    @property
    def catalog_domains(self) -> dict[str, str]:
        return {path: c.snapshot.domain for path, c in self._items.items()}

    @property
    def plans(self) -> dict[str, dict[str, list[Key]]]:
        return {path: p.changes for path, _, p in self.compared()}

    @property
    def transfers(self) -> dict[str, list[tuple[Key, Key]]]:
        return {path: p.transfers for path, _, p in self.compared()}

    @property
    def refresh(self) -> dict[str, list[Key]]:
        return {path: p.refresh for path, _, p in self.compared()}

    def record(
        self,
        path: str,
        snapshot: "Snapshot",
        quality: "CatalogQuality | None" = None,
    ) -> _ReviewedCatalog:
        """Retain a snapshot even if its requested quality check fails."""
        item = _ReviewedCatalog(snapshot)
        self._items[path] = item
        if quality is not None:
            item.inspect(quality)
        return item

    def planned(self) -> Iterator[tuple[str, "Snapshot", CatalogPlan]]:
        """Require a nonempty, fully compared selection before rendering."""
        if not self._items or any(
            c.plan is None for c in self._items.values()
        ):
            raise ValueError(
                "Expected configured catalogs and a complete plan"
            )
        return self.compared()

    def compared(self) -> Iterator[tuple[str, "Snapshot", CatalogPlan]]:
        """Yield available plans in discovery order, even after errors."""
        return (
            (path, item.snapshot, item.plan)
            for path, item in self._items.items()
            if item.plan is not None
        )

    def measured(self) -> Iterator[tuple[str, "Snapshot", dict[str, int]]]:
        for path, item in self._items.items():
            if item.counts is not None:
                yield path, item.snapshot, item.counts

    def claim_ids(
        self, path: str, snapshot: "Snapshot"
    ) -> list[tuple[str, str]]:
        """Register active IDs and return conflicts with their first owner."""
        conflicts = []
        catalog = snapshot.catalog
        if snapshot.accepts_ids:
            language = catalog.language.replace("-", "_").lower()
            owners = self._owners.setdefault(language, {})
            for identifier in catalog.active_ids():
                previous = owners.setdefault(identifier, path)
                if previous != path:
                    conflicts.append((identifier, previous))
        return conflicts

    def pruning(self, analysis: "Analysis") -> "CatalogReview":
        return replace(
            self,
            _items={p: c.pruning(analysis) for p, c in self._items.items()},
            _owners=self.id_catalogs,
        )

    def plan(self, path: str) -> CatalogPlan:
        plan = self._items[path].plan
        if plan is None:
            raise KeyError(path)
        return plan

    def stale_paths(self) -> Iterator[str]:
        for path, snapshot, plan in self.compared():
            if snapshot.language_changed or plan.stale():
                yield path


@dataclass
class Analysis:
    """Collect domain messages and deduplicated diagnostics for one run."""

    catalogs: CatalogReview = field(default_factory=CatalogReview)
    messages: dict[Key, Message] = field(default_factory=dict)
    domains: dict[str, dict[Key, Message]] = field(default_factory=dict)
    source_domains: dict[str, str] = field(default_factory=dict)
    forms: set[str] = field(default_factory=set)
    inputs: set[Path] = field(default_factory=set)
    id_owners: dict[str, str] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    source_language: str = "en"
    locations: str | None = None
    metadata_context: str | None = None
    _hint_blocks: set[tuple[str, Key, tuple[str, ...]]] = field(
        default_factory=set, init=False, repr=False, compare=False
    )

    @property
    def complete(self) -> bool:
        return not any(d.level == "error" for d in self.diagnostics)

    def errors(self) -> str:
        return "\n".join(
            str(d) for d in self.diagnostics if d.level == "error"
        )

    def compare_catalog(
        self,
        path: str,
        snapshot: "Snapshot",
        *,
        metadata: "SourceMetadata | None" = None,
        existing: str = "absolute",
        quality: "CatalogQuality | None" = None,
    ) -> None:
        """Keep the snapshot and partial plan if a later check fails."""
        item = self.catalogs.record(path, snapshot)
        for identifier, previous in self.catalogs.claim_ids(path, snapshot):
            self.issue(
                "I18N004",
                Location(path),
                f"Duplicate ID {identifier} in {previous} and {path}",
                "Use unique IDs across catalogs for a language.",
                related=(Location(previous),),
            )
        item.compare(self, path, metadata, existing)
        if quality is not None:
            item.inspect(quality)

    def check_current(self) -> None:
        """Report stale catalogs, including metadata-only edits."""
        for path in self.catalogs.stale_paths():
            self.issue(
                "I18N012",
                Location(path),
                "Catalog is out of date",
                "Review qgsmith i18n update --dry-run.",
            )

    def failure(self, path: str, error: Exception) -> None:
        """Normalize parser offsets to one-based diagnostic columns."""
        line = column = None
        if isinstance(error, SyntaxError):
            line, column = error.lineno, error.offset
        if isinstance(error, ParseError):
            line, offset = error.position
            column = offset + 1
        self.issue(
            "I18N005",
            Location(path, line, column),
            str(error),
            "Check the file, encoding and interpreter version.",
        )

    def issue(
        self,
        code: str,
        location: Location,
        reason: str,
        fix: str,
        *,
        warning: bool = False,
        related: tuple[Location, ...] = (),
    ) -> None:
        item = Diagnostic(
            code,
            "warning" if warning else "error",
            location,
            reason,
            fix,
            related,
        )
        if item not in self.diagnostics:
            self.diagnostics.append(item)

    def add(self, message: Message, location: Location) -> None:
        if (
            message.context == self.metadata_context
            and location.path != "pyproject.toml"
        ):
            self.issue(
                "I18N004",
                location,
                "Reserved plugin metadata context",
                "Use a distinct context for the user interface.",
            )
            return
        if self.domains and location.path not in self.source_domains:
            self.issue(
                "I18N004",
                location,
                "Translation outside configured domains",
                "Assign its source file to one domain or exclude it.",
            )
            return
        if message.id is not None and not message.id.strip():
            self.issue(
                "I18N003",
                location,
                "Empty translation ID",
                "Supply a non-empty ID.",
            )
            return
        message.domain = self.source_domains.get(location.path, "")
        if (
            message.id
            and self.id_owners.setdefault(message.id, message.domain)
            != message.domain
        ):
            self.issue(
                "I18N004",
                location,
                f"ID shared across domains: {message.id}",
                "Use a distinct project and domain prefix.",
            )
        current = self.for_domain(message.domain).setdefault(
            message.key, message
        )
        if current.numerus != message.numerus or (
            current.source
            and message.source
            and current.source != message.source
        ):
            self.issue(
                "I18N004",
                location,
                f"Incompatible definitions of {message.key}",
                "Use distinct keys or consistent forms.",
                related=tuple(current.locations),
            )
        current.source = current.source or message.source
        if message.label and not message.id:
            self.issue(
                "I18N014",
                location,
                "Label on text translation",
                "Use labels only with IDs.",
                warning=True,
            )
            message.label = None
        if current.label and message.label and current.label != message.label:
            self.issue(
                "I18N014",
                location,
                f"Conflicting labels for {message.id}: "
                f"{current.label}, {message.label}",
                "Choose one label per ID.",
                related=tuple(current.locations),
            )
        current.label = current.label or message.label
        if location not in current.locations:
            current.locations.append(location)
        if message.extra_comments:
            block = (
                message.domain,
                message.key,
                tuple(message.extra_comments),
            )
            if block not in self._hint_blocks:
                self._hint_blocks.add(block)
                if current is not message:
                    current.extra_comments.extend(message.extra_comments)
        if current is not message:
            current.annotations.extend(
                note
                for note in message.annotations
                if note not in current.annotations
            )

    def for_domain(self, domain: str) -> dict[Key, Message]:
        return self.domains[domain] if domain else self.messages

    def all_messages(self) -> list[Message]:
        return [
            messages[k]
            for messages in [self.messages, *self.domains.values()]
            for k in sorted(messages, key=repr)
        ]

    def finish(self) -> None:
        for message in self.all_messages():
            self._check_technical_id(message)
            if message.id and not message.source:
                self.issue(
                    "I18N003",
                    message.locations[0],
                    f"Missing source for {message.id}",
                    "Provide the original in a matching Designer ID string "
                    "or a #% source annotation.",
                )

    def _check_technical_id(self, message: Message) -> None:
        if message.id:
            return
        for note in message.annotations:
            identifier = note[2:].strip()
            if note.startswith("#=") and identifier in self.id_owners:
                self.issue(
                    "I18N004",
                    message.locations[0],
                    f"Ambiguous text/ID lookup: {identifier}",
                    "Choose a different technical ID.",
                )
