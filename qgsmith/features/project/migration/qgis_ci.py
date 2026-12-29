# SPDX-License-Identifier: GPL-2.0-or-later

"""Translate qgis-plugin-ci configuration into qgsmith settings."""

from configparser import ConfigParser
from configparser import Error as IniError

import yaml
from tomlkit import parse
from tomlkit.exceptions import TOMLKitError

from qgsmith.features.i18n.config import locale, target_languages

from ..context import validate_package_name
from ..paths import output_path

CONFIG_FILES: tuple[str, ...] = (
    ".qgis-plugin-ci",
    "setup.cfg",
    "pyproject.toml",
)

_SECTION = "qgis-plugin-ci"
_MIGRATED = {
    "project_slug",
    "plugin_path",
    "translation_languages",
    "translation_source_language",
}
_UNSUPPORTED = (
    (
        {"changelog_path", "changelog_include", "changelog_number_of_entries"},
        "Changelog selection and injection were not migrated.",
    ),
    (
        {"i18n_resource_name"},
        "i18n_resource_name was not migrated; review i18n.files for "
        "nonstandard catalog paths.",
    ),
    (
        {
            "i18n_project",
            "transifex_organization",
            "transifex_coordinator",
            "transifex_project",
            "transifex_resource",
        },
        "Transifex integration settings were not migrated.",
    ),
    (
        {
            "github_organization_slug",
            "repository_plugin_id",
            "repository_plugin_url",
            "repository_url",
            "repository_url_raw",
            "create_date",
            "timezone",
        },
        "Publishing and custom repository settings were not migrated.",
    ),
    (
        {"skip_security_rules"},
        "Security check exemptions were not migrated.",
    ),
    (
        {"lrelease_path", "pylupdate_path", "pylupdate5_path", "rcc_path"},
        "Custom Qt executable paths were not migrated.",
    ),
    (
        {"use_project_slug_as_plugin_directory"},
        "The plugin archive directory override was not migrated.",
    ),
)


def parse_qgis_ci(
    files: dict[str, str], *, source_language: str | None = None
) -> tuple[dict, list[str], list[str]]:
    """Return qgsmith sections, migration warnings, and the selected filename.

    Candidates are considered in CONFIG_FILES order without merging. INI and
    TOML files without a qgis-plugin-ci section do not count as configurations.
    Only explicitly configured source paths are emitted. Use the source
    basename when ``project_slug`` is absent. If the basename is unavailable
    (source omitted or equal to ``.``), omit ``project`` and warn.

    :param files: Project-relative filenames and their text. No I/O is done.
    :param source_language: Source language retained by the existing project.
    :return: Empty sections and lists if no configuration exists.
    :raises ValueError: If a candidate needed to select the configuration is
        malformed or the selected configuration has invalid migrated settings.
    """
    warnings: list[str] = []
    candidates = _candidates(files, warnings)
    if not candidates:
        return {}, [], []
    selected, config = candidates[0]
    if source_language is not None and "translation_languages" in config:
        if (
            config.get("translation_source_language", source_language)
            != source_language
        ):
            warnings.append("Kept existing i18n.source-language.")
        config["translation_source_language"] = source_language
    output = _qgsmith_sections(config, selected, warnings)
    ignored = config.keys() - _MIGRATED
    for keys, warning in _UNSUPPORTED:
        if ignored & keys:
            warnings.append(warning)
            ignored -= keys
    if ignored:
        warnings.append(
            "Unrecognized qgis-plugin-ci settings were not migrated."
        )
    return output, warnings, [selected]


def _candidates(
    files: dict[str, str], warnings: list[str]
) -> list[tuple[str, dict]]:
    found = []
    for filename in CONFIG_FILES:
        if filename in files:
            if found:
                _warn_extra(filename, files[filename], found[0][0], warnings)
            elif (
                config := _read_configuration(filename, files[filename])
            ) is not None:
                found.append((filename, config))
    return found


