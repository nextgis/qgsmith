# SPDX-License-Identifier: GPL-2.0-or-later

"""Select versioned release notes for QGIS and for publishing a ZIP."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.version import Version

from .context import ProjectContext
from .metadata import markdown_history, metadata_file

PREFIX = "# qgsmith-changelog: "

if TYPE_CHECKING:
    from .changelog import Changelog, Section


@dataclass
class History:
    """Keep the base history authoritative for ordering and locale fallback."""

    root: Path
    files: dict[str, Path]
    limit: str | int

    @classmethod
    def configured(cls, project: ProjectContext) -> History | None:
        settings = project.qgsmith_settings
        config = settings.get("changelog")
        locales = settings.get("locales", {})
        if not isinstance(locales, dict):
            raise ValueError("locales must be a table")
        localized = {
            k: v["changelog"]
            for k, v in locales.items()
            if isinstance(v, dict) and "changelog" in v
        }
        if not markdown_history(config):
            if any(map(markdown_history, localized.values())):
                raise ValueError(
                    "Localized Markdown requires a base Markdown changelog"
                )
            return None
        if (
            set(config) - {"file", "format", "history"}
            or config.get("format", "keep-a-changelog") != "keep-a-changelog"
        ):
            raise ValueError(
                "Expected keep-a-changelog with file and optional history"
            )
        limit = config.get("history", "all")
        if limit not in ("all", "current", "major") and not (
            type(limit) is int and limit > 0
        ):
            raise ValueError(
                "changelog.history: use all, major, current or a positive int"
            )
        files = {
            "": metadata_file(project.root, config.get("file"), "changelog")
        }
        for locale, value in localized.items():
            if not isinstance(value, dict) or set(value) != {"file"}:
                raise ValueError(f"Expected a changelog file for {locale}")
            files[locale] = metadata_file(
                project.root, value["file"], "changelog"
            )
        return cls(project.root, files, limit)

    def marker(self, release: bool) -> str:
        """Record the source even with ZIP comments disabled."""
        return PREFIX + json.dumps([self.files[""].as_posix(), release]) + "\n"

    @staticmethod
    def _read(path: Path) -> Changelog:
        from .changelog import Changelog

        try:
            return Changelog.parse(path.read_text("utf-8-sig"))
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc

    @staticmethod
    def _current(base: Changelog, version: Version) -> Section | None:
        current = base.versions.get(version)
        if (
            current is None
            and version.is_prerelease
            and base.unreleased
            and base.unreleased.plain
        ):
            return base.unreleased
        return current

    @classmethod
    def archive_notes(
        cls,
        plugin: Path,
        text: str,
        version: str,
        fallback: str,
        publishing: bool,
    ) -> str:
        """Resolve Markdown from the unpacked artifact."""
        markers = [
            line[len(PREFIX) :]
            for line in text.split("\n")
            if line.startswith(PREFIX)
        ]
        if not markers:
            return fallback
        info = json.loads(markers[0])
        if (
            len(markers) != 1
            or not isinstance(info, list)
            or len(info) != 2
            or not isinstance(info[1], bool)
        ):
            raise ValueError("Invalid changelog marker")
        path = metadata_file(plugin, info[0], "changelog")
        current = cls._current(cls._read(plugin / path), Version(version))
        if publishing and not info[1]:
            raise ValueError("Run package build --release before publishing")
        if not current and info[1]:
            raise ValueError(f"Missing changelog for {version}")
        return current.markdown if current else ""

    def fields(
        self,
        version: Version,
        release: bool,
        warn: Callable[[str], None] | None,
    ) -> dict[str, str]:
        """Substitute complete translated sections by version."""
        base = self._read(self.root / self.files[""])
        current = self._current(base, version)
        if not current:
            message = f"Missing changelog for {version}"
            if release:
                raise ValueError(message)
            (warn or logging.getLogger(__name__).warning)(message)
        selected = [v for v in base.versions if v <= version]
        if current and current is base.unreleased:
            selected.insert(0, version)
        if self.limit == "current":
            selected = [version] if current else []
        elif self.limit == "major":
            selected = [v for v in selected if v.major == version.major]
        elif isinstance(self.limit, int):
            selected = selected[: self.limit]
        preview = (
            not release
            and base.unreleased
            and base.unreleased.plain
            and current is not base.unreleased
        )
        result = {}
        for locale, path in self.files.items():
            local = self._read(self.root / path) if locale else base
            text = self._render(path, base, local, selected, bool(preview))
            if text:
                result[f"changelog[{locale}]" if locale else "changelog"] = (
                    text
                )
        return result

    @staticmethod
    def _render(
        path: Path,
        base: Changelog,
        local: Changelog,
        selected: list[Version],
        preview: bool,
    ) -> str:
        for v, entry in local.versions.items():
            if v not in base.versions or entry.date != base.versions[v].date:
                raise ValueError(f"{path}: inconsistent version or date: {v}")
        pending = (
            local.unreleased
            if local.unreleased and local.unreleased.plain
            else base.unreleased
        )
        blocks = (
            ["Unreleased\n" + pending.plain] if preview and pending else []
        )
        for v in selected:
            entry = local.versions.get(v) or base.versions.get(v) or pending
            if not entry:
                raise ValueError(f"Missing changelog for {v}")
            date = f" ({entry.date})" if entry.date else ""
            blocks.append(f"{v}{date}\n{entry.plain}")
        return "\n\n".join(blocks)
