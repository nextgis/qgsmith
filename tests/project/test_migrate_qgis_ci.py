# SPDX-License-Identifier: GPL-2.0-or-later

import json
import traceback

import pytest
from tomlkit import dumps

from qgsmith.features.i18n.config import project_config
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.project.migration.qgis_ci import (
    CONFIG_FILES,
    parse_qgis_ci,
)


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        (
            ".qgis-plugin-ci",
            """\
plugin_path: qgis_plugin_CI_testing
github_organization_slug: qgis
project_slug: qgis_plugin_ci_testing
create_date: 1985-07-21
skip_security_rules:
  - B311
  - KeywordDetector
""",
        ),
        (
            "setup.cfg",
            """\
[qgis-plugin-ci]
create_date = 1985-07-21
plugin_path = qgis_plugin_CI_testing
github_organization_slug = qgis
project_slug = qgis_plugin_ci_testing
skip_security_rules = B311, KeywordDetector
""",
        ),
        (
            "pyproject.toml",
            """\
[tool.qgis-plugin-ci]
plugin_path = "qgis_plugin_CI_testing"
github_organization_slug = "qgis"
project_slug = "qgis_plugin_ci_testing"
skip_security_rules = ["B311", "KeywordDetector"]
""",
        ),
    ],
)
def test_upstream_fixture_formats(filename, text):
    sections, warnings, used = parse_qgis_ci({filename: text})

    assert sections == {
        "project": {"name": "qgis_plugin_ci_testing"},
        "tool": {"qgsmith": {"build": {"source": "qgis_plugin_CI_testing"}}},
    }
    assert used == [filename]
    assert any("Publishing" in warning for warning in warnings)
    assert any("Security check exemptions" in warning for warning in warnings)
    assert any("installed plugin directory" in warning for warning in warnings)


@pytest.mark.parametrize(
    "files",
    [
        {},
        {".qgis-plugin-ci.yml": "plugin_path: ignored"},
        {
            "setup.cfg": "[metadata]\nname = unrelated\n",
            "pyproject.toml": "[project]\nname = 'unrelated'\n",
            "subdir/.qgis-plugin-ci": "plugin_path: ignored",
        },
    ],
)
def test_returns_no_result_without_configuration(files):
    assert parse_qgis_ci(files) == ({}, [], [])


def test_uses_one_configuration_in_declared_order():
    files = {
        "pyproject.toml": "[tool.qgis-plugin-ci]\nproject_slug = 'toml'",
        "setup.cfg": "[qgis-plugin-ci]\nproject_slug = ini",
        ".qgis-plugin-ci": "plugin_path: yaml",
    }
    assert CONFIG_FILES == (".qgis-plugin-ci", "setup.cfg", "pyproject.toml")
    for selected, name in zip(
        CONFIG_FILES, ("yaml", "ini", "toml"), strict=True
    ):
        result, warnings, used = parse_qgis_ci(files)

        assert result["project"] == {"name": name}
        assert used == [selected]
        assert len(warnings) == len(files) - 1
        assert all(selected in warning for warning in warnings)
        expected = {"build": {"source": "yaml"}} if name == "yaml" else {}
        assert result["tool"]["qgsmith"] == expected
        del files[selected]


def test_skips_unrelated_ini_and_keeps_source_unset():
    sections, warnings, used = parse_qgis_ci(
        {
            "setup.cfg": "[metadata]\nname = unrelated",
            "pyproject.toml": "[tool.qgis-plugin-ci]\nproject_slug = 'maps'",
        }
    )
    assert sections == {"project": {"name": "maps"}, "tool": {"qgsmith": {}}}
    assert not warnings
    assert used == ["pyproject.toml"]


def test_does_not_replace_selected_config_with_malformed_lower_priority_file():
    sections, warnings, used = parse_qgis_ci(
        {".qgis-plugin-ci": "plugin_path: maps", "setup.cfg": "[unclosed"}
    )
    assert sections["project"] == {"name": "maps"}
    assert used == [".qgis-plugin-ci"]
    assert len(warnings) == 1
    assert "Could not parse setup.cfg" in warnings[0]


def test_changelog_only_configuration_does_not_invent_a_name_or_source():
    sections, warnings, used = parse_qgis_ci(
        {".qgis-plugin-ci": "changelog_path: history.md"}
    )

    assert sections == {"tool": {"qgsmith": {}}}
    assert used == [".qgis-plugin-ci"]
    assert any("No project name" in warning for warning in warnings)
    assert any("Changelog" in warning for warning in warnings)


def test_explicit_project_root_source_is_preserved():
    result, _, _ = parse_qgis_ci(
        {".qgis-plugin-ci": "project_slug: maps\nplugin_path: ./"}
    )
    assert result["tool"]["qgsmith"]["build"] == {"source": "."}


