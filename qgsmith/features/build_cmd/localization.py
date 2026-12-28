"""Read the source fields shared by translation extraction and metadata.txt."""

from pathlib import Path, PureWindowsPath
from typing import Any

from qgsmith.project.context import ProjectContext

from .versions import MetadataError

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


def _text(value: Any, key: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\n" in value
        or "\r" in value
    ):
        raise MetadataError(f"Expected a non-empty single line for {key}")
    return value.strip()


def _file(root: Path, value: str, key: str) -> Path:
    path = Path(_text(value, key))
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
        path = _file(root, value["file"], key)
        value = (root / path).read_text(encoding="utf-8-sig")
    if not isinstance(value, str) or not value.strip():
        raise MetadataError(f"Expected text or a file for {key}")
    return value.strip()


def _translated_fields(root: Path, values: dict) -> dict[str, str]:
    result = {}
    for key, field in TEXT_FIELDS.items():
        if key in values:
            if key in ("about", "changelog"):
                result[field] = _long_text(root, key, values[key])
            else:
                result[field] = _text(values[key], key)
    keywords = values.get("keywords", [])
    if not isinstance(keywords, list):
        raise MetadataError("keywords must be a list")
    if keywords:
        result["tags"] = ", ".join(_text(tag, "keywords") for tag in keywords)
    urls = values.get("urls", {})
    if not isinstance(urls, dict):
        raise MetadataError("urls must be a table")
    for key, field in URL_FIELDS.items():
        if key in urls:
            result[field] = _text(urls[key], key)
    return result


def original_fields(project: ProjectContext) -> dict[str, str]:
    return _translated_fields(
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
        project.root / _file(project.root, value["file"], key)
        for group in groups
        if isinstance(group, dict)
        for key in ("about", "changelog")
        if isinstance(value := group.get(key), dict) and set(value) == {"file"}
    }
