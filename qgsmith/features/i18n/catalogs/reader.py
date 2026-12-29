# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, replace
from enum import Enum
from xml.etree.ElementTree import Element

from ..model import (
    Analysis,
    CatalogPlan,
    IdKey,
    Key,
    Location,
    Message,
    TextKey,
)
from ..xml import parse

XLIFF = "urn:oasis:names:tc:xliff:document:1.2"


@dataclass
class Entry:
    """Keep decoded values alongside the corresponding editable XML node."""

    key: Key
    source: str
    plural: bool
    status: str
    translations: tuple[str, ...]
    element: Element

    @property
    def inactive(self) -> bool:
        return self.status in ("vanished", "obsolete")

    @property
    def plural_source(self) -> str:
        originals = self.element.findall("extra-po-msgid_plural")
        if not originals:
            return self.source
        if len(originals) != 1 or len(originals[0]) or not originals[0].text:
            raise ValueError(f"Invalid msgid_plural for {self.key}")
        return originals[0].text

    @property
    def comment_selector(self) -> str:
        if self.element.tag == "message":
            return "translatorcomment"
        return "note[@from='translator']"

    @property
    def contribution(self) -> tuple[tuple[str, ...], str, str | None]:
        comment = self.element.findtext(self.comment_selector)
        return self.translations, self.status, comment

    @property
    def label(self) -> str | None:
        return self.element.findtext("label")

    @property
    def ready(self) -> bool:
        return (
            self.status == "finished"
            and bool(self.translations)
            and all(self.translations)
        )

    def change(
        self, result: Analysis, path: str, message: Message | None
    ) -> str | None:
        """Classify an existing translation against its current source."""
        if not message:
            if self.inactive:
                return None
            result.issue(
                "I18N006",
                Location(path),
                f"May vanish: {self.key}",
                "Update keeps the translation inactive unless explicitly "
                "deleted.",
                warning=True,
            )
            return "vanished"
        if self.plural != message.numerus:
            result.issue(
                "I18N004",
                Location(path),
                f"Plural form changed: {self.key}",
                "Review existing translations.",
            )
            return "changed"
        if (
            isinstance(self.key, IdKey)
            and message.source
            and message.source != self.source
        ):
            return "changed"
        return "restored" if self.inactive else "unchanged"


class Lookup(Enum):
    AUTO = "auto"
    TEXT = "text"
    ID = "id"

    @property
    def modes(self) -> tuple["Lookup", ...]:
        return (Lookup.TEXT, Lookup.ID) if self is Lookup.AUTO else (self,)

    def key(
        self,
        context: str,
        source: str,
        comment: str | None,
        identifier: str | None,
    ) -> Key:
        if self is Lookup.ID:
            if not identifier:
                raise ValueError("Missing lookup ID")
            return IdKey(identifier)
        return TextKey(context, source, comment or None)

    def for_catalog(self, root: Element) -> "Lookup":
        return (
            Lookup.TEXT if self is Lookup.AUTO and root.tag != "TS" else self
        )

    @classmethod
    def of(cls, key: Key) -> "Lookup":
        return cls.ID if isinstance(key, IdKey) else cls.TEXT


@dataclass
class Catalog:
    """Index a single TS or normalized Linguist XLIFF document by lookup."""

    language: str
    source_language: str
    entries: dict[Key, Entry]
    root: Element

    @property
    def identifiers(self) -> set[str]:
        return {k.id for k in self.entries if isinstance(k, IdKey)}

    def active_ids(self) -> Iterator[str]:
        for key, entry in self.entries.items():
            if isinstance(key, IdKey) and not entry.inactive:
                yield key.id

    def add(self, entry: Entry) -> None:
        if entry.key in self.entries:
            raise ValueError(f"Duplicate catalog key: {entry.key}")
        self.entries[entry.key] = entry

    def check_identifiers(self) -> None:
        ids = self.identifiers
        for key, entry in self.entries.items():
            if isinstance(key, TextKey) and entry.element.get("id") in ids:
                raise ValueError(f"Ambiguous text/ID lookup: {key}")


