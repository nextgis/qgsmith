# SPDX-License-Identifier: GPL-2.0-or-later

import shutil
import subprocess
from configparser import ConfigParser
from zipfile import ZipFile

import pytest

from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.build.metadata import MetadataRenderer
from qgsmith.features.build.versions import qgis_bounds
from qgsmith.features.i18n.compilation.compiler import analyze_delivery
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import MetadataError


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "maps"
    root.mkdir()
    (root / "__init__.py").touch()
    return ProjectContext(
        tmp_path,
        "maps",
        root,
        {
            "version": "1.2.0rc1",
            "authors": [{"name": "Maps", "email": "map@example.org"}],
            "urls": {"Homepage": "https://example.org/maps"},
        },
        {
            "description": "Map",
            "about": "Map details",
            "display-name": "Maps",
            "requires-qgis": ">=3.32,<5",
        },
    )


def test_extra_metadata(project, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1000000000")
    project.qgsmith_settings["metadata"] = {
        "extra": {
            "buildId": "{project.name}-{project.version}-{build.date:%Y%m%d}",
            "revision": "{git.commit}",
        }
    }
    warnings = []
    text = MetadataRenderer().render(project, warn=warnings.append)
    assert "buildId=maps-1.2.0rc1-20010909" in text
    assert "revision=" not in text and "revision" in warnings[0]
    with pytest.raises(MetadataError, match="Git data unavailable"):
        MetadataRenderer().render(project, strict=True)


@pytest.mark.parametrize(
    "key,value",
    [
        ("NAME", "custom"),
        ("tracker", "custom"),
        ("bad=key", "text"),
        ("vendor", "{project.__class__}"),
        ("vendor", "{git.commit!r}"),
        ("vendor", "{build.datetime:%n}"),
        ("vendor", "one\nsecond"),
    ],
)
def test_invalid_extra_metadata(project, key, value):
    project.qgsmith_settings["metadata"] = {"extra": {key: value}}
    with pytest.raises(MetadataError, match="metadata.extra"):
        MetadataRenderer().render(project)


def test_verify_translated_archive_after_clock_change(project, monkeypatch):
    project.qgsmith_settings["metadata"] = {
        "extra": {"stamp": "{build.datetime}"}
    }
    (project.source_root / "ru.ts").write_text(
        '<TS version="2.1" language="ru"/>'
    )
    project.qgsmith_settings["i18n"] = {
        "metadata": True,
        "files": ["maps/*.ts"],
    }
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    builder = PluginBuilder(project)
    delivery = analyze_delivery(project)
    monkeypatch.setattr(builder, "translations", lambda **kw: (delivery, {}))
    target = project.source_root / "metadata.txt"
    target.write_text(MetadataRenderer().render(project))
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1000000000")
    builder.verify_translations(project.root)
    target.write_text(
        target.read_text().replace("description=Map", "description=Wrong")
    )
    with pytest.raises(ValueError, match="metadata differs"):
        builder.verify_translations(project.root)


def test_localized_documentation_and_video(project):
    project.project_settings["urls"].update(
        Documentation="https://example.org/help", Video="https://example.org/v"
    )
    project.qgsmith_settings.update(
        {
            "supports-qt6": True,
            "urls": {"ru": {"Documentation": "https://example.org/ru"}},
        }
    )
    config = ConfigParser()
    config.read_string(MetadataRenderer().render(project))
    general = config["general"]
    assert general.getboolean("supportsQt6")
    assert general["user_guide"] == "https://example.org/help"
    assert general["video"] == "https://example.org/v"
    assert general["user_guide[ru]"] == "https://example.org/ru"
    assert "author[ru]" not in general
    assert "email[ru]" not in general


@pytest.mark.parametrize(
    "spec,expected",
    [
        (">=3.32", ("3.32", "3.99")),
        (">=3.32,<5", ("3.32", "4.99")),
        (">=3.32.1,<=4.2", ("3.32.1", "4.2")),
        (">=3.32,<4.2.1", ("3.32", "4.2.0")),
        (">=3.32,<4.2", ("3.32", "4.1")),
        (">=3.32,<4.0.0", ("3.32", "3.99")),
    ],
)
def test_qgis_bounds(spec, expected):
    assert qgis_bounds(spec) == expected


@pytest.mark.parametrize(
    "spec",
    [
        ">=3",
        ">=3.100",
        ">=3.32,<3.32",
        ">=3.32,!=3.34",
        ">=3.32rc1",
        ">=3.32,<=3.31.99",
    ],
)
def test_invalid_bounds(spec):
    with pytest.raises(MetadataError):
        qgis_bounds(spec)


@pytest.mark.parametrize(
    "key,value",
    [
        ("category", 3),
        ("urls", {"ru": {"Typo": "https://example.org"}}),
        ("locales", {"ru": {"urls": {}}}),
        ("locales", {"ru": {"authors": {"name": "Карты"}}}),
        ("locales", {"ru": {"authors": []}}),
        ("locales", {"ru": {"authors": [{"email": "two\nlines"}]}}),
        ("checks", {"ignore": ["typo"]}),
        ("icon", "../secret"),
        ("icon", "missing.svg"),
        ("requires-plugins", ["Maps>=1"]),
        ("requires-plugins", ["Maps==invalid"]),
        ("has-server-interface", "true"),
        ("experimental", "false"),
        ("supports-qt6", "true"),
    ],
)
def test_invalid_metadata(project, key, value):
    project.qgsmith_settings[key] = value
    with pytest.raises(MetadataError):
        MetadataRenderer().render(project)


@pytest.mark.parametrize(
    "suffix", ["a1", "b1", "rc1", ".dev1", "", ".post1", "+local"]
)
def test_experimental_follows_pep440(project, suffix):
    project.project_settings["version"] = f"1.4.0{suffix}"
    config = ConfigParser()
    config.read_string(MetadataRenderer().render(project))
    assert config["general"].getboolean("experimental") == (
        suffix in {"a1", "b1", "rc1", ".dev1"}
    )


def test_category_check_overrides(project):
    project.qgsmith_settings["category"] = "Custom"
    with pytest.raises(MetadataError, match="unknown-category"):
        MetadataRenderer().render(project, strict=True)
    project.qgsmith_settings["checks"] = {"error": ["unknown-category"]}
    with pytest.raises(MetadataError, match="unknown-category"):
        MetadataRenderer().render(project)
    project.qgsmith_settings["checks"]["ignore"] = ["unknown-category"]
    with pytest.raises(MetadataError, match="both ignored and errors"):
        MetadataRenderer().render(project)


@pytest.mark.parametrize(
    "category", ["Database", "Mesh", "Web", "Vector", "Raster"]
)
def test_pack_icon_and_metadata(project, category):
    (project.source_root / "icon.svg").write_bytes(b"<svg/>")
    (project.root / "changes.txt").write_text(
        "Line 1\nLine 2", encoding="utf-8"
    )
    project.qgsmith_settings.update(
        {
            "icon": "maps/icon.svg",
            "category": category,
            "changelog": {"file": "changes.txt"},
            "has-processing-provider": True,
            "has-server-interface": True,
            "requires-plugins": ["Quick Maps==1.0", "Tools"],
        }
    )
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert archive.read("maps/icon.svg") == b"<svg/>"
        config = ConfigParser()
        config.read_string(archive.read("maps/metadata.txt").decode())
    general = config["general"]
    assert general["category"] == category
    assert general["icon"] == "icon.svg"
    assert general["server"] == "True"
    assert general["hasProcessingProvider"] == "True"
    assert general["plugin_dependencies"] == "Quick Maps==1.0,Tools"
    assert general["changelog"] == "Line 1\nLine 2"


def test_locales_do_not_leak_between_plugins(project):
    (project.source_root / "ru.ts").write_text(
        """<TS version="2.1" language="ru"><context><name>maps.metadata</name>
<message><source>Map</source><comment>description</comment>
<translation>Из файла</translation></message>
<message><source>Map details</source><comment>about</comment>
<translation>Детали</translation></message>
</context></TS>""",
        encoding="utf-8",
    )
    (project.source_root / "de.ts").write_text(
        """<TS version="2.1" language="de"><context><name>maps.metadata</name>
<message><source>Map</source><comment>description</comment>
<translation>Karte</translation></message>
<message><source>https://example.org/maps</source><comment>urls.Homepage</comment>
<translation>https://example.org/de</translation></message>
</context><context><name>other.metadata</name>
<message><source>Map</source><comment>description</comment>
<translation>Other</translation></message>
</context></TS>""",
        encoding="utf-8",
    )
    project.qgsmith_settings.update(
        {
            "i18n": {"metadata": True, "files": ["maps/*.ts"]},
            "locales": {"ru": {"description": "Карта"}},
            "urls": {
                "ru": {
                    "Homepage": "https://example.org/ru%20maps",
                    "Issues": "https://example.org/ru",
                },
                "fr": {"Repository": "https://example.org/fr"},
            },
        }
    )
    config = ConfigParser()
    result = analyze_delivery(project)
    config.read_string(
        MetadataRenderer().render(project, result.localized_metadata)
    )
    general = config["general"]
    assert general["repository[fr]"] == "https://example.org/fr"
    assert general["homepage"] == "https://example.org/maps"
    assert general["description[ru]"] == "Карта"
    assert general["about[ru]"] == "Детали"
    assert general["homepage[ru]"] == "https://example.org/ru%20maps"
    assert general["tracker[ru]"] == "https://example.org/ru"
    assert general["description[de]"] == "Karte"
    assert "homepage[de]" not in general


def test_custom_category_can_be_acknowledged(project, caplog):
    project.qgsmith_settings["category"] = "Analysis"
    renderer = MetadataRenderer()
    metadata = renderer.render(project)
    assert "category=Analysis" in metadata
    assert "[unknown-category]" in caplog.text
    caplog.clear()
    project.qgsmith_settings["checks"] = {"ignore": ["unknown-category"]}
    assert renderer.render(project) == metadata
    assert not caplog.records
    project.qgsmith_settings["icon"] = "missing.svg"
    with pytest.raises(MetadataError, match="icon"):
        renderer.render(project)


@pytest.mark.skipif(
    not shutil.which("lconvert"), reason="Qt Linguist required"
)
@pytest.mark.parametrize("suffix", ["xlf", "xliff"])
def test_qt_xliff_roundtrip(project, suffix):
    ts = project.source_root / "ru.ts"
    ts.write_text(
        """<TS version="2.1" language="ru"><context><name>maps.metadata</name>
<message><source>Map details</source><comment>about</comment>
<translation>Детали</translation></message>
</context></TS>""",
        encoding="utf-8",
    )
    target = ts.with_suffix("." + suffix)
    subprocess.run(
        ["lconvert", "-i", str(ts), "-of", "xlf", "-o", str(target)],
        check=True,
    )
    project.qgsmith_settings["i18n"] = {
        "metadata": True,
        "files": [f"maps/{target.name}"],
    }
    result = analyze_delivery(project)
    assert "about[ru]=Детали" in MetadataRenderer().render(
        project, result.localized_metadata
    )
