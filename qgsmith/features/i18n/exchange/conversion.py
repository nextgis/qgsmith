# SPDX-License-Identifier: GPL-2.0-or-later

import re
import subprocess
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from qgsmith.infrastructure.filesystem.atomic import Replacement

from ..catalogs.editor import serialize, units
from ..catalogs.reader import (
    Catalog,
    Entry,
    Lookup,
    Snapshot,
    read_catalog,
    xliff_language,
)
from ..catalogs.storage import document_notes
from ..checks.quality import form_count
from ..config import locale
from ..model import IdKey
from .gettext import PoDocument


def convert(
    data: bytes, source: str, target: str, tool: str = "lconvert"
) -> bytes:
    process = subprocess.run(
        [tool, "-if", source, "-i", "-", "-of", target, "-o", "-"],
        input=data,
        capture_output=True,
        check=False,
    )
    if process.returncode or process.stderr.strip() or not process.stdout:
        raise ValueError(
            f"Qt lconvert could not convert {source} to {target} "
            f"(exit {process.returncode}); check the catalog and Qt tools"
        )
    output = process.stdout
    language = ""
    if source == "xlf" and target in ("ts", "po"):
        language = xliff_language(
            ET.fromstring(data).findall("{*}file"), "source-language"
        )
    if source == "xlf" and target == "ts":
        root = ET.fromstring(output)
        if language and not root.get("sourcelanguage"):
            root.set("sourcelanguage", language.replace("-", "_"))
            output = serialize(root)
    if source == "xlf" and target == "po":
        if locale(language) == "en" and b'"X-Source-Language:' not in output:
            output = output.replace(
                b'"X-Qt-Contexts:',
                b'"X-Source-Language: en\\n"\n"X-Qt-Contexts:',
                1,
            )
    return output


def kind(path: Path) -> str:
    suffix = path.suffix.lower().lstrip(".")
    if suffix not in {"ts", "xlf", "xliff", "po", "pot"}:
        raise ValueError(f"Unsupported catalog format: {path}")
    return "xlf" if suffix == "xliff" else suffix


def read_exchange(
    data: bytes,
    format: str,
    policy: Lookup,
    identifiers: set[str] | None = None,
) -> Catalog:
    if format == "pot":
        raise ValueError("POT is an export-only template")
    if format != "po":
        return read_catalog(data, policy, identifiers)
    document = PoDocument(data)
    plural_count = document.validate()
    ts = convert(data, "po", "ts")
    catalog = read_catalog(ts, policy)
    if document.restore_hints(catalog):
        ts = serialize(catalog.root)
    if sum(e.plural for e in catalog.entries.values()) != plural_count:
        raise ValueError("Conversion changed the number of plural entries")
    expected = convert(ts, "ts", "po")
    document.check_roundtrip(expected, plural_count)
    if any(str(child.tag).startswith("extra-po-") for child in catalog.root):
        raise ValueError("Unsupported PO header extension")
    return catalog


def metadata(entry: Entry) -> tuple:
    item = entry.element
    if item.tag == "message":
        return (
            item.get("id"),
            item.findtext("oldsource"),
            item.findtext("translatorcomment"),
            item.findtext("extracomment"),
            tuple(
                tuple(sorted(e.attrib.items()))
                for e in item.findall("location")
            ),
        )
    return (
        item.get("id"),
        tuple((n.get("from"), n.text) for n in item.findall("note")),
        tuple(u.findtext("alt-trans/source") for u in units(item)),
    )


def semantic(entry: Entry) -> tuple:
    return (
        entry.source,
        entry.plural,
        entry.status,
        entry.translations,
        metadata(entry),
    )


def check_extensions(catalog: Catalog) -> None:
    if catalog.root.find("dependencies") is not None:
        raise ValueError("Cannot exchange TS dependencies")
    if catalog.root.tag == "TS" and any(
        e.tag != "context"
        or e.attrib
        or any(c.tag not in ("name", "message") for c in e)
        for e in catalog.root
    ):
        raise ValueError("Unsupported TS context extension")
    if catalog.root.tag == "TS" and set(catalog.root.attrib) - {
        "version",
        "language",
        "sourcelanguage",
    }:
        raise ValueError("Unsupported TS root attributes")
    for key, entry in catalog.entries.items():
        if any(extended(e) for e in entry.element.iter()):
            raise ValueError(f"Cannot preserve markup or extensions: {key}")
    if any(
        not isinstance(e.tag, str) or e.tag.startswith(("{", "extra-"))
        for e in catalog.root.iter()
    ):
        raise ValueError("Unsupported XML extension or comment")