@dataclass
class Snapshot:
    """Bind original bytes and parsed content to a domain and lookup policy."""

    data: bytes | None
    catalog: Catalog
    policy: Lookup
    domain: str = ""
    locations: str = "absolute"
    language_changed: bool = False
    # Delivery may use a configured base locale while exchange keeps the XML.
    effective_source_language: str | None = None

    @property
    def accepts_ids(self) -> bool:
        return Lookup.ID in self.modes

    @property
    def modes(self) -> tuple[Lookup, ...]:
        return self.policy.for_catalog(self.catalog.root).modes

    @property
    def directory(self) -> str:
        modes = {Lookup.of(k) for k in self.catalog.entries}
        if len(modes) > 1:
            return "mixed"
        return next(iter(modes), self.modes[0]).value

    def fill_languages(self, source: str) -> None:
        """Fill missing attributes and retain explicit XML locale spellings."""
        catalog = self.catalog
        catalog.source_language = catalog.source_language or source
        ts = catalog.root.tag == "TS"
        nodes = [catalog.root] if ts else catalog.root.findall("file")
        source_key = "sourcelanguage" if ts else "source-language"
        attributes = {
            "language" if ts else "target-language": catalog.language,
            source_key: catalog.source_language,
        }
        for node in nodes:
            for key, value in attributes.items():
                if not node.get(key):
                    node.set(key, value)
                    self.language_changed = True

    def compare(self, result: Analysis, path: str, plan: CatalogPlan) -> None:
        """Populate changes only for the lookup modes served by this file."""
        messages = result.for_domain(self.domain)
        entries = self.catalog.entries
        for key in sorted(messages.keys() | entries.keys(), key=repr):
            if Lookup.of(key) not in self.modes:
                continue
            entry = entries.get(key)
            kind = (
                entry.change(result, path, messages.get(key))
                if entry
                else "added"
            )
            if kind:
                plan.changes[kind].append(key)
        plan.suggest_transfers()

    def partition(self, mode: Lookup) -> "Snapshot":
        entries = {
            k: v
            for k, v in self.catalog.entries.items()
            if Lookup.of(k) is mode
        }
        return replace(
            self, catalog=replace(self.catalog, entries=entries), policy=mode
        )

    def reread(self, data: bytes) -> Catalog:
        return read_catalog(data, self.policy, self.catalog.identifiers)


def read_catalog(
    data: bytes,
    policy: Lookup = Lookup.AUTO,
    identifiers: Collection[str] | None = None,
    *,
    resolve_ids: Callable[[], Collection[str]] | None = None,
) -> Catalog:
    """Dispatch by XML version; only automatic TS lookup may need sources."""
    root = parse(data)
    if root.tag == "TS" and root.get("version") == "2.1":
        if (
            policy is Lookup.AUTO
            and resolve_ids
            and root.find("context/message[@id]") is not None
        ):
            identifiers = resolve_ids()
        return _TsReader(policy, identifiers).read(root)
    namespace = "{" + XLIFF + "}"
    if root.tag != namespace + "xliff" or root.get("version") != "1.2":
        raise ValueError("Expected TS 2.1 or Qt Linguist XLIFF 1.2")
    return _XliffReader(policy.for_catalog(root)).read(root)


def xliff_language(files: list[Element], attribute: str) -> str:
    values = {f.get(attribute, "") for f in files if f.get(attribute)}
    if len(values) > 1:
        raise ValueError("Inconsistent XLIFF languages")
    return next(iter(values), "")


def ts_entry(context: Element, item: Element, mode: Lookup) -> Entry:
    labels = item.findall("label")
    if len(labels) > 1 or any(len(node) or node.attrib for node in labels):
        raise ValueError("Invalid or ambiguous TS label")
    if item.find("source") is None:
        raise ValueError("Missing TS source")
    source = ts_text(item.find("source"))
    key = mode.key(
        context.findtext("name", ""),
        source,
        ts_text(item.find("comment")),
        item.get("id"),
    )
    target = item.find("translation")
    status = (
        target.get("type", "finished") if target is not None else "unfinished"
    )
    forms = item.findall("translation/numerusform")
    texts = tuple(ts_text(f) for f in forms) or (ts_text(target),)
    return Entry(
        key,
        source,
        item.get("numerus") == "yes",
        status,
        texts,
        item,
    )


