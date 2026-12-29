# SPDX-License-Identifier: GPL-2.0-or-later

from configparser import ConfigParser

import pytest
from tomlkit import dumps, parse

from qgsmith.features.build.metadata import MetadataRenderer
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.migration.metadata import parse_metadata

_METADATA = """\
[general]
name=Quick Maps
description=Map tools
about=First paragraph

    Second paragraph, with 100%% coverage.
version=1.2.0rc1
author=Maps Team
email=maps@example.org
qgisMinimumVersion=3.32.1
"""


def test_migrate_metadata_round_trips_supported_fields(tmp_path):
    extras = """\
qgisMaximumVersion=4.2
experimental=True
hasProcessingProvider=1
server=yes
deprecated=off
supportsQt6=true
category=Vector
icon=icons/plugin.svg
changelog=First release
    More details
tags=maps, terrain
homepage=https://example.org/maps
repository=https://example.org/maps/code
tracker=https://example.org/maps/issues
user_guide=https://example.org/maps/doc
video=https://example.org/maps/video
plugin_dependencies=Tools==1.0,Style Library
Name[pt_BR]=Mapas
description[pt_BR]=Ferramentas
about[pt_BR]=Detalhes
    Mais detalhes.
changelog[pt_BR]=Lançamento
tags[pt_BR]=mapas, terreno
homepage[pt_BR]=https://example.org/mapas%%20br
repository[pt_BR]=https://example.org/mapas/code
tracker[pt_BR]=https://example.org/mapas/issues
user_guide[pt_BR]=https://example.org/mapas/doc
video[pt_BR]=https://example.org/mapas/video
author[pt_BR]=Equipe Mapas
email[pt_BR]=mapas@example.org
video[ru]=https://example.org/maps/ru/video
"""
    source = "src/maps"
    text = "\ufeff" + (_METADATA + extras).replace("\n", "\r\n")
    data, warnings = parse_metadata(text, source)

    assert warnings == []
    assert type(data) is dict
    assert set(data) == {"project", "tool"}
    assert "name" not in data["project"]
    assert data["project"]["authors"] == [
        {"name": "Maps Team", "email": "maps@example.org"}
    ]
    assert data["project"]["keywords"] == ["maps", "terrain"]
    settings = data["tool"]["qgsmith"]
    assert "build" not in settings
    assert settings["experimental"] is True
    assert settings["icon"] == "src/maps/icons/plugin.svg"
    assert settings["requires-qgis"] == ">=3.32.1,<=4.2"
    assert settings["locales"]["pt_BR"]["keywords"] == ["mapas", "terreno"]
    assert settings["locales"]["pt_BR"]["authors"] == [
        {"name": "Equipe Mapas", "email": "mapas@example.org"}
    ]
    assert settings["urls"]["ru"] == {
        "Video": "https://example.org/maps/ru/video"
    }

    icon = tmp_path / settings["icon"]
    icon.parent.mkdir(parents=True)
    icon.touch()
    loaded = parse(dumps(data)).unwrap()
    project = ProjectContext(
        tmp_path,
        "maps",
        tmp_path / source,
        loaded["project"],
        loaded["tool"]["qgsmith"],
    )
    rendered = MetadataRenderer().render(project, strict=True)
    original, actual = ConfigParser(), ConfigParser()
    original.read_string(text.removeprefix("\ufeff"))
    actual.read_string(rendered)
    flags = {"hasprocessingprovider", "server", "deprecated", "supportsqt6"}
    assert set(actual["general"]) == set(original["general"])
    for key in original["general"]:
        if key in flags:
            assert actual["general"].getboolean(key) == original[
                "general"
            ].getboolean(key)
        else:
            assert actual["general"][key] == original["general"][key]
    assert "name[pt_BR]=Mapas" in rendered


def test_partial_localized_authors_follow_changes_to_project_author(tmp_path):
    data, warnings = parse_metadata(
        _METADATA + "experimental=False\nemail[ru]=ru@example.org\n"
        "author[de]=Kartenteam\n",
        ".",
    )
    assert not warnings
    settings = data["tool"]["qgsmith"]
    assert settings["experimental"] is False
    assert settings["locales"] == {
        "ru": {"authors": [{"email": "ru@example.org"}]},
        "de": {"authors": [{"name": "Kartenteam"}]},
    }
    loaded = parse(dumps(data)).unwrap()
    project = ProjectContext(
        tmp_path,
        "maps",
        tmp_path,
        loaded["project"],
        loaded["tool"]["qgsmith"],
    )
    config = ConfigParser()
    config.read_string(MetadataRenderer().render(project))
    general = config["general"]
    assert general["author[ru]"] == "Maps Team"
    assert general["email[de]"] == "maps@example.org"

    project.project_settings["authors"][0].update(
        name="New Team", email="new@example.org"
    )
    config.clear()
    config.read_string(MetadataRenderer().render(project))
    general = config["general"]
    assert general["author[ru]"] == "New Team"
    assert general["email[ru]"] == "ru@example.org"
    assert general["author[de]"] == "Kartenteam"
    assert general["email[de]"] == "new@example.org"
    assert not general.getboolean("experimental")


