# SPDX-License-Identifier: GPL-2.0-or-later

"""Validate the Qt gettext profile and recover developer hints."""

import re
from dataclasses import dataclass
from functools import cached_property

from ..catalogs.reader import Catalog
from ..checks.quality import form_count


@dataclass(frozen=True)
class _PoRecord:
    """Compare logical lines while preserving comment and directive order."""

    number: int
    lines: tuple[str, ...]

    @property
    def source(self) -> str:
        return next((s for s in self.lines if s.startswith("msgid ")), "")

    @property
    def comments(self) -> list[str]:
        return [s for s in self.lines if s.startswith("#")]

    @property
    def hints(self) -> list[str]:
        return [
            line.removeprefix("#.").removeprefix(" ")
            for line in self.lines
            if line.startswith("#.")
            and not line.startswith(("#. ts-id ", "#. ts-context "))
        ]

    def validate(self) -> None:
        if 'msgid_plural ""' in self.lines:
            source = self.source or str(self.number)
            raise ValueError(f"Empty PO msgid_plural for {source}")
        for line in self.comments:
            self._comment(line)

    @classmethod
    def parse(cls, number: int, block: str) -> "_PoRecord":
        if re.search(r"(?m)^[ \t]+#", block):
            raise ValueError("Indented PO metadata cannot be preserved")
        lines: list[str] = []
        for raw in block.split("\n"):
            line = raw.lstrip(" \t")
            previous = lines[-1] if lines else ""
            if (
                line.startswith('"')
                and previous.endswith('"')
                and not previous.startswith("#")
            ):
                lines[-1] = previous[:-1] + line[1:]
            elif line:
                lines.append(line)
        return cls(number, tuple(lines))

    def _comment(self, line: str) -> None:
        if line.startswith("#,"):
            flags = {flag.strip() for flag in line[2:].split(",")}
            unknown = flags - {"fuzzy", "qt-format"}
            if unknown:
                raise ValueError(
                    f"Unknown PO flags in record {self.number}: "
                    f"{sorted(unknown)}"
                )
        elif line != "#" and not line.startswith(("# ", "#.", "#:", "#|")):
            raise ValueError(
                f"Unsupported PO extension in record {self.number}"
            )


@dataclass(frozen=True)
class PoDocument:
    """Validate raw plural directives separately from folded logical records.

    A restored document is compared without first accepting it as a new input.
    This keeps conversion losses distinct from unsupported source metadata.
    """

    data: bytes

    @cached_property
    def text(self) -> str:
        return self.data.decode("utf-8-sig").replace("\r\n", "\n")

    @property
    def notes(self) -> dict[tuple[str, ...], list[str]]:
        result = {}
        for record in self._records[1:]:
            key = tuple(
                line
                for line in record.lines
                if line.startswith(("msgctxt ", "msgid "))
            )
            result[key] = record.comments
        return result

    def validate(self) -> int:
        """Reject unsupported input and return the plural message count."""
        if b"X-Qt-Contexts: true" not in self.data:
            raise ValueError("Expected Qt PO contexts")
        count = self._forms()
        if self._records[0].comments:
            raise ValueError("Cannot preserve PO header comments")
        for record in self._records:
            record.validate()
        return count

    def check_roundtrip(self, restored: bytes, plural_count: int) -> None:
        if plural_count and plural_header(restored) != plural_header(
            self.data
        ):
            raise ValueError("Incompatible PO plural rules")
        returned = PoDocument(restored)._records
        if len(self._records) != len(returned):
            raise ValueError("PO record count changed during conversion")
        for before, after in zip(self._records, returned, strict=True):
            if before.lines != after.lines:
                raise ValueError(
                    f"PO record {before.number} changed during conversion: "
                    f"{before.source}"
                )

    def restore_hints(self, catalog: Catalog) -> bool:
        """Repair folded multiline notes only when association is exact."""
        hints = [record.hints for record in self._records[1:]]
        if not any(len(lines) > 1 for lines in hints):
            return False
        if len(hints) != len(catalog.entries):
            raise ValueError(
                "Cannot associate PO developer comments with messages"
            )
        selector = (
            "extracomment"
            if catalog.root.tag == "TS"
            else "note[@from='developer']"
        )
        for lines, entry in zip(hints, catalog.entries.values(), strict=True):
            if len(lines) < 2:
                continue
            note = entry.element.find(selector)
            joined = "\n".join(lines)
            if note is None or note.text not in ("".join(lines), joined):
                raise ValueError(
                    f"Cannot preserve PO developer comment: {entry.key}"
                )
            note.text = joined
        return True

    def check_whitespace(self) -> None:
        for number, line in enumerate(self.text.splitlines(), 1):
            if line.startswith("# ") and line[2:] != line[2:].strip():
                raise ValueError(
                    "Cannot preserve translator comment whitespace "
                    f"at PO line {number}"
                )

    @cached_property
    def _records(self) -> tuple[_PoRecord, ...]:
        blocks = re.split(r"\n[ \t]*\n+", self.text.strip("\n"))
        return tuple(_PoRecord.parse(i, b) for i, b in enumerate(blocks, 1))

    def _forms(self) -> int:
        records = re.split(r"(?m)^[ \t]*msgid[ \t]+", self.text)[1:]
        if not records:
            raise ValueError("Missing PO header")
        count = 0
        expected = []
        for number, record in enumerate(records, 1):
            plural = re.findall(r"(?m)^[ \t]*msgid_plural\b", record)
            if len(plural) > 1:
                raise ValueError(
                    f"Duplicate msgid_plural in PO record {number}"
                )
            if plural and not expected:
                expected = po_plural_slots(records[0])
            count += len(plural)
            check_po_slots(number, record, expected if plural else ["msgstr"])
        return count


def plural_header(data: bytes) -> str:
    matches = re.findall(
        r'(?m)^[ \t]*"Plural-Forms:\s*([^"\\]+)\\n"', data.decode("utf-8")
    )
    if len(matches) != 1:
        raise ValueError("Missing or unsupported PO Plural-Forms header")
    return "".join(matches[0].split())


def check_po_slots(number: int, record: str, required: list[str]) -> None:
    slots = []
    for line in re.findall(r"(?m)^[ \t]*(msgstr.*)$", record):
        match = re.fullmatch(r'(msgstr(?:\[[0-9]+\])?)[ \t]+".*"[ \t]*', line)
        if not match:
            raise ValueError(f"PO record {number}: invalid msgstr directive")
        slots.append(match[1])
    if slots != required:
        raise ValueError(
            f"PO record {number}: expected {required}, got {slots}"
        )


def po_plural_slots(header: str) -> list[str]:
    languages = re.findall(
        r'(?m)^[ \t]*"X-Language:[ \t]*([^"\\\n]+)\\n"', header
    )
    if len(languages) != 1:
        raise ValueError("Expected one PO X-Language header")
    count = form_count(languages[0].strip())
    rules = plural_header(header.encode("utf-8"))
    if re.findall(r"(?:^|;)nplurals=(\d+);", rules) != [str(count)]:
        raise ValueError("Incompatible PO plural count")
    return [f"msgstr[{index}]" for index in range(count)]