def ts_text(target: Element | None) -> str:
    if target is None:
        return ""
    variants = target.findall("lengthvariant")
    if variants:
        return "❢".join(ts_text(v) for v in variants)
    text = target.text or ""
    for item in target:
        if item.tag == "byte":
            value = item.get("value", "")
            text += chr(
                int(value[1:], 16) if value.startswith("x") else int(value)
            )
        text += item.tail or ""
    return text


def xliff_entry(
    item: Element, context: str, plural: bool, mode: Lookup
) -> Entry:
    units = item.findall("trans-unit") if plural else [item]
    if not units or any(u.find("source") is None for u in units):
        raise ValueError("Missing XLIFF source")
    states = {
        (u.get("approved", "no"), u.get("translate", "yes")) for u in units
    }
    if len(states) != 1:
        raise ValueError(f"Mixed XLIFF plural statuses: {item.get('id')}")
    sources = {
        "".join(source.itertext())
        for u in units
        for source in u.findall("source")
    }
    if len(sources) != 1:
        raise ValueError("Conflicting plural sources")
    source = next(iter(sources))
    comment = item.findtext(
        "context-group/context[@context-type='x-gettext-msgctxt']"
    )
    key = mode.key(context, source, comment, item.get("id"))
    status = (
        "finished"
        if all(u.get("approved") == "yes" for u in units)
        else "unfinished"
    )
    if units[0].get("translate") == "no":
        status = "vanished" if status == "finished" else "obsolete"
    texts = tuple(target_text(u) for u in units)
    return Entry(key, source, plural, status, texts, item)


def target_text(unit: Element) -> str:
    target = unit.find("target")
    if target is None:
        target = unit.find("alt-trans/target")
    return "".join(target.itertext()) if target is not None else ""


@dataclass(frozen=True)
class _TsReader:
    """Distinguish technical TS annotations from project lookup IDs."""

    policy: Lookup
    identifiers: Collection[str] | None

    def read(self, root: Element) -> Catalog:
        catalog = Catalog(
            root.get("language", ""), root.get("sourcelanguage", ""), {}, root
        )
        for context in root.findall("context"):
            for item in context.findall("message"):
                catalog.add(ts_entry(context, item, self._mode(context, item)))
        if self.policy is Lookup.AUTO:
            catalog.check_identifiers()
        return catalog

    def _mode(self, context: Element, item: Element) -> Lookup:
        if self.policy is not Lookup.AUTO:
            return self.policy
        identifier = item.get("id")
        if identifier is None:
            if item.find("label") is not None:
                raise ValueError("Label without lookup ID")
            return Lookup.TEXT
        if not identifier.strip():
            raise ValueError("Empty lookup ID")
        ids = self.identifiers or ()
        if not context.findtext("name") or identifier in ids:
            return Lookup.ID
        return Lookup.TEXT


@dataclass(frozen=True)
class _XliffReader:
    """Normalize owned XLIFF nodes and index nested Linguist contexts."""

    mode: Lookup

    def read(self, root: Element) -> Catalog:
        for element in root.iter():
            if isinstance(element.tag, str):
                if not element.tag.startswith("{"):
                    raise ValueError("Unqualified XLIFF extension")
                element.tag = element.tag.removeprefix("{" + XLIFF + "}")
        root.set("xmlns", XLIFF)
        files = root.findall("file")
        if not files:
            raise ValueError("Missing XLIFF file")
        catalog = Catalog(
            xliff_language(files, "target-language"),
            xliff_language(files, "source-language"),
            {},
            root,
        )
        for file in files:
            body = file.find("body")
            if body is None:
                raise ValueError(
                    "Missing XLIFF body or inconsistent languages"
                )
            for entry in self._entries(body, ""):
                catalog.add(entry)
        return catalog

    def _entries(self, group: Element, context: str) -> Iterator[Entry]:
        for item in group:
            plural = item.get("restype") == "x-gettext-plurals"
            if item.tag == "group" and not plural:
                if item.get("restype") != "x-trolltech-linguist-context":
                    raise ValueError("Expected Qt Linguist context group")
                yield from self._entries(item, item.get("resname", ""))
            elif item.tag in ("trans-unit", "group"):
                yield xliff_entry(item, context, plural, self.mode)
