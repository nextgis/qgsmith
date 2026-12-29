# SPDX-License-Identifier: GPL-2.0-or-later

"""Convert QGIS metadata.txt into qgsmith project settings."""

import re
from configparser import ConfigParser, Error, InterpolationError
from pathlib import Path

from packaging.version import Version

from qgsmith.features.build.metadata import CATEGORIES, FLAGS, STANDARD_FIELDS
from qgsmith.features.build.versions import (
    plugin_dependencies,
    plugin_version,
    qgis_bounds,
)
from qgsmith.features.project.metadata import (
    TEXT_FIELDS,
    URL_FIELDS,
    MetadataError,
    single_line,
)
from qgsmith.features.project.paths import relative_path

_TEXT_KEYS = {field: key for key, field in TEXT_FIELDS.items()}
_URL_KEYS = {field: key for key, field in URL_FIELDS.items()}
_CONTENT_KEYS = {**_TEXT_KEYS, **_URL_KEYS, "tags": "keywords"}
_AUTHOR_KEYS = {"author": "name", "email": "email"}
_FLAG_KEYS = {field.lower(): key for key, field in FLAGS.items()}
_REQUIRED = (
    "name",
    "description",
    "about",
    "version",
    "author",
    "email",
    "qgisminimumversion",
)


def parse_metadata(
    text: str, source: str, *, ci: bool = False
) -> tuple[dict, list[str]]:
    """Return pyproject settings and warnings from QGIS metadata, without I/O.

    :param text: Contents of metadata.txt, optionally starting with a BOM.
    :param source: Project-relative POSIX path to the plugin package, or '.'.
    :param ci: Preserve indented issue references in qgis-plugin-ci values.
    :return: Project and tool.qgsmith tables, plus descriptions of any losses
        or metadata that needs review. The caller supplies the package name
        and build source and verifies that the icon file exists.
    :raises ValueError: The input cannot supply valid required settings, or
        the source or icon path is invalid.
    """
    package = relative_path(source, "source")
    fields, warnings = _read_fields(text, ci)
    for field in _REQUIRED:
        if not fields.get(field):
            raise ValueError(f"Missing required metadata field: {field}")

    try:
        version = plugin_version(fields.pop("version"))
        author = single_line(fields.pop("author"), "author")
        email = single_line(fields.pop("email"), "email")
        minimum = fields.pop("qgisminimumversion")
        maximum = fields.pop("qgismaximumversion", "")
        if not re.fullmatch(r"[0-9.]+", minimum):
            raise ValueError(f"Invalid qgisMinimumVersion: {minimum!r}")
        if maximum and not re.fullmatch(r"[0-9.]+", maximum):
            raise ValueError(f"Invalid qgisMaximumVersion: {maximum!r}")
        requires_qgis = f">={minimum}"
        if maximum:
            requires_qgis += f",<={maximum}"
        qgis_bounds(requires_qgis)
    except MetadataError as exc:
        raise ValueError(str(exc)) from exc

    project = {
        "version": version,
        "authors": [{"name": author, "email": email}],
    }
    settings = {"requires-qgis": requires_qgis}
    if not fields.get("experimental") and Version(version).is_prerelease:
        warnings.append(
            "qgsmith marks prerelease plugin versions experimental."
        )
    for option, value in fields.items():
        try:
            _set_field(project, settings, option, value, package, warnings)
        except MetadataError as exc:
            if option in _REQUIRED:
                raise ValueError(str(exc)) from exc
            warnings.append(f"Skipped metadata field {option}: {exc}")

    return {"project": project, "tool": {"qgsmith": settings}}, warnings


def _option_name(option: str) -> str:
    # ConfigParser folds keys by default, but the renderer needs locale case.
    field, separator, suffix = option.partition("[")
    if not separator and field.lower() not in STANDARD_FIELDS:
        return option
    return field.lower() + separator + suffix


def _read_fields(text: str, ci: bool) -> tuple[dict[str, str], list[str]]:
    parser = ConfigParser(comment_prefixes=() if ci else ("#", ";"))
    if ci:
        text = re.sub(r"(?m)^[#;].*$", "", text.removeprefix("\ufeff"))
    parser.optionxform = _option_name
    try:
        parser.read_string(text.removeprefix("\ufeff"), source="metadata.txt")
    except Error as exc:
        raise ValueError(str(exc)) from exc
    if not parser.has_section("general"):
        raise ValueError("Missing [general] in metadata.txt")

    warnings = [
        f"Skipped metadata section [{section}]"
        for section in parser.sections()
        if section != "general"
    ]
    if parser.defaults():
        warnings.append("Flattened inherited metadata from [DEFAULT]")

    fields = {}
    lowercase_keys = set()
    for key in parser["general"]:
        # QGIS folds the entire key, including the locale suffix.
        if key.lower() in lowercase_keys:
            raise ValueError(f"Duplicate metadata field: {key}")
        lowercase_keys.add(key.lower())
        fields[key] = _read_value(parser, key, warnings)
    return fields, warnings


