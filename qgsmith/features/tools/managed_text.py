# SPDX-License-Identifier: GPL-2.0-or-later

"""Managed text block support for configuration files."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ManagedTextBlock:
    """Replace one delimited block while preserving surrounding text."""

    name: str

    @property
    def start_marker(self) -> str:
        """Return the marker that opens the managed block."""
        return f"# >>> {self.name} >>>"

    @property
    def end_marker(self) -> str:
        """Return the marker that closes the managed block."""
        return f"# <<< {self.name} <<<"

    def replace(self, existing_content: str, managed_content: str) -> str:
        """Return content with this block appended or replaced exactly once."""
        block = f"{self.start_marker}\n{managed_content}\n{self.end_marker}\n"
        start = existing_content.find(self.start_marker)
        end = existing_content.find(self.end_marker)
        if start < 0 and end < 0:
            return self._append(existing_content, block)
        if (
            start < 0
            or end < start
            or existing_content.count(self.start_marker) != 1
            or existing_content.count(self.end_marker) != 1
        ):
            raise ValueError(f"Malformed managed block '{self.name}'")
        end += len(self.end_marker)
        prefix = existing_content[:start].rstrip()
        suffix = existing_content[end:].lstrip("\n")
        return self._join(prefix, block.rstrip(), suffix)

    @staticmethod
    def _append(existing_content: str, block: str) -> str:
        return ManagedTextBlock._join(
            existing_content.rstrip(), block.rstrip(), ""
        )

    @staticmethod
    def _join(prefix: str, block: str, suffix: str) -> str:
        parts = [part for part in (prefix, block, suffix) if part]
        return "\n\n".join(parts) + "\n"
