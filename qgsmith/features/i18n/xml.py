# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Iterator
from typing import NoReturn
from xml.etree import ElementTree as ET
from xml.parsers import expat

from .model import Analysis, Location, Message


class DesignerForm:
    """Share Qt Designer string selection between extraction and generation.

    The generator can edit yielded elements in place. Extraction additionally
    requires a nonblank context and reports form-level lookup diagnostics.
    """

    def __init__(self, data: bytes):
        self.root = parse(data)
        context = self.root.findtext("class")
        if self.root.tag != "ui" or not context:
            raise ValueError("Expected a Qt Designer form with a class")
        self.context = context
        self.by_id = self.root.get("idbasedtr") in ("true", "1")
        self.label = self.root.get("label", "").strip() or None

    def extract(self, path: str, result: Analysis) -> None:
        if not self.context.strip():
            raise ValueError("Expected a Qt Designer form with a class")
        location = Location(path)
        if self.by_id:
            result.issue(
                "I18N008",
                location,
                "ID lookup requires a compatible UI loader",
                "Verify qtTrId output with uic.",
                warning=True,
            )
        elif self.label:
            result.issue(
                "I18N014",
                location,
                "Label on text form",
                "Use labels only with IDs.",
                warning=True,
            )
        for item, text in self.strings():
            identifier = item.get("id", "") if self.by_id else None
            comment = item.get("comment") or None
            message = Message(self.context, text, comment, id=identifier)
            message.label = self.label if self.by_id else None
            if hint := item.get("extracomment"):
                message.extra_comments.append(hint)
            result.add(message, location)

    def strings(self) -> Iterator[tuple[ET.Element, str]]:
        for item in self._items():
            text = "".join(designer_text(item))
            if text and item.get("notr") not in ("true", "1"):
                yield item, text

    def _items(self) -> Iterator[ET.Element]:
        for prop in self.root.iter():
            if prop.tag not in ("property", "attribute"):
                continue
            yield from self._property_strings(prop)

    @staticmethod
    def _property_strings(prop: ET.Element) -> Iterator[ET.Element]:
        for group in prop:
            if group.get("notr") in ("true", "1"):
                continue
            if group.tag == "stringlist":
                yield from group.findall("string")
            elif group.tag == "string":
                yield group


def parse(data: bytes) -> ET.Element:
    def reject(*args: object) -> NoReturn:
        raise ValueError("XML entity declarations are unsupported")

    parser = expat.ParserCreate()
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    try:
        parser.Parse(data, True)
        builder = ET.TreeBuilder(insert_comments=True, insert_pis=True)
        return ET.fromstring(data, parser=ET.XMLParser(target=builder))
    except expat.ExpatError as error:
        failure = ET.ParseError(str(error))
        failure.position = (error.lineno, error.offset)
        raise failure from error
    except LookupError as error:
        # XML parsers raise a plain LookupError for unknown encodings.
        if type(error) is not LookupError:
            raise
        raise ET.ParseError(str(error)) from error


def designer_text(item: ET.Element) -> Iterator[str]:
    yield item.text or ""
    for child in item:
        if isinstance(child.tag, str):
            yield from designer_text(child)
        yield child.tail or ""
