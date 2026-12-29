# SPDX-License-Identifier: GPL-2.0-or-later

from __future__ import annotations

import re
from collections import Counter
from string import Formatter
from typing import TYPE_CHECKING

from ..model import Analysis, Location

if TYPE_CHECKING:
    from ..catalogs.reader import Catalog, Entry

_PERCENT = re.compile(
    r"%%|%L?(?:n|[1-9]\d?)|%\([^)]+\)[#0 +\-]*[\d.]*[diouxXeEfFgGcrsa]"
)


class CatalogQuality:
    """Report active translation defects at a single catalog location."""

    def __init__(self, result: Analysis, path: str):
        self.result = result
        self.location = Location(path)

    def inspect(self, catalog: Catalog) -> dict[str, int]:
        """Count all statuses; empty forms also count toward their status."""
        counts = {
            "finished": 0,
            "unfinished": 0,
            "empty": 0,
            "vanished": 0,
            "obsolete": 0,
        }
        for entry in catalog.entries.values():
            status = entry.status
            if status not in counts or status == "empty":
                raise ValueError(f"Unsupported translation status: {status}")
            counts[status] += 1
            if entry.inactive:
                continue
            if not all(entry.translations):
                counts["empty"] += 1
            self._entry(entry, catalog.language)
        return counts

    def _entry(self, entry: Entry, language: str) -> None:
        if entry.plural and len(entry.translations) != form_count(language):
            self.result.issue(
                "I18N007",
                self.location,
                f"Wrong plural count for {entry.key} ({language})",
                "Provide every language form.",
                warning=entry.status != "finished",
            )
        for index, form in enumerate(entry.translations, 1):
            for variant in form.split("❢"):
                if variant or entry.status == "finished":
                    self._form(entry, variant, index)

    def _form(self, entry: Entry, text: str, index: int) -> None:
        try:
            expected = fields(entry.source)
        except ValueError:
            # Unformatted labels may contain literal, unpaired braces.
            matches = (
                not ("{" in entry.source and "}" in entry.source)
                and Counter(_PERCENT.findall(entry.source))
                == Counter(_PERCENT.findall(text))
                and entry.source.count("{") == text.count("{")
                and entry.source.count("}") == text.count("}")
            )
        else:
            try:
                matches = expected == fields(text)
            except ValueError:
                matches = False
        if not matches:
            self.result.issue(
                "I18N007",
                self.location,
                f"Placeholder mismatch in {entry.key}, form {index}",
                "Preserve all format fields and repetitions.",
                warning=entry.status != "finished",
            )
        if structure(entry.source) != structure(text):
            self.result.issue(
                "I18N011",
                self.location,
                f"Markup, newline or mnemonic changed: {entry.key}, "
                f"form {index}",
                "Check the rendered label.",
                warning=True,
            )


def form_count(language: str) -> int:
    code = language.replace("-", "_").split("_")[0].lower()
    if code in {"ja", "ko", "zh", "vi", "th", "id", "tr", "fa", "ms", "hu"}:
        return 1
    if code in {
        "ru",
        "be",
        "uk",
        "pl",
        "cs",
        "sk",
        "lt",
        "lv",
        "ro",
        "sr",
        "hr",
        "bs",
    }:
        return 3
    if code in {"sl", "mt", "gd"}:
        return 4
    if code == "ga":
        return 3
    if code == "ar":
        return 6
    if code in {
        "en",
        "de",
        "es",
        "fr",
        "it",
        "pt",
        "nl",
        "sv",
        "el",
        "da",
        "fi",
        "nb",
        "no",
        "nn",
        "bg",
        "et",
        "ca",
        "he",
        "is",
        "eu",
        "af",
        "hi",
    }:
        return 2
    raise ValueError(f"Unverified plural rules for {language!r}")


def fields(text: str, depth: int = 0) -> Counter[str]:
    if depth > 8:
        raise ValueError("Nested format field limit")
    tokens = Counter(m for m in _PERCENT.findall(text) if m != "%%")
    automatic = 0
    for _, field, spec, conversion in Formatter().parse(text):
        if field is None:
            continue
        if not field or field.startswith((".", "[")):
            field = f"@{automatic}{field}"
            automatic += 1
        tokens[f"{{{field}!{conversion or ''}:{spec or ''}}}"] += 1
        if spec:
            tokens.update(fields(spec, depth + 1))
    return tokens


def structure(text: str) -> tuple:
    return (
        re.findall(r"</?[a-zA-Z][\w-]*", text),
        text.count("\n"),
        text.replace("&&", "").count("&"),
    )
