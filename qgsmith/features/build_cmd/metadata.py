"""Render QGIS metadata from project settings and translated text."""

import logging
import re
from pathlib import Path

from qgsmith.project.context import ProjectContext

from .localization import (
    TEXT_FIELDS,
    URL_FIELDS,
    _file,
    _text,
    _translated_fields,
    original_fields,
)
from .versions import (
    MetadataError,
    plugin_dependencies,
    plugin_version,
    qgis_bounds,
)

CATEGORIES = ("Database", "Mesh", "Raster", "Vector", "Web")
FLAGS = {
    "has-processing-provider": "hasProcessingProvider",
    "has-server-interface": "server",
    "experimental": "experimental",
    "deprecated": "deprecated",
    "supports-qt6": "supportsQt6",
}


def _locales(project: ProjectContext, translations: dict) -> dict[str, str]:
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
        for field, text in fields.items():
            result[f"{field}[{locale}]"] = text
    return result


def _locale_fields(root: Path, values: dict) -> dict[str, str]:
    if not isinstance(values, dict) or set(values) - TEXT_FIELDS.keys() - {
        "keywords",
    }:
        raise MetadataError("Invalid localized metadata fields")
    return _translated_fields(root, values)


def _localized_urls(urls: dict) -> dict[str, str]:
    if not isinstance(urls, dict) or set(urls) - URL_FIELDS.keys():
        raise MetadataError("Invalid localized URL fields")
    return {URL_FIELDS[key]: _text(value, key) for key, value in urls.items()}


def _ignored_checks(settings: dict) -> set[str]:
    checks = settings.get("checks", {})
    if not isinstance(checks, dict) or set(checks) - {"ignore"}:
        raise MetadataError("Expected a tool.qgsmith.checks table with ignore")
    ignored = checks.get("ignore", [])
    if not isinstance(ignored, list) or not all(
        isinstance(item, str) for item in ignored
    ):
        raise MetadataError("checks.ignore must be a list of check names")
    unknown = set(ignored) - {"unknown-category"}
    if unknown:
        raise MetadataError(f"Unknown checks.ignore: {sorted(unknown)}")
    return set(ignored)


class MetadataRenderer:
    """Use inline translations in preference to the same catalog fields."""

    def render(
        self, project: ProjectContext, translations: dict | None = None
    ) -> str:
        settings = project.qgsmith_settings
        data = project.project_settings
        minimum, maximum = qgis_bounds(settings.get("requires-qgis", ""))
        version = plugin_version(data.get("version", ""))
        authors = data.get("authors")
        if (
            not isinstance(authors, list)
            or not authors
            or not isinstance(authors[0], dict)
        ):
            raise MetadataError("Expected project.authors")
        lines = {
            "version": version,
            "author": _text(authors[0].get("name"), "authors.name"),
            "email": _text(authors[0].get("email"), "authors.email"),
            "qgisMinimumVersion": minimum,
            "qgisMaximumVersion": maximum,
        }
        lines.update(original_fields(project))
        for key in ("display-name", "description", "about"):
            if key not in settings:
                raise MetadataError(f"Missing tool.qgsmith.{key}")
        ignored = _ignored_checks(settings)
        if "category" in settings:
            category = _text(settings["category"], "category")
            if (
                category not in CATEGORIES
                and "unknown-category" not in ignored
            ):
                logging.getLogger(__name__).warning(
                    "[unknown-category] %r is outside the documented QGIS "
                    "categories: %s",
                    category,
                    ", ".join(CATEGORIES),
                )
            lines["category"] = category
        if "icon" in settings:
            lines["icon"] = _file(
                project.source_root, settings["icon"], "icon"
            ).as_posix()
        deps = plugin_dependencies(settings.get("requires-plugins", []))
        if deps:
            lines["plugin_dependencies"] = deps
        for key, field in FLAGS.items():
            if key in settings:
                if not isinstance(settings[key], bool):
                    raise MetadataError(f"{key} must be a boolean")
                lines[field] = str(settings[key])
        lines.update(_locales(project, translations or {}))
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