def _read_value(parser: ConfigParser, key: str, warnings: list[str]) -> str:
    try:
        return parser.get("general", key)
    except InterpolationError:
        warnings.append(
            f"Preserved invalid percent interpolation literally in {key}"
        )
        return parser.get("general", key, raw=True).replace("%%", "%")


def _set_field(
    project: dict,
    settings: dict,
    option: str,
    value: str,
    package: Path,
    warnings: list[str],
) -> None:
    field, bracket, locale = option.partition("[")
    if bracket:
        _set_localized(settings, field, locale, value)
    elif field in _CONTENT_KEYS:
        _set_content(project, settings, field, value)
    else:
        _set_option(settings, field, value, package, warnings)


def _set_content(
    project: dict, settings: dict, field: str, value: str
) -> None:
    if not value:
        return
    content = _content_value(field, value)
    key = _CONTENT_KEYS[field]
    if field in _URL_KEYS:
        project.setdefault("urls", {})[key] = content
    elif field == "tags":
        project[key] = content
    else:
        settings[key] = content


def _content_value(field: str, value: str) -> str | list[str]:
    if field == "tags":
        tags = [
            single_line(tag, field) for tag in value.split(",") if tag.strip()
        ]
        if not tags:
            raise MetadataError("expected at least one tag")
        return tags
    if field in {"about", "changelog"}:
        return value.strip()
    return single_line(value, field)


def _set_localized(
    settings: dict, field: str, suffix: str, value: str
) -> None:
    match = re.fullmatch(r"([a-z]{2,3}(?:_[A-Za-z0-9]+)*)\]", suffix)
    if match is None:
        raise MetadataError("invalid locale for qgsmith")
    if field not in _CONTENT_KEYS and field not in _AUTHOR_KEYS:
        raise MetadataError("unsupported localized field")
    if not value:
        raise MetadataError("empty localized field")
    content = _content_value(field, value)
    table = "urls" if field in _URL_KEYS else "locales"
    localized = settings.setdefault(table, {}).setdefault(match[1], {})
    if field in _AUTHOR_KEYS:
        localized.setdefault("authors", [{}])[0][_AUTHOR_KEYS[field]] = content
    else:
        localized[_CONTENT_KEYS[field]] = content


def _set_option(
    settings: dict,
    field: str,
    value: str,
    package: Path,
    warnings: list[str],
) -> None:
    if field in _FLAG_KEYS:
        if not value:
            return
        flag = ConfigParser.BOOLEAN_STATES.get(value.lower())
        if flag is None:
            raise MetadataError("expected a boolean")
        settings[_FLAG_KEYS[field]] = flag
    elif field == "category":
        if value:
            settings["category"] = single_line(value, field)
            if value not in CATEGORIES:
                warnings.append(
                    f"Preserved custom category {value!r}; qgsmith rejects "
                    "it in strict mode."
                )
    elif field == "icon":
        if value:
            icon = relative_path(value, "icon")
            if not icon.parts:
                raise ValueError("Expected an icon path inside the plugin")
            path = (package / icon).as_posix()
            if path != path.strip():
                raise ValueError(f"Icon path has outer whitespace: {path!r}")
            settings["icon"] = path
    elif field == "plugin_dependencies":
        dependencies = _dependencies(value, warnings)
        if dependencies:
            settings["requires-plugins"] = dependencies
    elif re.fullmatch(r"[a-zA-Z_][\w.-]*", field) and value:
        extra = settings.setdefault("metadata", {}).setdefault("extra", {})
        literal = single_line(value, field)
        extra[field] = literal.replace("{", "{{").replace("}", "}}")
    else:
        raise MetadataError("unsupported field")


def _dependencies(value: str, warnings: list[str]) -> list[str]:
    dependencies: dict[str, str] = {}
    for item in value.split(",") if value else ():
        try:
            dependency = plugin_dependencies([item])
            name = dependency.partition("==")[0]
            if name in dependencies:
                raise MetadataError("duplicate plugin name")
        except MetadataError as exc:
            warnings.append(f"Skipped dependency {item!r}: {exc}")
        else:
            dependencies[name] = dependency
    return list(dependencies.values())
