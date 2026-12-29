# SPDX-License-Identifier: GPL-2.0-or-later

from textwrap import dedent

import pytest

from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.i18n.config import project_config
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.migration.pb_tool import (
    package_name,
    parse_pb_tool,
)


def test_migrates_full_config_and_preserves_package_paths(tmp_path):
    text = dedent(r"""
        [DEFAULT]
        package = MapInspector
        [plugin]
        Name: %(package)s
        plugin_path: C:\QGIS\profiles\test\python\plugins
        [files]
        python_files: __init__.py dialogs/options.py assets/resources.py
        main_dialog: dialogs/main.ui
        compiled_ui_files: dialogs/options.ui
        resource_files: assets\resources.qrc
        extras: metadata.txt assets/logo.svg assets/100%%.txt
                assets/logo.svg assets/debug.txt
        extra_dirs: i18n docs
        locales: fr es.ts some/de.qm
        excluded_files: assets/debug.txt *.pyc
        old_option: unused
        [help]
        dir: help/build/html
        target: help
        [custom]
        key: unused
        """)
    assert package_name(text) == "MapInspector"
    tables, warnings = parse_pb_tool(text, "src/MapInspector")
    assert tables["project"] == {"name": "MapInspector"}
    settings = tables["tool"]["qgsmith"]
    assert settings == {
        "build": {
            "files": [
                {
                    "source": "src/MapInspector/assets/logo.svg",
                    "target": "assets/logo.svg",
                },
                {
                    "source": "src/MapInspector/assets/100%.txt",
                    "target": "assets/100%.txt",
                },
                {"source": "src/MapInspector/i18n/**/*", "target": "i18n"},
                {"source": "src/MapInspector/docs/**/*", "target": "docs"},
            ],
        },
        "forms": {
            "files": [
                "src/MapInspector/dialogs/main.ui",
                "src/MapInspector/dialogs/options.ui",
            ],
            "overrides": {
                "src/MapInspector/dialogs/main.ui": {"compile": False}
            },
            "filename": "{stem}.py",
        },
        "resources": {
            "files": ["src/MapInspector/assets/resources.qrc"],
            "filename": "{stem}.py",
        },
        "i18n": {
            "files": [
                "src/MapInspector/i18n/fr.ts",
                "src/MapInspector/i18n/es.ts",
                "src/MapInspector/i18n/some/de.ts",
            ],
            "metadata": False,
        },
        "exclude-files": [
            "src/MapInspector/assets/resources.py",
            "src/MapInspector/dialogs/options.py",
            "src/MapInspector/i18n/**/*.pyc",
            "src/MapInspector/i18n/**/*.pyc/**",
            "src/MapInspector/i18n/es.qm",
            "src/MapInspector/i18n/fr.qm",
            "src/MapInspector/i18n/some/de.qm",
            "src/MapInspector/docs/**/*.pyc",
            "src/MapInspector/docs/**/*.pyc/**",
            "src/MapInspector/assets/debug.txt",
            "src/MapInspector/*.pyc",
        ],
    }
    for key in (
        "plugin_path",
        "python_files",
        "[help]",
        "locales",
        "excluded_files",
        "compiled_ui_files",
        "resource_files",
        "old_option",
        "[custom]",
    ):
        assert any(key in warning for warning in warnings)

    source = tmp_path / "src/MapInspector"
    files = {
        "__init__.py": "",
        "dialogs/main.ui": "",
        "dialogs/options.ui": "",
        "dialogs/options.py": "old generated form",
        "assets/resources.py": "old generated resource",
        "assets/resources.qrc": (
            "<RCC><qresource><file>logo.svg</file></qresource></RCC>"
        ),
        "assets/logo.svg": "",
        "assets/100%.txt": "",
    }
    for name, content in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    settings["build"]["source"] = "src/MapInspector"
    project = ProjectContext(tmp_path, "MapInspector", source, {}, settings)
    mapping, _, forms, resources = PluginBuilder(project).component_targets()
    assert set(p.as_posix() for p in mapping) == {
        "MapInspector/__init__.py",
        "MapInspector/assets/logo.svg",
        "MapInspector/assets/100%.txt",
    }
    assert [p.as_posix() for p, _ in forms] == [
        "dialogs/main.ui",
        "dialogs/options.py",
    ]
    assert [r.target.as_posix() for r in resources] == ["assets/resources.py"]
    domain = project_config(project).domains[""]
    assert [name for name, _ in domain.patterns] == settings["i18n"]["files"]
    assert project_config(project).metadata_domain is None