@pytest.mark.parametrize("maximum", ["", "qgisMaximumVersion=\n"])
def test_default_maximum_and_root_icon(maximum):
    text = _METADATA.replace("1.2.0rc1", "1.2.0")
    data, warnings = parse_metadata(text + maximum + "icon=icon.svg\n", ".")
    assert warnings == []
    settings = data["tool"]["qgsmith"]
    assert settings["requires-qgis"] == ">=3.32.1"
    assert settings["icon"] == "icon.svg"


def test_report_losses_and_keep_representable_values():
    text = (
        _METADATA
        + """\
experimental=maybe
category=Analysis
homepage=https://example.org/legacy%20url
supportsQt6=maybe
plugin_dependencies=Tools,Invalid>=1,Tools==2,Style Library==1.0
custom=value
author[ru]=
description[fr]=
tags[es]=,,
name[pt-BR]=Outro nome
[extra]
value=1
"""
    )
    data, warnings = parse_metadata(text, ".")
    settings = data["tool"]["qgsmith"]
    assert settings["category"] == "Analysis"
    assert settings["metadata"]["extra"] == {"custom": "value"}
    assert data["project"]["urls"]["Homepage"].endswith("legacy%20url")
    assert settings["requires-plugins"] == ["Tools", "Style Library==1.0"]
    assert {"locales", "experimental", "supports-qt6"}.isdisjoint(settings)
    for fragment in (
        "experimental",
        "category",
        "interpolation",
        "supportsqt6",
        "author[ru]",
        "description[fr]",
        "tags[es]",
        "name[pt-BR]",
        "[extra]",
        "Invalid>=1",
        "Tools==2",
    ):
        assert any(fragment in warning for warning in warnings), warnings


def test_mixed_percent_and_interpolation():
    text = _METADATA + "changelog=%(name)s: 20% / 30%% / %%%% / %%% / a%20b\n"
    data, warnings = parse_metadata(text, ".")
    assert data["tool"]["qgsmith"]["changelog"] == (
        "Quick Maps: 20% / 30% / %% / %% / a%20b"
    )
    assert len([w for w in warnings if "changelog" in w]) == 1


def test_resolve_configparser_interpolation():
    text = "[DEFAULT]\nbase = https://example.org\n" + _METADATA
    data, warnings = parse_metadata(text + "homepage=%(base)s/maps\n", ".")
    assert data["project"]["urls"] == {"Homepage": "https://example.org/maps"}
    assert any("[DEFAULT]" in warning for warning in warnings)


def test_ci_issue_references():
    text = _METADATA + "changelog=Changes\n    #123 Fixed maps\n# comment\n"
    data, _ = parse_metadata(text, ".", ci=True)
    assert data["tool"]["qgsmith"]["changelog"] == "Changes\n#123 Fixed maps"


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("[general]", "[plugin]", r"\[general\]"),
        ("[general]", "not an INI header", "metadata.txt"),
        ("name=Quick Maps", "name=", "name"),
        ("name=Quick Maps", "name=Maps\nNAME=Other Maps", "already exists"),
        (
            "description=Map tools",
            "description=First\n    Second",
            "description",
        ),
        ("version=1.2.0rc1", "version=legacy", "version"),
        ("email=maps@example.org", "", "email"),
        ("qgisMinimumVersion=3.32.1", "", "qgisminimumversion"),
        ("3.32.1", "3.32.1,<=4.99", "qgisMinimumVersion"),
        ("3.32.1", "3.32.1\nqgisMaximumVersion=3.31", "requires-qgis"),
    ],
)
def test_invalid_required_fields(old, new, message):
    with pytest.raises(ValueError, match=message):
        parse_metadata(_METADATA.replace(old, new), ".")


@pytest.mark.parametrize("path", ["../icon.svg", "/icon.svg", "C:\\icon.svg"])
def test_reject_unsafe_paths(path):
    with pytest.raises(ValueError, match="icon"):
        parse_metadata(_METADATA + f"icon={path}\n", ".")
    with pytest.raises(ValueError, match="source"):
        parse_metadata(_METADATA, path)