def extended(element: ET.Element) -> bool:
    if not isinstance(element.tag, str) or element.tag.startswith(
        ("{", "extra-")
    ):
        return True
    if element.tag in ("source", "target") and len(element):
        return True
    if element.tag not in {
        "message",
        "location",
        "source",
        "oldsource",
        "comment",
        "translatorcomment",
        "extracomment",
        "translation",
        "numerusform",
        "lengthvariant",
        "group",
        "trans-unit",
        "target",
        "note",
        "context",
        "context-group",
        "alt-trans",
    }:
        return True
    allowed = {
        "id",
        "numerus",
        "type",
        "variants",
        "line",
        "filename",
        "approved",
        "translate",
        "state",
        "from",
        "annotates",
        "purpose",
        "context-type",
        "restype",
        "{http://www.w3.org/XML/1998/namespace}space",
    }
    return bool(set(element.attrib) - allowed)


def xml_signature(node: ET.Element, *, unordered_ts: bool = False) -> tuple:
    attrs = node.attrib.copy()
    if node.tag == "TS":
        unordered_ts = all(
            loc.get("filename")
            and not loc.get("line", "").startswith(("+", "-"))
            for loc in node.iter("location")
        )
        attrs["language"] = locale(attrs.get("language", ""))
        attrs["sourcelanguage"] = locale(attrs.get("sourcelanguage", "en"))
    attributes = tuple(sorted(attrs.items()))
    text = node.text or ""
    mixed = node.tag in {
        "source",
        "target",
        "note",
        "comment",
        "oldsource",
        "translatorcomment",
        "extracomment",
    } or (node.tag == "context" and not len(node))
    if not mixed and len(node) and not text.strip():
        text = ""
    children = tuple(
        (
            xml_signature(c, unordered_ts=unordered_ts),
            c.tail if c.tail and (mixed or c.tail.strip()) else "",
        )
        for c in node
    )
    if unordered_ts and node.tag in ("TS", "context"):
        children = tuple(sorted(children, key=repr))
    return node.tag, attributes, text, children


def check_roundtrip(original: Catalog, restored: Catalog) -> None:
    if locale(original.language) != locale(restored.language) or (
        original.source_language
        and locale(original.source_language)
        != locale(restored.source_language)
    ):
        raise ValueError("Conversion would change catalog languages")
    lost = [
        k
        for k, e in original.entries.items()
        if k not in restored.entries
        or semantic(e) != semantic(restored.entries[k])
    ]
    if lost or restored.entries.keys() != original.entries.keys():
        raise ValueError(f"Conversion would lose or change entries: {lost}")
    if xml_signature(original.root) != xml_signature(restored.root):
        changed = [
            key
            for key, entry in original.entries.items()
            if xml_signature(entry.element)
            != xml_signature(restored.entries[key].element)
        ]
        raise ValueError(
            f"{original.root.tag} metadata changed: {changed or 'document'}"
        )


def export(
    source: Path,
    target: Path,
    policy: Lookup = Lookup.AUTO,
    snapshot: Snapshot | None = None,
) -> Replacement:
    before = kind(source)
    after = kind(target)
    if snapshot is not None and snapshot.data is not None:
        data, catalog = snapshot.data, snapshot.catalog
    else:
        data = source.read_bytes()
        catalog = read_exchange(data, before, policy)
    if before in ("ts", "xlf"):
        before = "ts" if catalog.root.tag == "TS" else "xlf"
    payload = _CatalogExport(catalog, data, policy, before).render(after)
    return Replacement(target, None, payload)


