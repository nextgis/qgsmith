# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path


class TargetIndex:
    """Detect overlapping plugin files before any output is written."""

    def __init__(self) -> None:
        self._files: dict[tuple[str, ...], tuple[Path, str]] = {}
        self._directories: dict[tuple[str, ...], tuple[Path, str]] = {}

    def add(self, target: Path, origin: str, *, repeat: bool = False) -> None:
        """Register a file; optionally allow identical explicit inclusions."""
        key = tuple(part.casefold() for part in target.parts)
        existing = self._files.get(key)
        if repeat and existing == (target, origin):
            return
        conflict = existing or self._directories.get(key)
        for size in range(1, len(key)):
            parent = key[:size]
            conflict = conflict or self._files.get(parent)
            self._directories.setdefault(parent, (target, origin))
        if conflict:
            other, previous = conflict
            raise ValueError(
                f"Output conflict at {target} with {other}: "
                f"{previous} and {origin}"
            )
        self._files[key] = (target, origin)
