# SPDX-License-Identifier: GPL-2.0-or-later

"""Normalize Qt TS line deltas before moving or removing messages."""

from collections.abc import Iterator
from xml.etree.ElementTree import Element


class TsLocations:
    """Walk locations in document order, inheriting the first file per item.

    Each pass has independent per-file line counters. Expand before changing
    message order and encode the resulting absolute locations only once.
    """

    def __init__(self, root: Element):
        self.root = root

    def expand(self) -> str:
        """Expand in place and return the input location mode."""
        if self.root.tag != "TS":
            return "absolute"
        lines: dict[str, int] = {}
        relative = False
        for node, previous in self._locations():
            filename = node.get("filename", previous)
            self._require_file(filename)
            relative |= "filename" not in node.attrib
            node.set("filename", filename)
            if (value := node.get("line")) is not None:
                delta = value.startswith(("+", "-"))
                base = lines.get(filename, 0) if delta else 0
                lines[filename] = int(value) + base
                node.set("line", str(lines[filename]))
                relative |= delta
        return "relative" if relative else "absolute"

    def encode(self) -> None:
        """Replace absolute line numbers with Qt's signed deltas in place."""
        lines: dict[str, int] = {}
        for node, previous in self._locations():
            filename = node.attrib["filename"]
            if filename == previous:
                del node.attrib["filename"]
            if "line" in node.attrib:
                line = int(node.attrib["line"])
                node.set("line", f"{line - lines.get(filename, 0):+d}")
                lines[filename] = line

    def _locations(self) -> Iterator[tuple[Element, str]]:
        primary = ""
        for item in self.root.findall("context/message"):
            previous = primary
            for index, node in enumerate(item.findall("location")):
                filename = node.get("filename", previous)
                if not index:
                    primary = filename
                yield node, previous
                previous = filename

    @staticmethod
    def _require_file(filename: str) -> None:
        if not filename:
            raise ValueError("Missing TS location filename")