def _warn_extra(
    filename: str, text: str, selected: str, warnings: list[str]
) -> None:
    try:
        if _read_configuration(filename, text) is not None:
            warnings.append(f"Ignored {filename}; using {selected} instead.")
    except ValueError:
        warnings.append(
            f"Could not parse {filename}; using {selected} instead."
        )


def _read_configuration(filename: str, text: str) -> dict | None:
    try:
        if filename == ".qgis-plugin-ci":
            config = yaml.safe_load(text)
        elif filename == "setup.cfg":
            # Do not expand references that may resolve to credentials.
            ini = ConfigParser(interpolation=None)
            ini.read_string(text)
            if not ini.has_section(_SECTION):
                return None
            config = dict(ini.items(_SECTION))
        else:
            tool = parse(text).unwrap().get("tool")
            if not isinstance(tool, dict) or _SECTION not in tool:
                return None
            config = tool[_SECTION]
    except (
        IniError,
        TOMLKitError,
        ValueError,
        yaml.YAMLError,
        RecursionError,
    ):
        raise ValueError(
            f"Invalid qgis-plugin-ci syntax in {filename}."
        ) from None

    if not isinstance(config, dict):
        raise ValueError(f"Expected a qgis-plugin-ci mapping in {filename}.")
    return config


def _qgsmith_sections(
    config: dict, filename: str, warnings: list[str]
) -> dict:
    settings: dict = {}
    result: dict = {"tool": {"qgsmith": settings}}
    source_name = ""
    nested_source = False
    if "plugin_path" in config:
        value = config["plugin_path"]
        try:
            if isinstance(value, str) and ("$" in value or "%" in value):
                raise ValueError("Variable references are not supported")
            source = output_path(value, "plugin_path")
        except ValueError:
            raise ValueError(
                f"Expected a portable relative plugin_path in {filename}."
            ) from None
        source_name = source.name
        nested_source = len(source.parts) > 1
        settings["build"] = {"source": source.as_posix()}

    name = config.get("project_slug", source_name)
    if "project_slug" in config or source_name:
        try:
            if not isinstance(name, str):
                raise ValueError("Project name must be a string")
            validate_package_name(name)
        except ValueError:
            raise ValueError(
                f"Expected a portable project name in {filename}; "
                "set project_slug explicitly if needed."
            ) from None
        result["project"] = {"name": name}
    else:
        warnings.append(
            "No project name could be inferred from qgis-plugin-ci."
        )
    if nested_source or (source_name and source_name != name):
        warnings.append(
            "Review the installed plugin directory name before releasing; "
            "qgis-plugin-ci and qgsmith may choose different names."
        )

    i18n = _translation_settings(config, filename, warnings)
    if i18n:
        settings["i18n"] = i18n
        if "i18n_resource_name" not in config:
            warnings.append(
                "Review i18n.files for existing qgis-plugin-ci catalogs."
            )
    return result


def _translation_settings(
    config: dict, filename: str, warnings: list[str]
) -> dict:
    settings: dict = {}
    if "translation_source_language" in config:
        value = config["translation_source_language"]
        try:
            target_languages([value])
        except ValueError:
            raise ValueError(
                f"Invalid translation_source_language in {filename}."
            ) from None
        settings["source-language"] = value
    if "translation_languages" in config:
        values = config["translation_languages"]
        if filename == "setup.cfg" and isinstance(values, str):
            values = (
                [value.strip() for value in values.split(",")]
                if values
                else []
            )
        try:
            languages = target_languages(values)
        except ValueError:
            raise ValueError(
                f"Invalid translation_languages in {filename}."
            ) from None
        source = locale(settings.get("source-language", "en"))
        targets = [
            language for language in languages if locale(language) != source
        ]
        if len(targets) != len(languages):
            warnings.append(
                "Excluded the source language from translation targets."
            )
        settings["languages"] = targets
    return settings
