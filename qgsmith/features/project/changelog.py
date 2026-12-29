# SPDX-License-Identifier: GPL-2.0-or-later

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from html import escape
from textwrap import indent

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from packaging.version import InvalidVersion, Version

__all__ = ["Changelog", "Section"]

_RELEASE = re.compile(
    r"\[([^\[\]]+)\][ \t]+-[ \t]+([0-9]{4}-[0-9]{2}-[0-9]{2})"
)
_LISTS = {"bullet_list", "ordered_list"}


@dataclass(frozen=True)
class Section:
    """Store notes for one release or for Unreleased.

    :ivar date: ISO release date, or an empty string for Unreleased.
    :ivar markdown: Standalone Markdown body without the version heading.
    :ivar plain: Compact, HTML-escaped text for QGIS metadata.
    """

    date: str
    markdown: str
    plain: str


@dataclass(frozen=True)
class Changelog:
    """Store releases from newest to oldest, with optional Unreleased notes."""

    versions: dict[Version, Section]
    unreleased: Section | None

    @classmethod
    def parse(cls, text: str) -> "Changelog":
        """Parse ATX release headings and their Keep a Changelog bodies.

        :param text: The complete Markdown changelog, including reference
            definitions used by its sections.
        :return: Release notes indexed by PEP 440 version in descending order.
        :raises ValueError: If headings, dates, version order or release notes
            are invalid.
        """
        document = _Document(text)
        versions: dict[Version, Section] = {}
        unreleased = None
        for heading, nodes, end in document.sections():
            version, released = cls._heading(heading, versions, unreleased)
            section = document.section(
                released, nodes, _line_range(heading)[1], end
            )
            if version is None:
                unreleased = section
            else:
                versions[version] = section

        if not versions and unreleased is None:
            raise ValueError("Changelog has no release or Unreleased headings")
        return cls(versions=versions, unreleased=unreleased)

    @staticmethod
    def _heading(
        heading: SyntaxTreeNode,
        versions: dict[Version, Section],
        unreleased: Section | None,
    ) -> tuple[Version | None, str]:
        line = _line_range(heading)[0] + 1
        title = heading.children[0].content
        if title in {"Unreleased", "[Unreleased]"}:
            if unreleased is not None or versions:
                raise ValueError(f"Line {line}: Unreleased must be first")
            return None, ""
        version, released = _release(title, line)
        if version in versions:
            raise ValueError(f"Line {line}: duplicate version {version}")
        if versions and version >= next(reversed(versions)):
            raise ValueError(f"Line {line}: versions must descend")
        return version, released


