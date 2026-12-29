# SPDX-License-Identifier: GPL-2.0-or-later

import posixpath
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from ..checks.quality import form_count
from ..model import CatalogPlan, IdKey, Key, Message
from .locations import TsLocations
from .reader import XLIFF, Catalog, Entry, Snapshot

_SOURCE_LABEL = "extra-qgsmith-source-label"


@dataclass(frozen=True)
class SourceMetadata:
    """Use identical source edits for refresh detection and publication."""

    path: str
    mode: str

    @staticmethod
    def label_change(entry: Entry | None, label: str | None) -> str | None:
        """Describe a label edit, including adoption of an existing label.

        An unmarked TS label belongs to the catalog until the source supplies
        a label. Once marked, removing the source annotation removes the label.
        """
        old = entry.label if entry is not None else None
        owned = entry is not None and _source_label(entry.element) is not None
        if label is not None and (old != label or not owned):
            if old == label:
                return f"Adopt label {label!r} from source"
            if old is None:
                return f"Set label {label!r}"
            return f"Change label {old!r} to {label!r}"
        if label is None and owned:
            return f"Remove source label {old!r}"
        return None

    def refresh(
        self,
        catalog: Catalog,
        messages: dict[Key, Message],
        keys: list[Key],
        existing: str,
    ) -> Iterator[Key]:
        """Preview edits on copies, including XLIFF file moves."""
        originals = {
            node: file.get("original")
            for file in catalog.root.findall("file")
            for node in file.iter()
        }
        for key in keys:
            item = catalog.entries[key].element
            preview = deepcopy(item)
            self.apply(preview, messages[key])
            moved = item in originals and originals[item] != primary_path(
                messages[key], self.path
            )
            location = item.find("location")
            recode = self.mode != existing and location is not None
            if moved or serialize(preview) != serialize(item) or recode:
                yield key

    def apply(self, item: ET.Element, message: Message) -> None:
        """Update source-owned nodes, rejecting lossy metadata changes."""
        ts = item.tag == "message"
        selector = "location" if ts else "context-group[@purpose='location']"
        existing = item.findall(selector)
        locations = self._locations(message, ts)
        if list(map(signature, existing)) != list(map(signature, locations)):
            replace_locations(item, existing, locations, ts)
        update_hint(item, "\n".join(message.extra_comments), ts)
        if message.id:
            self._apply_label(item, message)
        annotations(item, message)

    def _apply_label(self, item: ET.Element, message: Message) -> None:
        if item.tag != "message":
            if message.label is not None:
                raise ValueError(
                    f"Cannot preserve ID label in XLIFF: {message.id}"
                )
            return
        label = item.find("label")
        ownership = _source_label(item)
        if message.label is None:
            if ownership is not None:
                item.remove(ownership)
                if label is not None:
                    item.remove(label)
            return
        if label is None:
            label = ET.Element("label")
            index = list(item).index(child(item, "source")) + 1
            item.insert(index, label)
        label.text = message.label
        if ownership is None:
            ET.SubElement(item, _SOURCE_LABEL).text = "true"

    def _locations(self, message: Message, ts: bool) -> list[ET.Element]:
        if self.mode == "none":
            return []
        locations = []
        base = posixpath.dirname(self.path) or "."
        for location in message.locations:
            filename = posixpath.relpath(location.path, base)
            if not ts and not locations:
                filename = ""
            locations.append(make_location(ts, filename, location.line))
        return locations


