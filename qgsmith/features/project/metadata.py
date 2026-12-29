# SPDX-License-Identifier: GPL-2.0-or-later

"""Read the source fields shared by translation extraction and metadata.txt."""

from pathlib import Path, PureWindowsPath
from typing import Any

from .context import ProjectContext


class MetadataError(RuntimeError):
    """A project value cannot be represented in QGIS metadata."""


URL_FIELDS = {
    "Homepage": "homepage",
    "Repository": "repository",
    "Issues": "tracker",
    "Documentation": "user_guide",
    "Video": "video",
}
TEXT_FIELDS = {
    "display-name": "name",
    "description": "description",
    "about": "about",
    "changelog": "changelog",
}


def single_line(value: Any, key: str) -> str:
    """Read a required single-line metadata value."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\n" in value
        or "\r" in value
    ):
        raise MetadataError(f"Expected a non-empty single line for {key}")
    return value.strip()


def author_fields(authors: object, *, partial: bool = False) -> dict[str, str]:
    """Map the first author to QGIS fields, allowing partial locale entries."""
    key = "localized authors" if partial else "project.authors"
    if (
        not isinstance(authors, list)
        or not authors
        or not isinstance(authors[0], dict)
    ):
        raise MetadataError(f"Expected {key}")
    author = authors[0]
    fields = {}
    for member, field in (("name", "author"), ("email", "email")):
        if not partial or member in author:
            fields[field] = single_line(author.get(member), f"{key}.{member}")
    if not fields:
        raise MetadataError(f"Expected name or email in {key}")
    return fields


def metadata_file(root: Path, value: str, key: str) -> Path:
    """Resolve an existing metadata input relative to the project root."""
    path = Path(single_line(value, key))
    windows = PureWindowsPath(value)
    if windows.anchor or ".." in windows.parts or "\\" in value:
        raise MetadataError(f"{key} requires a relative path: {value}")
    source = root / path
    if (
        not source.resolve().is_relative_to(root.resolve())
        or not source.is_file()
    ):
        raise MetadataError(f"Invalid or missing {key} file: {value}")
    return path


def _long_text(root: Path, key: str, value: Any) -> str:
    if isinstance(value, dict) and set(value) == {"file"}:
        path = metadata_file(root, value["file"], key)
        value = (root / path).read_text(encoding="utf-8-sig")
    if not isinstance(value, str) or not value.strip():
        raise MetadataError(f"Expected text or a file for {key}")
    return value.strip()


def markdown_history(value: object) -> bool:
    """Recognize explicitly configured structured release notes."""
    return isinstance(value, dict) and (
        bool(value.keys() & {"format", "history"})
        or str(value.get("file", "")).lower().endswith(".md")
    )


def translated_fields(root: Path, values: dict) -> dict[str, str]:
    """Read translatable metadata fields, including file-backed text."""
    result = {}
    for key, field in TEXT_FIELDS.items():
        if key in values:
            if key == "changelog" and markdown_history(values[key]):
                continue
            if key in ("about", "changelog"):
                result[field] = _long_text(root, key, values[key])
            else:
                result[field] = single_line(values[key], key)
    keywords = values.get("keywords", [])
    if not isinstance(keywords, list):
        raise MetadataError("keywords must be a list")
    if keywords:
        result["tags"] = ", ".join(
            single_line(tag, "keywords") for tag in keywords
        )
    urls = values.get("urls", {})
    if not isinstance(urls, dict):
        raise MetadataError("urls must be a table")
    for key, field in URL_FIELDS.items():
        if key in urls:
            result[field] = single_line(urls[key], key)
    return result


def original_fields(project: ProjectContext) -> dict[str, str]:
    """Read the source text and URLs shared by extraction and rendering."""
    return translated_fields(
        project.root,
        {
            **project.qgsmith_settings,
            "urls": project.project_settings.get("urls", {}),
            "keywords": project.project_settings.get("keywords", []),
        },
    )


def metadata_files(project: ProjectContext) -> set[Path]:
    """List project and inline locale files read to render metadata."""
    settings = project.qgsmith_settings
    locales = settings.get("locales", {})
    groups = [
        settings,
        *(locales.values() if isinstance(locales, dict) else ()),
    ]
    return {
        project.root / metadata_file(project.root, value["file"], key)
        for group in groups
        if isinstance(group, dict)
        for key in ("about", "changelog")
        if isinstance(value := group.get(key), dict) and "file" in value
    }
