# SPDX-License-Identifier: GPL-2.0-or-later

"""Read and write QGIS metadata independently of ZIP provenance."""

import re
from collections.abc import Callable
from configparser import BasicInterpolation, ConfigParser, InterpolationError


class MetadataIni(BasicInterpolation):
    """Escape stray percents before resolving standard INI references."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def before_read(self, parser, section, option, value):
        def normalize(match: re.Match) -> str:
            if match[0] != "%":
                return match[0]
            self._warn(option)
            return "%%"

        return re.sub(r"%%|%\([^)]+\)s|%", normalize, value)

    def _warn(self, key: str) -> None:
        message = (
            f"Invalid percent interpolation in metadata.txt field '{key}'; "
            "use '%%' for a literal '%'."
        )
        if message not in self.warnings:
            self.warnings.append(message)

    def read(
        self,
        text: str,
        *,
        ci: bool = False,
        option_name: Callable[[str], str] = str.lower,
    ) -> ConfigParser:
        """Decode fields and warn about unresolved references."""
        self.warnings.clear()
        parser = ConfigParser(
            interpolation=self, comment_prefixes=() if ci else ("#", ";")
        )
        parser.optionxform = option_name
        text = text.removeprefix("\ufeff")
        if ci:
            text = re.sub(r"(?m)^[#;].*$", "", text)
        parser.read_string(text, source="metadata.txt")
        if not parser.has_section("general"):
            raise ValueError("Missing [general] in metadata.txt")
        decoded = ConfigParser(interpolation=None)
        decoded.optionxform = option_name
        decoded.add_section("general")
        for key in parser["general"]:
            try:
                value = parser.get("general", key)
            except InterpolationError:
                self._warn(key)
                value = parser.get("general", key, raw=True).replace("%%", "%")
            decoded.set("general", key, value)
        for section in parser.sections():
            if section != "general":
                self.warnings.append(f"Skipped metadata section [{section}]")
        if parser.defaults():
            self.warnings.append("Flattened inherited metadata from [DEFAULT]")
        return decoded

    @staticmethod
    def serialize(lines: dict[str, str]) -> str:
        """Escape literal percent signs once for QGIS ConfigParser readers."""
        parts = ["[general]"]
        for key, value in lines.items():
            text = (
                value.replace("%", "%%")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
            parts.append(f"{key}=" + text.replace("\n", "\n    "))
        return "\n".join(parts) + "\n"