@dataclass(frozen=True)
class CatalogEditor:
    """Apply one comparison to a fresh copy of the analyzed XML on each render.

    The project-relative path anchors source locations. The snapshot and
    plan remain available for another preview or write even after failure.
    """

    snapshot: Snapshot
    path: str
    plan: CatalogPlan
    messages: dict[Key, Message]

    def render(self) -> bytes:
        """Render domain messages, preserving original bytes for a no-op.

        :raises ValueError: If an edit cannot preserve catalog invariants.
        """
        catalog = deepcopy(self.snapshot.catalog)
        original = self.snapshot.data
        # Analysis may already have expanded locations or filled in languages.
        before = (
            serialize(self.snapshot.reread(original).root) if original else b""
        )
        for kind, keys in self.plan.changes.items():
            for key in keys:
                self._apply(catalog, kind, key)
        self._locations(catalog.root)
        data = serialize(catalog.root)
        if original is not None and data == before:
            return original
        self._validate(self.snapshot.reread(data))
        return data

    def _apply(self, catalog: Catalog, kind: str, key: Key) -> None:
        if kind == "removed":
            item = catalog.entries[key].element
            parent = next(node for node in catalog.root.iter() if item in node)
            parent.remove(item)
        elif kind == "vanished":
            set_status(catalog.entries[key].element, "vanished")
        else:
            # Unchanged translations still need current source metadata.
            self._edit(catalog, self.messages[key])

    def _edit(self, catalog: Catalog, message: Message) -> None:
        old = catalog.entries.get(message.key)
        if old:
            item = old.element
            if catalog.root.tag == "xliff":
                _XliffEditor(catalog.root, self.path).relocate(item, message)
            if old.status in ("vanished", "obsolete"):
                set_status(item, "unfinished")
            if isinstance(message.key, IdKey) and message.source != old.source:
                change_source(old, message.source or "")
        elif catalog.root.tag == "TS":
            item = ts_message(catalog.root, message)
        else:
            item = _XliffEditor(catalog.root, self.path).add(message)
        SourceMetadata(self.path, self.snapshot.locations).apply(item, message)

    def _locations(self, root: ET.Element) -> None:
        if self.snapshot.locations == "relative":
            TsLocations(root).encode()
        elif self.snapshot.locations == "none":
            for item in root.findall("context/message"):
                replace_locations(item, item.findall("location"), [], True)

    def _validate(self, updated: Catalog) -> None:
        changes = self.plan.changes
        original = self.snapshot.catalog.entries
        removed = set(changes.get("removed", []))
        expected = (original.keys() - removed) | set(changes["added"])
        if updated.entries.keys() != expected:
            raise ValueError("Catalog keys changed unexpectedly")
        unfinished = changes["restored"] + changes["changed"]
        statuses = dict.fromkeys(unfinished, "unfinished")
        statuses.update({key: "vanished" for key in changes["vanished"]})
        for key, entry in original.items():
            if key not in removed:
                status = statuses.get(key, entry.status)
                validate_entry(entry, updated.entries[key], status)


def _source_label(item: ET.Element) -> ET.Element | None:
    markers = item.findall(_SOURCE_LABEL)
    if not markers:
        return None
    marker = markers[0]
    if (
        len(markers) != 1
        or len(marker)
        or marker.attrib
        or marker.text != "true"
    ):
        raise ValueError(
            f"Invalid source label marker for ID {item.get('id')}"
        )
    return marker


def empty_catalog(language: str, source: str, xliff: bool) -> Catalog:
    if not language or not source:
        raise ValueError("Specify both catalog languages")
    if xliff:
        root = ET.Element("xliff", version="1.2", xmlns=XLIFF)
        file = ET.SubElement(
            root,
            "file",
            {
                "original": "",
                "datatype": "plaintext",
                "source-language": source,
                "target-language": language,
            },
        )
        ET.SubElement(file, "body")
    else:
        root = ET.Element(
            "TS", version="2.1", language=language, sourcelanguage=source
        )
    return Catalog(language, source, {}, root)


def child(parent: ET.Element, name: str) -> ET.Element:
    item = parent.find(name)
    return item if item is not None else ET.SubElement(parent, name)


def units(item: ET.Element) -> list[ET.Element]:
    return item.findall("trans-unit") if item.tag == "group" else [item]


def set_status(item: ET.Element, status: str) -> None:
    if item.tag == "message":
        target = child(item, "translation")
        if status == "finished":
            target.attrib.pop("type", None)
        else:
            target.set("type", status)
        return
    for unit in units(item):
        if status in ("vanished", "obsolete"):
            unit.set("translate", "no")
        else:
            unit.attrib.pop("translate", None)
        if status in ("finished", "vanished"):
            unit.set("approved", "yes")
        else:
            unit.attrib.pop("approved", None)


def change_source(entry: Entry, source: str) -> None:
    for unit in units(entry.element):
        current = child(unit, "source")
        if len(current):
            raise ValueError(f"Cannot replace inline source: {entry.key}")
        if unit.tag == "message":
            remember_source(unit, entry.source)
        else:
            remember_alternative(unit, entry.source)
        current.text = source
    set_status(entry.element, "unfinished")


def remember_source(item: ET.Element, old: str) -> None:
    if item.find("oldsource") is not None:
        raise ValueError("Existing oldsource would be lost")
    previous = ET.Element("oldsource")
    previous.text = old
    item.insert(list(item).index(child(item, "source")) + 1, previous)


