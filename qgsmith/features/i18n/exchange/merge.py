# SPDX-License-Identifier: GPL-2.0-or-later

"""Validate contributions to one primary catalog before writing."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from qgsmith.infrastructure.filesystem.atomic import Replacement

from ..catalogs.editor import serialize, set_status, units
from ..catalogs.reader import Catalog, Entry, Lookup, Snapshot, read_catalog
from ..catalogs.storage import XmlRewrite
from ..checks.quality import CatalogQuality
from ..config import locale
from ..model import Analysis, Key
from .conversion import convert, kind, read_exchange
from .gettext import PoDocument


@dataclass(frozen=True)
class CatalogMerge(Replacement):
    """Keep the prospective changes with the merged catalog bytes."""

    summary: tuple[tuple[str, int], ...]


def merge_target(unit: ET.Element) -> ET.Element:
    node = unit.find("target")
    if node is None:
        node = ET.Element("target")
        source = unit.find("source")
        if source is None:
            raise ValueError("Missing XLIFF source")
        unit.insert(list(unit).index(source) + 1, node)
    return node


def merge_catalogs(
    target: Path,
    sources: list[Path],
    policy: Lookup = Lookup.AUTO,
    snapshot: Snapshot | None = None,
) -> CatalogMerge:
    if not sources or kind(target) not in ("ts", "xlf"):
        raise ValueError(
            "Expected an existing TS or XLIFF target and at least one source"
        )
    return _CatalogMerge(target, policy, snapshot).prepare(sources)


@dataclass(frozen=True)
class _TranslationEdit:
    """Apply one compatible contribution to a private destination node.

    The decoded destination remains the baseline until the document is reread.
    A rejected edit may have changed the working tree; discard it on error.
    """

    old: Entry
    new: Entry
    po: bool

    def apply(self) -> None:
        old, new = self.old, self.new
        self._validate()
        self._comment()
        if old.translations == new.translations and old.status == new.status:
            return
        if any("❢" in text for text in new.translations + old.translations):
            raise ValueError(
                f"Length variants require manual review: {old.key}"
            )
        targets = self._targets()
        if len(targets) != len(new.translations) or any(map(len, targets)):
            raise ValueError(f"Incompatible forms or inline markup: {old.key}")
        for target, text in zip(targets, new.translations, strict=True):
            target.text = text
        set_status(old.element, new.status)

    def _validate(self) -> None:
        old, new = self.old, self.new
        key = old.key
        if (
            old.source != new.source
            or old.plural != new.plural
            or old.inactive
            or new.status not in ("finished", "unfinished")
        ):
            raise ValueError(f"Incompatible translation: {key}")
        if old.plural and old.plural_source != new.plural_source:
            raise ValueError(f"Incompatible msgid_plural for {key}")
        for entry in (old, new):
            if entry.element.tag != "message":
                self._validate_units(entry, incoming=entry is new)
            if entry.element.find(".//lengthvariant") is not None:
                raise ValueError(
                    f"Length variants require manual review: {key}"
                )
            if entry.element.find(".//target[@state]") is not None:
                raise ValueError(
                    f"Explicit XLIFF target state requires review: {key}"
                )

    @staticmethod
    def _validate_units(entry: Entry, *, incoming: bool) -> None:
        # Text lookup cannot distinguish an inline placeholder from its tail.
        for unit in units(entry.element):
            if any(len(source) for source in unit.findall("source")):
                raise ValueError(f"Inline XLIFF source: {entry.key}")
            if (
                incoming
                and unit.find("target") is None
                and unit.find("alt-trans/target") is not None
            ):
                raise ValueError(
                    f"Only an alternative translation: {entry.key}"
                )

    def _targets(self) -> list[ET.Element]:
        item = self.old.element
        if item.tag != "message":
            return [merge_target(unit) for unit in units(item)]
        translation = item.find("translation")
        if translation is None:
            translation = ET.SubElement(item, "translation")
        if not self.old.plural:
            return item.findall("translation")
        if len(translation) or (translation.text or "").strip():
            return item.findall("translation/numerusform")
        return [
            ET.SubElement(translation, "numerusform")
            for _ in self.new.translations
        ]

    def _comment(self) -> None:
        old, new = self.old, self.new
        incoming = new.element.findall(new.comment_selector)
        reason = f"Cannot merge per-form translator comments: {old.key}"
        if new.element.find("trans-unit/" + new.comment_selector) is not None:
            raise ValueError(reason)
        if not self.po and not incoming:
            return
        if old.element.find("trans-unit/" + old.comment_selector) is not None:
            raise ValueError(reason)
        notes = old.element.findall(old.comment_selector)
        if (
            len(notes) > 1
            or len(incoming) > 1
            or any(len(n) for n in notes + incoming)
        ):
            raise ValueError(
                f"Ambiguous or marked-up translator comment: {old.key}"
            )
        text = incoming[0].text if incoming else None
        if not text:
            if notes and notes[0].text:
                raise ValueError(
                    f"PO would remove translator comment: {old.key}"
                )
        elif notes:
            notes[0].text = text
        else:
            self._insert_note(text)

    def _insert_note(self, text: str) -> None:
        item = self.old.element
        ts = item.tag == "message"
        note = (
            ET.Element("translatorcomment")
            if ts
            else ET.Element("note", {"from": "translator"})
        )
        note.text = text
        before = item.find("translation" if ts else "trans-unit")
        index = list(item).index(before) if before is not None else len(item)
        item.insert(index, note)


@dataclass(frozen=True)
class _Contribution:
    """Bind a proposed translation to its origin for conflict reporting."""

    source: Path
    entry: Entry
    po: bool

    def should_skip(self) -> bool:
        """PO entries always participate, including empty translations."""
        if self.po:
            return False
        entry = self.entry
        if entry.inactive:
            return True
        if entry.status == "unfinished" and not any(entry.translations):
            return True
        if entry.status == "finished" and not all(entry.translations):
            raise ValueError(f"Empty finished translation: {entry.key}")
        if any(len(node) for node in entry.element.iter("target")):
            raise ValueError(f"Cannot merge inline markup: {entry.key}")
        return False

    def __str__(self) -> str:
        forms, status, comment = self.entry.contribution
        text = " | ".join(repr(form) for form in forms)
        note = f", comment: {comment!r}" if comment else ""
        return f"{self.source}: {text} ({status}{note})"

    def apply(
        self, destination: Entry, previous: "_Contribution | None"
    ) -> None:
        """Validate duplicates on a copy and apply the first offer once."""
        entry = self.entry
        key = entry.key
        if (
            entry.element.tag == destination.element.tag == "message"
            and entry.element.get("id") != destination.element.get("id")
        ):
            origin = "PO" if self.po else "TS"
            raise ValueError(f"Conflicting {origin} identifiers: {key}")
        if entry.label != destination.label and (
            entry.label is not None
            or (not self.po and entry.element.tag == "message")
        ):
            raise ValueError(f"Cannot merge different labels: {key}")
        if previous is not None:
            if previous.entry.contribution != entry.contribution:
                raise ValueError(
                    f"Conflicting translations for {key}:\n"
                    f"  {previous}\n  {self}"
                )
            destination = deepcopy(destination)
        _TranslationEdit(destination, entry, self.po).apply()


@dataclass(frozen=True)
class _AcceptedTranslation:
    """Compare a reread result with the state before its first edit."""

    offer: _Contribution
    original: tuple

    def changes(self, updated: Entry) -> Counter[str]:
        after = updated.contribution
        labels = ("translations", "statuses", "comments")
        return Counter(
            {
                label: int(self.original[i] != after[i])
                for i, label in enumerate(labels)
            }
        )


class _CatalogMerge:
    """Merge into private XML and validate the entire result before writing."""

    def __init__(
        self, target: Path, policy: Lookup, snapshot: Snapshot | None
    ):
        self.target = target
        self.policy = policy
        if snapshot is None or snapshot.data is None:
            self.original = target.read_bytes()
            self.catalog = read_catalog(self.original, policy)
        else:
            self.original = snapshot.data
            self.catalog = deepcopy(snapshot.catalog)
        self.identifiers = self.catalog.identifiers
        self.before = serialize(self.catalog.root)
        self.format = "ts" if self.catalog.root.tag == "TS" else "xlf"
        self.selected: dict[Key, _AcceptedTranslation] = {}
        self.counts: Counter[str] = Counter()
        self.po_inputs: list[PoDocument] = []

    def changes(self, updated: Catalog) -> tuple[tuple[str, int], ...]:
        counts = self.counts.copy()
        for key, accepted in self.selected.items():
            counts.update(accepted.changes(updated.entries[key]))
        return tuple(counts.items())

    def prepare(self, sources: list[Path]) -> CatalogMerge:
        """Consume all sources once; discard this merge on failure."""
        for source in sources:
            try:
                self._include(source)
            except ValueError as error:
                raise ValueError(
                    f"{source} -> {self.target}: {error}"
                ) from error
        data = serialize(self.catalog.root)
        for document in self.po_inputs:
            self._check_metadata(document, data)
        if data == self.before:
            data = self.original
        else:
            XmlRewrite(self.original, data).validate()
        result = Analysis()
        updated = read_catalog(data, self.policy, self.identifiers)
        CatalogQuality(result, str(self.target)).inspect(updated)
        if not result.complete:
            raise ValueError(f"Invalid translated fields: {result.errors()}")
        return CatalogMerge(
            self.target, self.original, data, self.changes(updated)
        )

    def _include(self, source: Path) -> None:
        if source.samefile(self.target):
            raise ValueError(f"Source is also the merge target: {source}")
        payload = source.read_bytes()
        format_name = kind(source)
        po = format_name == "po"
        if po:
            document = PoDocument(payload)
            document.check_whitespace()
            self.po_inputs.append(document)
        incoming = read_exchange(
            payload, format_name, self.policy, self.identifiers
        )
        self._check_languages(incoming, po)
        label = "PO" if po else "catalog"
        for key, entry in incoming.entries.items():
            offer = _Contribution(source, entry, po)
            if offer.should_skip():
                self.counts["skipped"] += 1
                continue
            if key not in self.catalog.entries:
                raise ValueError(f"Unknown {label} key: {key}")
            self._apply(offer)

    def _check_languages(self, incoming: Catalog, po: bool) -> None:
        catalog = self.catalog
        language = incoming.language
        source = incoming.source_language
        if catalog.root.tag == "TS":
            # Linguist expands declared locales on save.
            if language == catalog.root.get("language"):
                language = catalog.language
            if source == catalog.root.get("sourcelanguage"):
                source = catalog.source_language
        if not language or locale(language) != locale(catalog.language):
            raise ValueError(
                f"Incompatible {'PO' if po else 'catalog'} language: "
                f"expected {catalog.language}, got {language}"
            )
        if (
            source
            and catalog.source_language
            and locale(source) != locale(catalog.source_language)
        ):
            raise ValueError(
                "Incompatible PO source language"
                if po
                else "Incompatible source language"
            )

    def _apply(self, offer: _Contribution) -> None:
        key = offer.entry.key
        destination = self.catalog.entries[key]
        previous = self.selected.get(key)
        original = destination.contribution
        offer.apply(destination, previous.offer if previous else None)
        if previous is None:
            self.selected[key] = _AcceptedTranslation(offer, original)

    def _check_metadata(self, document: PoDocument, data: bytes) -> None:
        original = document.notes
        if not original:
            return
        restored = PoDocument(convert(data, self.format, "po")).notes
        for key, comments in original.items():
            if restored.get(key) != comments:
                raise ValueError(
                    f"Cannot preserve PO comments or flags: {key}"
                )
