# SPDX-License-Identifier: GPL-2.0-or-later

"""Render QGIS metadata from project settings and translated text."""

import logging
import re
from collections.abc import Callable
from pathlib import Path

from packaging.version import Version

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import (
    TEXT_FIELDS,
    URL_FIELDS,
    MetadataError,
    author_fields,
    metadata_file,
    original_fields,
    single_line,
    translated_fields,
)

from .extra_metadata import ExtraMetadata
from .versions import (
    plugin_dependencies,
    plugin_version,
    qgis_bounds,
)

CATEGORIES = ("Database", "Mesh", "Raster", "Vector", "Web")
FLAGS = {
    "experimental": "experimental",
    "has-processing-provider": "hasProcessingProvider",
    "has-server-interface": "server",
    "deprecated": "deprecated",
    "supports-qt6": "supportsQt6",
}


STANDARD_FIELDS = {
    "author",
    "email",
    "version",
    "qgisminimumversion",
    "qgismaximumversion",
    "category",
    "icon",
    "plugin_dependencies",
    "tags",
    *TEXT_FIELDS.values(),
    *URL_FIELDS.values(),
    *(v.lower() for v in FLAGS.values()),
}


def _locales(
    project: ProjectContext, translations: dict, authors: dict[str, str]
) -> dict[str, str]:
    inline = project.qgsmith_settings.get("locales", {})
    if not isinstance(inline, dict):
        raise MetadataError("locales must be a table")
    urls = project.qgsmith_settings.get("urls", {})
    if not isinstance(urls, dict):
        raise MetadataError("tool.qgsmith.urls must be a table")
    result = {}
    for locale in sorted(set(inline) | set(translations) | set(urls)):
        if not re.fullmatch(r"[a-z]{2,3}(?:_[A-Za-z0-9]+)*", locale):
            raise MetadataError(f"Invalid locale: {locale}")
        fields = _locale_fields(project.root, translations.get(locale, {}))
        fields.update(_locale_fields(project.root, inline.get(locale, {})))
        fields.update(_localized_urls(urls.get(locale, {})))
        if authors.keys() & fields.keys():
            fields = {**authors, **fields}
        for field, text in fields.items():
            result[f"{field}[{locale}]"] = text
    return result


def _locale_fields(root: Path, values: dict) -> dict[str, str]:
    if not isinstance(values, dict) or set(values) - TEXT_FIELDS.keys() - {
        "authors",
        "keywords",
    }:
        raise MetadataError("Invalid localized metadata fields")
    fields = translated_fields(root, values)
    if "authors" in values:
        fields.update(author_fields(values["authors"], partial=True))
    return fields


def _localized_urls(urls: dict) -> dict[str, str]:
    if not isinstance(urls, dict) or set(urls) - URL_FIELDS.keys():
        raise MetadataError("Invalid localized URL fields")
    return {
        URL_FIELDS[key]: single_line(value, key) for key, value in urls.items()
    }


def _check_overrides(settings: dict) -> tuple[set[str], set[str]]:
    checks = settings.get("checks", {})
    if not isinstance(checks, dict) or set(checks) - {"ignore", "error"}:
        raise MetadataError(
            "Expected a tool.qgsmith.checks table with ignore and error"
        )
    groups = {}
    for key in ("ignore", "error"):
        values = checks.get(key, [])
        if not isinstance(values, list) or not all(
            isinstance(item, str) for item in values
        ):
            raise MetadataError(f"checks.{key} must be a list of check names")
        groups[key] = set(values)
        if unknown := groups[key] - {"unknown-category"}:
            raise MetadataError(f"Unknown checks.{key}: {sorted(unknown)}")
    if overlap := groups["ignore"] & groups["error"]:
        raise MetadataError(
            f"Checks cannot be both ignored and errors: {sorted(overlap)}"
        )
    return groups["ignore"], groups["error"]


def icon_path(project: ProjectContext) -> Path:
    """Return the configured icon relative to the Python package."""
    path = project.root / metadata_file(
        project.root, project.qgsmith_settings["icon"], "icon"
    )
    root = project.source_root
    if not path.is_relative_to(root) or not path.resolve().is_relative_to(
        root.resolve()
    ):
        raise MetadataError("Expected icon inside the plugin package")
    return path.relative_to(root)


class MetadataRenderer:
    """Use inline translations in preference to the same catalog fields."""

    def render(
        self,
        project: ProjectContext,
        translations: dict | None = None,
        *,
        strict: bool = False,
        warn: Callable[[str], None] | None = None,
        include_extra: bool = True,
    ) -> str:
        """Render metadata, inheriting missing localized author fields.

        An explicit experimental flag overrides the version-derived default.
        Strict mode promotes unsuppressed warnings to errors.
        """
        settings = project.qgsmith_settings
        data = project.project_settings
        minimum, maximum = qgis_bounds(settings.get("requires-qgis", ""))
        version = plugin_version(data.get("version", ""))
        authors = author_fields(data.get("authors"))
        lines = {
            "version": version,
            "experimental": str(Version(version).is_prerelease),
            **authors,
            "qgisMinimumVersion": minimum,
            "qgisMaximumVersion": maximum,
        }
        lines.update(original_fields(project))
        for key in ("display-name", "description", "about"):
            if key not in settings:
                raise MetadataError(f"Missing tool.qgsmith.{key}")
        ignored, errors = _check_overrides(settings)
        if "category" in settings:
            category = single_line(settings["category"], "category")
            if (
                category not in CATEGORIES
                and "unknown-category" not in ignored
            ):
                message = (
                    f"[unknown-category] {category!r} is outside "
                    f"the documented QGIS categories: {', '.join(CATEGORIES)}"
                )
                if strict or "unknown-category" in errors:
                    raise MetadataError(message)
                (warn or logging.getLogger(__name__).warning)(message)
            lines["category"] = category
        if "icon" in settings:
            lines["icon"] = icon_path(project).as_posix()
        deps = plugin_dependencies(settings.get("requires-plugins", []))
        if deps:
            lines["plugin_dependencies"] = deps
        for key, field in FLAGS.items():
            if key in settings:
                if not isinstance(settings[key], bool):
                    raise MetadataError(f"{key} must be a boolean")
                lines[field] = str(settings[key])
        lines.update(_locales(project, translations or {}, authors))
        if include_extra:
            lines.update(
                ExtraMetadata(project).render(
                    STANDARD_FIELDS.copy(), strict, warn
                )
            )
        return self._serialize(lines)

    @staticmethod
    def _serialize(lines: dict[str, str]) -> str:
        parts = ["[general]"]
        for key, value in lines.items():
            # QGIS reads metadata with ConfigParser interpolation enabled.
            text = (
                value.replace("%", "%%")
                .replace("\r\n", "\n")
                .replace("\r", "\n")
            )
            parts.append(f"{key}=" + text.replace("\n", "\n    "))
        return "\n".join(parts) + "\n"
