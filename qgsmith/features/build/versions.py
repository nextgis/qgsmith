# SPDX-License-Identifier: GPL-2.0-or-later

"""Translate project requirements into QGIS installer metadata."""

import re

from packaging.version import InvalidVersion, Version

from qgsmith.features.project.metadata import MetadataError


def plugin_version(value: str) -> str:
    if not isinstance(value, str) or value.strip() != value:
        raise MetadataError("Expected a version string")
    try:
        Version(value)
    except InvalidVersion as exc:
        raise MetadataError(f"Invalid plugin version: {value!r}") from exc
    return value


def plugin_dependencies(items: list[str]) -> str:
    if not isinstance(items, list):
        raise MetadataError("requires-plugins must be an array")
    result = {}
    for item in items:
        if not isinstance(item, str):
            raise MetadataError("requires-plugins expects strings")
        name, sep, version = item.partition("==")
        name = name.strip()
        if not name or re.search(r"[,<>=!~\r\n]", name) or name in result:
            raise MetadataError(f"Invalid requires-plugins entry: {item!r}")
        result[name] = (
            name + sep + (plugin_version(version.strip()) if sep else "")
        )
    # QGIS 3.32 does not trim names after splitting on commas.
    return ",".join(result.values())


def _segments(value: str) -> list[int]:
    if not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2}){0,2}", value):
        raise MetadataError(f"Invalid requires-qgis version: {value!r}")
    return list(map(int, value.split(".")))


def qgis_bounds(spec: str) -> tuple[str, str]:
    """QGIS expands an omitted patch to 0 for minima and 99 for maxima."""
    if not isinstance(spec, str):
        raise MetadataError("requires-qgis must be a string")
    match = re.fullmatch(
        r"\s*>=\s*([\d.]+)(?:\s*,\s*(<=?)\s*([\d.]+))?\s*", spec
    )
    if not match:
        raise MetadataError(f"Invalid requires-qgis range: {spec!r}")
    low, op, high = match.groups()
    minimum = _segments(low)
    if len(minimum) < 2:
        raise MetadataError("requires-qgis minimum needs major.minor")
    maximum = _segments(high) if high else [minimum[0], 99]
    if op == "<":
        while maximum and maximum[-1] == 0:
            maximum.pop()
        if not maximum:
            raise MetadataError("Empty requires-qgis range")
        maximum[-1] -= 1
        if len(maximum) == 1:
            maximum.append(99)
    if len(maximum) < 2 or minimum + [0] * (3 - len(minimum)) > maximum + [
        99
    ] * (3 - len(maximum)):
        raise MetadataError(f"Invalid requires-qgis bounds: {spec!r}")
    return ".".join(map(str, minimum)), ".".join(map(str, maximum))