def test_source_language_is_not_a_translation_target():
    text = "plugin_path: maps\ntranslation_languages: [en, fr]"
    sections, warnings, _ = parse_qgis_ci({".qgis-plugin-ci": text})
    assert sections["tool"]["qgsmith"]["i18n"] == {"languages": ["fr"]}
    assert any(
        "Excluded the source language" in warning for warning in warnings
    )


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        (
            ".qgis-plugin-ci",
            """\
plugin_path: ./src/maps/
translation_source_language: en_GB
translation_languages: [fr, pt_BR]
""",
        ),
        (
            "setup.cfg",
            """\
[qgis-plugin-ci]
plugin_path = src/maps
translation_source_language = en_GB
translation_languages = fr,
                        pt_BR
""",
        ),
        (
            "pyproject.toml",
            """\
[tool.qgis-plugin-ci]
plugin_path = "src/maps"
translation_source_language = "en_GB"
translation_languages = ["fr", "pt_BR"]
""",
        ),
    ],
)
def test_generated_output_loads_through_qgsmith(filename, text, tmp_path):
    sections, warnings, used = parse_qgis_ci({filename: text})
    assert sections == {
        "project": {"name": "maps"},
        "tool": {
            "qgsmith": {
                "build": {"source": "src/maps"},
                "i18n": {
                    "source-language": "en_GB",
                    "languages": ["fr", "pt_BR"],
                },
            }
        },
    }
    assert used == [filename]
    assert any("i18n.files" in warning for warning in warnings)

    (tmp_path / "pyproject.toml").write_text(dumps(sections), encoding="utf-8")
    context = ProjectLocator().at(tmp_path)
    assert context.package_name == "maps"
    assert context.source_root == tmp_path / "src/maps"
    translations = project_config(context)
    assert translations.language == "en_GB"
    assert translations.domains[""].languages == ("fr", "pt_BR")


@pytest.mark.parametrize(
    "path",
    [
        None,
        123,
        "",
        "../plugin",
        "src/../plugin",
        "/outside",
        "C:outside",
        "C:/outside",
        "\\\\server\\share",
        "src\\plugin",
        "src/con.txt",
        "src/*.py",
        "src/\x00plugin",
        "${TOKEN}",
        "%(secret)s",
    ],
)
def test_rejects_nonportable_paths(path):
    text = f"plugin_path: {json.dumps(path)}\nproject_slug: maps"

    with pytest.raises(ValueError, match="portable relative plugin_path"):
        parse_qgis_ci({".qgis-plugin-ci": text})


@pytest.mark.parametrize(
    ("filename", "text", "message"),
    [
        (".qgis-plugin-ci", "", "mapping"),
        (".qgis-plugin-ci", "[maps]", "mapping"),
        (".qgis-plugin-ci", "plugin_path: [", "syntax"),
        (".qgis-plugin-ci", "project_slug: ../maps", "project name"),
        (".qgis-plugin-ci", "project_slug: 123", "project name"),
        (
            ".qgis-plugin-ci",
            "translation_languages: [fr, FR]",
            "translation_languages",
        ),
        (
            ".qgis-plugin-ci",
            "translation_source_language: false",
            "translation_source_language",
        ),
        ("setup.cfg", "[qgis-plugin-ci", "syntax"),
        ("pyproject.toml", "[tool.qgis-plugin-ci", "syntax"),
        ("pyproject.toml", "[tool]\nqgis-plugin-ci = 'maps'", "mapping"),
    ],
)
def test_rejects_malformed_configuration(filename, text, message):
    with pytest.raises(ValueError, match=message):
        parse_qgis_ci({filename: text})


def test_omits_secret_values_and_unrecognized_keys_from_output():
    sections, warnings, used = parse_qgis_ci(
        {
            ".qgis-plugin-ci": """\
plugin_path: maps
repository_plugin_url: https://person:do-not-print@example.test/path
transifex_token: do-not-print
i18n_resource_name: do-not-print
changelog_include: false
lrelease_path: /opt/do-not-print
use_project_slug_as_plugin_directory: true
do-not-print: do-not-print
"""
        }
    )

    assert "do-not-print" not in repr((sections, warnings, used))
    assert any("Unrecognized" in warning for warning in warnings)
    assert any("i18n_resource_name" in warning for warning in warnings)
    assert any("Changelog" in warning for warning in warnings)
    assert any("Qt executable" in warning for warning in warnings)
    assert any("archive directory override" in warning for warning in warnings)


@pytest.mark.parametrize(
    ("filename", "text"),
    [
        (".qgis-plugin-ci", "token: [do-not-print"),
        ("setup.cfg", "[qgis-plugin-ci]\ntoken do-not-print\n"),
        ("pyproject.toml", "[tool.qgis-plugin-ci]\ntoken = do-not-print"),
        (".qgis-plugin-ci", "plugin_path: ../do-not-print"),
        (".qgis-plugin-ci", "project_slug: 'do-not-print @'"),
        (".qgis-plugin-ci", "translation_languages: [do-not-print]"),
    ],
)
def test_invalid_input_is_not_echoed_in_formatted_errors(filename, text):
    with pytest.raises(ValueError) as error:
        parse_qgis_ci({filename: text})

    assert "do-not-print" not in "".join(
        traceback.format_exception(error.value)
    )