class _Document:
    def __init__(self, text: str) -> None:
        text = (
            text.removeprefix("\ufeff")
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )
        self.lines = text.split("\n")
        parser = MarkdownIt(
            "commonmark", {"inline_definitions": True, "store_labels": True}
        )
        self.root = SyntaxTreeNode(parser.parse(text))
        self.definitions: dict[str, SyntaxTreeNode] = {}
        for node in self.root.walk(include_self=False):
            if node.type == "definition":
                self.definitions.setdefault(node.meta["id"], node)

    def sections(
        self,
    ) -> Iterator[tuple[SyntaxTreeNode, list[SyntaxTreeNode], int]]:
        blocks = self.root.children
        boundaries = [
            index
            for index, node in enumerate(blocks)
            if node.type == "heading" and node.tag == "h2"
        ]
        if not boundaries:
            return
        ends = [*boundaries[1:], len(blocks)]
        for first, last in zip(boundaries, ends, strict=True):
            heading = blocks[first]
            if heading.markup != "##":
                line, _ = _line_range(heading)
                raise ValueError(f"Line {line + 1}: expected a ## heading")
            end = len(self.lines)
            if last < len(blocks):
                end, _ = _line_range(blocks[last])
            yield heading, blocks[first + 1 : last], end

    def section(
        self, released: str, nodes: list[SyntaxTreeNode], start: int, end: int
    ) -> Section:
        blocks = [(node.type, _plain_block(node)) for node in nodes]
        has_notes = any(
            text.strip() for kind, text in blocks if kind != "heading"
        )
        if released and not has_notes:
            raise ValueError(f"Line {start}: empty release")
        return Section(
            date=released,
            markdown=self._standalone_body(nodes, start, end),
            plain=escape(_join_blocks(blocks)) if has_notes else "",
        )

    def _standalone_body(
        self, nodes: list[SyntaxTreeNode], start: int, end: int
    ) -> str:
        body_lines: list[str] = []
        for node in nodes:
            if node.type == "definition":
                first, last = _line_range(node)
                body_lines.extend(self.lines[start:first])
                start = last
        body_lines.extend(self.lines[start:end])

        used = set()
        retained = set()
        for block in nodes:
            for node in block.walk():
                if node.type in {"link", "image"} and "label" in node.meta:
                    used.add(node.meta["label"])
                elif node.type == "definition" and node is not block:
                    retained.add(node)

        retained_labels = {node.meta["id"] for node in retained}
        ends_in_literal_block = bool(nodes) and nodes[-1].type in {
            "fence",
            "html_block",
        }
        before: list[str] = []
        after: list[str] = []
        for label, definition in self.definitions.items():
            if label not in used or definition in retained:
                continue
            source = self._reference_source(definition)
            # Keep definitions ahead of duplicates or potentially unclosed
            # literal blocks that would otherwise consume them.
            if label in retained_labels or ends_in_literal_block:
                before.append(source)
            else:
                after.append(source)

        body = re.sub(
            r"\A(?:[ \t]*\n)+|(?:\n[ \t]*)+\Z", "", "\n".join(body_lines)
        )
        parts = ("\n".join(before), body, "\n".join(after))
        return "\n\n".join(filter(None, parts))

    def _reference_source(self, node: SyntaxTreeNode) -> str:
        if node.parent is self.root:
            start, end = _line_range(node)
            return "\n".join(self.lines[start:end])

        # A definition in another section's list or quote has container syntax
        # in its source lines; write it as a standalone definition instead.
        destination = node.meta["url"].replace("&", "&amp;")
        result = f"[{node.meta['label']}]: <{destination}>"
        title = (
            node.meta["title"]
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("&", "&amp;")
        )
        if title:
            result += f' "{title}"'
        return result


def _line_range(node: SyntaxTreeNode) -> tuple[int, int]:
    assert node.map is not None
    return node.map


def _release(title: str, line: int) -> tuple[Version, str]:
    match = _RELEASE.fullmatch(title)
    if match is None:
        raise ValueError(f"Line {line}: expected ## [version] - YYYY-MM-DD")
    version, released = match.groups()
    try:
        parsed = Version(version)
    except InvalidVersion as error:
        raise ValueError(
            f"Line {line}: invalid version {version!r}"
        ) from error
    try:
        date.fromisoformat(released)
    except ValueError as error:
        raise ValueError(f"Line {line}: invalid date {released!r}") from error
    return parsed, released


def _plain_block(node: SyntaxTreeNode, depth: int = 0) -> str:
    if node.type in {"fence", "code_block"}:
        return node.content.rstrip("\n") if node.content.strip() else ""
    if node.type in _LISTS:
        bullet = "•" if depth == 0 else "◦"
        items = [
            _join_blocks(
                [
                    (child.type, _plain_block(child, depth + 1))
                    for child in item.children
                ],
                in_list=True,
            )
            for item in node.children
        ]
        return "\n".join(
            indent(f"{bullet} {item}", "  ")[2:] for item in items if item
        )
    if node.type == "blockquote":
        return _join_blocks(
            [
                (child.type, _plain_block(child, depth))
                for child in node.children
            ]
        )
    if node.type in {"heading", "paragraph"}:
        text = _inline_text(node).strip()
        if text and node.type == "heading":
            return f"{text.removesuffix(':')}:"
        return text
    return ""


def _join_blocks(
    blocks: list[tuple[str, str]], *, in_list: bool = False
) -> str:
    parts = []
    previous = ""
    for kind, text in blocks:
        if not text:
            continue
        if parts:
            compact = previous == "heading" or (in_list and kind in _LISTS)
            parts.append("\n" if compact else "\n\n")
        parts.append(text)
        previous = kind
    return "".join(parts)


def _inline_text(node: SyntaxTreeNode) -> str:
    if node.type in {"text", "code_inline"}:
        return node.content
    if node.type == "softbreak":
        return " "
    if node.type == "hardbreak":
        return "\n"
    return "".join(_inline_text(child) for child in node.children)