def remember_alternative(unit: ET.Element, old: str) -> None:
    if unit.find("alt-trans") is not None:
        raise ValueError("Existing alternative would be lost")
    alternative = ET.SubElement(unit, "alt-trans")
    ET.SubElement(alternative, "source").text = old
    target = unit.find("target")
    if target is not None:
        unit.remove(target)
        alternative.append(target)
        target.set("state", "needs-review-translation")


def ts_message(root: ET.Element, message: Message) -> ET.Element:
    context = "" if message.id else message.context
    group = next(
        (c for c in root.findall("context") if c.findtext("name") == context),
        None,
    )
    if group is None:
        group = ET.SubElement(root, "context")
        ET.SubElement(group, "name").text = context
    item = ET.SubElement(group, "message")
    if message.id:
        item.set("id", message.id)
    if message.numerus:
        item.set("numerus", "yes")
    ET.SubElement(item, "source").text = message.source
    if message.disambiguation:
        ET.SubElement(item, "comment").text = message.disambiguation
    translation = ET.SubElement(item, "translation", type="unfinished")
    if message.numerus:
        for _ in range(form_count(root.get("language", ""))):
            ET.SubElement(translation, "numerusform")
    return item


def primary_path(message: Message, path: str) -> str:
    return posixpath.relpath(
        message.locations[0].path, posixpath.dirname(path) or "."
    )


def signature(element: ET.Element) -> tuple:
    return (
        element.tag,
        element.attrib,
        element.text or "" if not len(element) else "",
        tuple(signature(c) for c in element),
    )


def make_location(ts: bool, file: str, line: int | None) -> ET.Element:
    if ts:
        element = ET.Element("location", filename=file)
        if line:
            element.set("line", str(line))
    else:
        element = ET.Element("context-group", purpose="location")
        if file:
            ET.SubElement(
                element, "context", {"context-type": "sourcefile"}
            ).text = file
        if line:
            ET.SubElement(
                element, "context", {"context-type": "linenumber"}
            ).text = str(line)
    return element


def replace_locations(
    item: ET.Element, old: list[ET.Element], new: list[ET.Element], ts: bool
) -> None:
    for element in old:
        if ts and (len(element) or set(element.attrib) - {"filename", "line"}):
            raise ValueError("Unsupported extension in TS location")
        if not ts and (
            set(element.attrib) != {"purpose"}
            or any(not simple_context(c) for c in element)
        ):
            raise ValueError("Unsupported extension in XLIFF location")
        item.remove(element)
    index = (
        0
        if ts or item.tag == "group"
        else next(
            (
                i
                for i, c in enumerate(item)
                if c.tag in ("context-group", "note")
            ),
            len(item),
        )
    )
    item[index:index] = new


def simple_context(element: ET.Element) -> bool:
    return (
        element.tag == "context"
        and not len(element)
        and set(element.attrib) == {"context-type"}
        and element.get("context-type") in ("sourcefile", "linenumber")
    )


def update_hint(item: ET.Element, text: str, ts: bool) -> None:
    notes = item.findall("extracomment" if ts else "note[@from='developer']")
    if "\n".join(n.text or "" for n in notes) == text:
        return
    if len(notes) > 1 or any(
        len(n) or set(n.attrib) - {"annotates", "from"} for n in notes
    ):
        raise ValueError("Cannot replace extended developer notes")
    if notes:
        item.remove(notes[0])
    if not text:
        return
    if ts:
        note = ET.Element("extracomment")
        index = next(
            (
                i
                for i, c in enumerate(item)
                if c.tag in ("translatorcomment", "translation")
            ),
            len(item),
        )
        item.insert(index, note)
    else:
        note = ET.SubElement(
            item, "note", {"annotates": "source", "from": "developer"}
        )
    note.text = text


def annotations(item: ET.Element, message: Message) -> None:
    for note in message.annotations:
        value = note[2:].strip()
        if note.startswith("#="):
            valid = item.tag == "message" and item.get("id", value) == value
            if not valid or not value:
                raise ValueError(
                    f"Cannot preserve technical ID: {message.key}"
                )
            item.set("id", value)
        else:
            extra_field(item, value)


def extra_field(item: ET.Element, value: str) -> None:
    name, _, text = value.partition(" ")
    tag = "extra-" + name
    if (
        item.tag != "message"
        or not name.replace("-", "_").isidentifier()
        or tag == _SOURCE_LABEL
    ):
        raise ValueError(f"Unsupported extra field: {name}")
    element = child(item, tag)
    if len(element) or element.attrib or element.text not in (None, text):
        raise ValueError(f"Conflicting extra field: {name}")
    element.text = text