def test_empty_options_and_source_at_project_root():
    tables, warnings = parse_pb_tool("\ufeff[plugin]\nname = demo\n", ".")
    assert tables == {"project": {"name": "demo"}, "tool": {"qgsmith": {}}}
    assert not warnings


def test_does_not_glob_literal_input_names():
    text = dedent("""
        [plugin]
        name = demo
        [files]
        compiled_ui_files = [test]/a.ui
        locales = {language}.ts
        """)
    tables, _ = parse_pb_tool(text, "src/[demo]")
    settings = tables["tool"]["qgsmith"]
    assert settings["forms"]["files"] == ["src/[[]demo]/[[]test]/a.ui"]
    assert settings["exclude-files"] == ["src/[[]demo]/[[]test]/a.py"]
    assert settings["i18n"]["files"] == ["src/[[]demo]/i18n/[{]language}.ts"]


def test_exclusions_apply_to_generated_targets_and_catalog_outputs():
    tables, warnings = parse_pb_tool(
        dedent("""
        [plugin]
        name: demo
        [files]
        python_files: __init__.py skip.py
        compiled_ui_files: skip.ui keep.ui
        extras: keep.py icon.png
        locales: fr fr.ts de.ts
        extra_dirs: i18n
        excluded_files: skip.py keep.ui de.qm
        """),
        ".",
    )
    settings = tables["tool"]["qgsmith"]
    assert settings["forms"]["files"] == ["keep.ui"]
    assert settings["exclude-files"] == [
        "keep.py",
        "skip.py",
        "i18n/**/skip.py",
        "i18n/**/skip.py/**",
        "i18n/**/keep.ui",
        "i18n/**/keep.ui/**",
        "i18n/**/de.qm",
        "i18n/**/de.qm/**",
        "i18n/fr.qm",
        "keep.ui",
        "de.qm",
    ]
    assert settings["build"]["files"] == [
        {"source": "icon.png", "target": "icon.png"},
        {"source": "i18n/**/*", "target": "i18n"},
    ]
    assert settings["i18n"]["files"] == ["i18n/fr.ts"]
    assert any("skipped generation" in warning for warning in warnings)
    assert any("skipped i18n/de.ts" in warning for warning in warnings)


@pytest.mark.parametrize("name", ["", "foo/bar", "foo\\bar", "..", "NUL"])
def test_invalid_package_name(name):
    text = f"[plugin]\nname = {name}\n"
    assert package_name(text) is None
    with pytest.raises(ValueError, match="name"):
        parse_pb_tool(text, ".")


@pytest.mark.parametrize(
    "text",
    [
        "not an INI file",
        "[plugin]\nname = %(missing)s",
        "[plugin]\nname = demo\nname = other",
    ],
)
def test_invalid_ini(text):
    assert package_name(text) is None
    with pytest.raises(ValueError, match="Invalid pb_tool.cfg"):
        parse_pb_tool(text, ".")


@pytest.mark.parametrize(
    ("section", "option", "value"),
    [
        ("files", "extras", "assets/../../escape"),
        ("files", "main_dialog", r"..\form.ui"),
        ("files", "locales", "../de"),
        ("files", "compiled_ui_files", "/etc/form.ui"),
        ("files", "resource_files", "C:resources.qrc"),
        ("files", "python_files", r"C:\plugin.py"),
        ("files", "extra_dirs", "//host/share"),
        ("files", "excluded_files", "safe/../*.py"),
        ("help", "dir", "../help"),
        ("help", "target", "./../outside"),
    ],
)
def test_rejects_escaping_config_paths(section, option, value):
    text = f"[plugin]\nname = demo\n[{section}]\n{option} = {value}"
    assert package_name(text) == "demo"
    with pytest.raises(ValueError, match=option):
        parse_pb_tool(text, "src/demo")


@pytest.mark.parametrize("source", ["../demo", "/demo", r"src\demo", "C:demo"])
def test_rejects_invalid_package_source(source):
    with pytest.raises(ValueError, match="package source"):
        parse_pb_tool("[plugin]\nname = demo", source)


def test_detects_generated_module_collision():
    text = (
        "[plugin]\nname = demo\n[files]\n"
        "compiled_ui_files = widgets/panel.ui\n"
        "resource_files = widgets/panel.qrc\n"
    )
    with pytest.raises(ValueError, match="Output conflict at widgets"):
        parse_pb_tool(text, ".")
