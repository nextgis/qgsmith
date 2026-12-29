# SPDX-License-Identifier: GPL-2.0-or-later

import re
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.project.artifact_receipt import regular_file
from qgsmith.infrastructure.filesystem.atomic import Replacement, commit_files

from ._settings_lock import settings_lock

_SECTION = re.compile(rb"\s*\[([^]]+)\]\s*(?:;.*)?")
_GROUP = b"PythonPlugins"
_SUPPORTED_MAJORS = (3, 4)


@dataclass(frozen=True)
class PluginAutoload:
    """Read and update one Python plugin flag in the profile's Qt INI file."""

    path: Path
    package: str

    @classmethod
    def find(
        cls, profile: Path, package: str, *, major: int | None = None
    ) -> "PluginAutoload | None":
        """Find an existing INI or use a verified QGIS major for a new one."""
        paths = tuple(
            path
            for version in _SUPPORTED_MAJORS
            if (
                (path := profile / "QGIS" / f"QGIS{version}.ini").exists()
                or path.is_symlink()
            )
        )
        if len(paths) > 1:
            raise ValueError(f"Multiple QGIS settings files in {profile}")
        if paths:
            return cls(paths[0], package)
        if major in _SUPPORTED_MAJORS:
            return cls(profile / "QGIS" / f"QGIS{major}.ini", package)
        return None

    def enabled(self) -> bool:
        """Return the profile flag, which defaults to false when absent."""
        _, lines, _, entry = self._read()
        return self._value(lines, entry)

    def set_enabled(self, enabled: bool) -> None:
        """Replace only the selected entry while preserving other settings."""
        self._check_path()
        if not self.path.parent.exists() and not enabled:
            return
        self.path.parent.mkdir(exist_ok=True)
        with settings_lock(self.path):
            replacement = self._replacement(enabled)
            if replacement is not None:
                commit_files([replacement])

    def _replacement(self, enabled: bool) -> Replacement | None:
        original, lines, group_end, entry = self._read()
        if self._value(lines, entry) == enabled:
            return None
        end = b"\r\n" if original and b"\r\n" in original else b"\n"
        value = b"true" if enabled else b"false"
        line = self.package.encode("ascii") + b"=" + value
        if entry is not None:
            # Retain the original key spacing and inline Qt comment.
            key, _, old = lines[entry].partition(b"=")
            old_value, delimiter, comment = old.rstrip(b"\r\n").partition(b";")
            ending = old[len(old.rstrip(b"\r\n")) :]
            leading = old_value[: len(old_value) - len(old_value.lstrip())]
            trailing = (
                old_value[len(old_value.rstrip()) :] if delimiter else b""
            )
            lines[entry] = (
                key
                + b"="
                + leading
                + value
                + trailing
                + delimiter
                + comment
                + ending
            )
        else:
            if group_end is None:
                group_end = len(lines)
                line = b"[PythonPlugins]" + end + line
            if group_end and not lines[group_end - 1].endswith(b"\n"):
                lines[group_end - 1] += end
            lines.insert(group_end, line + end)
        return Replacement(self.path, original, b"".join(lines))

    def _read(
        self,
    ) -> tuple[bytes | None, list[bytes], int | None, int | None]:
        self._check_path()
        try:
            original = regular_file(self.path)
        except FileNotFoundError:
            original = None
        lines = (original or b"").splitlines(keepends=True)
        key = self.package.encode("ascii")
        entry = None
        group_end = None
        in_group = False
        for index, line in enumerate(lines):
            header = _SECTION.fullmatch(line.removeprefix(b"\xef\xbb\xbf"))
            if header:
                in_group = header[1] == _GROUP
                if in_group and group_end is not None:
                    raise ValueError(f"Duplicate PythonPlugins in {self.path}")
            if not in_group:
                continue
            group_end = index + 1
            entry = self._find_entry(line, key, index, entry)
        return original, lines, group_end, entry

    def _check_path(self) -> None:
        if self.path.is_symlink() or self.path.resolve() != self.path:
            raise ValueError(f"Unsafe QGIS settings path: {self.path}")

    def _find_entry(
        self, line: bytes, key: bytes, index: int, entry: int | None
    ) -> int | None:
        name, separator, _ = line.partition(b"=")
        if not separator or name.strip() != key:
            return entry
        if entry is not None:
            raise ValueError(f"Duplicate plugin flag in {self.path}")
        return index

    @staticmethod
    def _value(lines: list[bytes], entry: int | None) -> bool:
        if entry is None:
            return False
        raw = lines[entry].partition(b"=")[2].partition(b";")[0]
        value = raw.strip().strip(b'"').lower()
        # Match QVariant's QString-to-bool conversion for a Qt INI value.
        return value not in (b"", b"0", b"false")