@dataclass(frozen=True)
class _PotTemplate:
    """Blank a private TS copy and verify every exported translation slot."""

    catalog: Catalog
    policy: Lookup

    def render(self) -> bytes:
        root = deepcopy(self.catalog.root)
        for item in root.findall("context/message"):
            self._blank(item)
        mode = Lookup.ID if self.catalog.identifiers else Lookup.TEXT
        expected = read_catalog(serialize(root), mode)
        payload = convert(serialize(expected.root), "ts", "po")
        self._check_slots(payload, len(expected.entries))
        check_roundtrip(expected, read_exchange(payload, "po", self.policy))
        return payload

    def _blank(self, item: ET.Element) -> None:
        target = item.find("translation")
        if target is None:
            target = ET.SubElement(item, "translation")
        status = target.get("type", "finished")
        if status not in ("finished", "unfinished") or target.attrib.keys() - {
            "type"
        }:
            raise ValueError(
                "POT cannot retain inactive entries or translation extensions"
            )
        if any(c.tag != "numerusform" or len(c) or c.attrib for c in target):
            raise ValueError(
                "POT cannot retain length variants or form extensions"
            )
        plural = item.get("numerus") == "yes"
        count = form_count(self.catalog.language) if plural else 0
        if len(target) not in (0, count):
            raise ValueError("Unexpected translation form count for POT")
        target.set("type", "unfinished")
        target.text = None
        if not len(target):
            for _ in range(count):
                ET.SubElement(target, "numerusform")
        for form in target:
            form.text = None

    def _check_slots(self, payload: bytes, size: int) -> None:
        blocks = re.split(rb"\n\s*\n", payload.strip())[1:]
        if len(blocks) != size:
            raise ValueError("POT message count changed")
        for block in blocks:
            plural = re.search(rb"^msgid_plural ", block, re.M) is not None
            count = form_count(self.catalog.language) if plural else 0
            slots = [f'msgstr[{i}] ""'.encode() for i in range(count)] or [
                b'msgstr ""'
            ]
            if re.findall(rb"^msgstr.*$", block, re.M) != slots:
                raise ValueError("POT lost forms or retained translations")


@dataclass(frozen=True)
class _CatalogExport:
    """Keep the decoded source and bytes together through lossless export.

    Same-format XML copies preserve the original bytes. Other conversions
    require a semantic and XML round trip; POT compares a blank template.
    """

    catalog: Catalog
    data: bytes
    policy: Lookup
    format: str

    def render(self, target: str) -> bytes:
        if self.format == target and target in ("ts", "xlf"):
            return self.data
        check_extensions(self.catalog)
        if self.format in ("ts", "xlf") and document_notes(self.data):
            raise ValueError("Cannot preserve XML comments or instructions")
        if (
            self.format == "ts"
            and self.policy is not Lookup.ID
            and any(isinstance(k, IdKey) for k in self.catalog.entries)
        ):
            raise ValueError("Cannot preserve automatic ID lookup outside TS")
        if self.format == "po":
            data = serialize(self.catalog.root)
            if target == "ts":
                check_roundtrip(self.catalog, read_catalog(data, self.policy))
                return data
            return _CatalogExport(
                self.catalog, data, self.policy, "ts"
            )._convert(target)
        return self._convert(target)

    def _convert(self, target: str) -> bytes:
        if target == "pot":
            return self._template()
        payload = convert(self.data, self.format, target)
        if target == "po":
            restored = read_exchange(payload, "po", self.policy)
            if self.format == "xlf":
                xml = convert(payload, "po", "xlf")
                restored = read_catalog(xml, self.policy)
                PoDocument(payload).restore_hints(restored)
        else:
            original = convert(payload, target, self.format)
            restored = read_exchange(original, self.format, self.policy)
        check_roundtrip(self.catalog, restored)
        return payload

    def _template(self) -> bytes:
        catalog = self.catalog
        if catalog.root.tag == "xliff":
            ts = convert(self.data, "xlf", "ts")
            restored = read_catalog(convert(ts, "ts", "xlf"), self.policy)
            check_roundtrip(catalog, restored)
            catalog = read_catalog(ts, self.policy)
            check_extensions(catalog)
        return _PotTemplate(catalog, self.policy).render()