def serialize(root: ET.Element) -> bytes:
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True).replace(
        b"\r", b"&#13;"
    )
    if root.tag == "TS":
        data = data.replace(b"?>\n", b"?>\n<!DOCTYPE TS>\n", 1)
    return data


def protected(item: ET.Element) -> tuple:
    notes = tuple(
        ET.tostring(node)
        for node in item
        if node.tag == "translatorcomment"
        or (node.tag == "note" and node.get("from") == "translator")
        or str(node.tag).startswith("{")
    )
    extras = {k: v for k, v in item.attrib.items() if k.startswith("{")}
    return extras, notes


def validate_entry(entry: Entry, current: Entry, status: str) -> None:
    if current.translations != entry.translations:
        raise ValueError(f"Translations would change: {entry.key}")
    if current.status != status:
        raise ValueError(f"Unexpected status change: {entry.key}")
    if protected(current.element) != protected(entry.element):
        raise ValueError(f"Protected metadata would change: {entry.key}")
    identifier = entry.element.get("id")
    if identifier and identifier != current.element.get("id"):
        raise ValueError(f"Technical ID would change: {entry.key}")


@dataclass(frozen=True)
class _XliffEditor:
    """Place units by source file and context in a private working tree."""

    root: ET.Element
    path: str

    def add(self, message: Message) -> ET.Element:
        group = self._group(message)
        identifier = self._identifier(message)
        if message.numerus:
            item = ET.SubElement(
                group, "group", restype="x-gettext-plurals", id=identifier
            )
            unit = ET.SubElement(item, "trans-unit", id=identifier + "[0]")
        else:
            item = unit = ET.SubElement(group, "trans-unit", id=identifier)
        space = "{http://www.w3.org/XML/1998/namespace}space"
        source = ET.SubElement(unit, "source", {space: "preserve"})
        source.text = message.source
        ET.SubElement(unit, "target", {space: "preserve"})
        if message.numerus:
            language = child(self.root, "file").get("target-language", "")
            for index in range(1, form_count(language)):
                form = deepcopy(unit)
                form.set("id", f"{identifier}[{index}]")
                item.append(form)
        if message.disambiguation:
            context = ET.SubElement(item, "context-group")
            ET.SubElement(
                context, "context", {"context-type": "x-gettext-msgctxt"}
            ).text = message.disambiguation
        return item

    def relocate(self, item: ET.Element, message: Message) -> None:
        """Reject moves that could detach file or group extensions."""
        files = self.root.findall("file")
        file = next(f for f in files if item in f.iter())
        if file.get("original") == primary_path(message, self.path):
            return
        group = next(g for g in file.iter() if item in g)
        if set(group.attrib) - {"restype", "resname"} or set(file.attrib) - {
            "original",
            "datatype",
            "source-language",
            "target-language",
        }:
            raise ValueError(
                f"Cannot move extended XLIFF group: {message.key}"
            )
        if group.tag != "group" or group.get("resname") != message.context:
            raise ValueError(f"Cannot move XLIFF unit: {message.key}")
        destination = self._group(message)
        group.remove(item)
        destination.append(item)

    def _file(self, original: str) -> ET.Element:
        first = child(self.root, "file")
        for file in self.root.findall("file"):
            if file.get("original") == original:
                return file
        if not len(child(first, "body")) and not first.get("original"):
            file = first
        else:
            keys = ("source-language", "target-language", "datatype")
            attributes = {key: first.get(key, "") for key in keys}
            file = ET.SubElement(self.root, "file", attributes)
        file.set("original", original)
        return file

    def _group(self, message: Message) -> ET.Element:
        file = self._file(primary_path(message, self.path))
        body = child(file, "body")
        for group in body.findall("group"):
            if group.get("resname") == message.context:
                return group
        return ET.SubElement(
            body,
            "group",
            restype="x-trolltech-linguist-context",
            resname=message.context,
        )

    def _identifier(self, message: Message) -> str:
        ids = {node.get("id") for node in self.root.iter()}
        number = len(list(self.root.iter("trans-unit"))) + 1
        while f"_msg{number}" in ids:
            number += 1
        identifier = message.id or f"_msg{number}"
        if identifier in ids:
            raise ValueError(f"Duplicate XLIFF identifier {identifier}")
        return identifier
