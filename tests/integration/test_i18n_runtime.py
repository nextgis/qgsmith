# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app


def test_cli_import_does_not_load_plugin_runtime():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from qgsmith.cli.app import app
assert 'qgsmith.features.i18n.runtime' not in sys.modules
assert 'qgis' not in sys.modules
""",
        ],
        check=True,
    )


@pytest.mark.parametrize(
    "active,override,configured,expected",
    [
        ("pt-BR", True, "en_GB", "pt_BR"),
        ("", True, "en_GB", "en_GB"),
        ("", True, "C", "en"),
        ("", True, "", "en"),
        ("", False, "en_GB", "pt_BR"),
    ],
)
def test_language_selection(
    monkeypatch, translation_runtime, active, override, configured, expected
):
    class Application:
        instance = classmethod(lambda cls: cls())
        locale = staticmethod(lambda: "en")

        def translation(self):
            return active

    core = Mock(QgsApplication=Application)
    settings = {
        "locale/overrideFlag": override,
        "locale/userLocale": configured,
    }
    core.QgsSettings.return_value.value.side_effect = (
        lambda key, default, **kwargs: settings[key]
    )
    qt = Mock()
    qt.QLocale.system.return_value.name.return_value = "pt_BR"
    locale = translation_runtime._locale
    monkeypatch.setattr(locale, "QgsApplication", Application)
    monkeypatch.setattr(locale, "QgsSettings", core.QgsSettings)
    monkeypatch.setattr(locale, "QLocale", qt.QLocale)

    assert translation_runtime.interface_language() == expected


def test_failed_source_validation_keeps_installed_translator(
    tmp_path, translation_runtime
):
    app = Mock()
    translator = Mock()
    translator.isEmpty.return_value = False
    translator.translate.return_value = "Original"
    loader = translation_runtime.Translations(
        tmp_path, app, lambda: translator
    )
    manifest = tmp_path / "i18n/catalogs.json"
    manifest.parent.mkdir()
    source = tmp_path / "source.qm"
    source.write_bytes(b"original")
    item = {
        "path": source.name,
        "mode": "source",
        "domain": "plugin",
        "required_ids": ["id"],
        "plural_ids": ["id"],
        "sha256": sha256(source.read_bytes()).hexdigest(),
    }
    manifest.write_text(json.dumps({"version": 1, "catalogs": [item]}))
    loader.load("ru")
    app.installTranslator.assert_called_once_with(translator)

    translator.translate.side_effect = lambda *args: (
        "" if args[-1] == 11 else "Original"
    )
    with pytest.raises(ValueError, match="Missing form n=11 for id"):
        loader.load("ru")
    app.removeTranslator.assert_not_called()
    translator.translate.side_effect = None

    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        loader.load("de")
    app.removeTranslator.assert_not_called()
    loader.unload()
    app.removeTranslator.assert_called_once_with(translator)


def test_empty_manifest_unloads_old_domain(
    tmp_path: Path, translation_runtime
):
    app = Mock()
    manifest = tmp_path / "i18n/catalogs.json"
    manifest.parent.mkdir()
    manifest.write_text('{"version":1,"catalogs":[]}')
    loader = translation_runtime.Translations(tmp_path, app, Mock)
    old = Mock()
    loader.installed.append(old)
    loader.load("ru")
    app.removeTranslator.assert_called_once_with(old)
    app.installTranslator.assert_not_called()


@pytest.mark.parametrize(
    "binding,tool,variable",
    [
        ("PyQt5", "lrelease", "QGSMITH_QT5_PYTHON"),
        ("PyQt6", "lrelease6", "QGSMITH_QT_PYTHON"),
    ],
)
def test_mixed_qt_lookup_without_python_annotations(
    tmp_path, monkeypatch, binding, tool, variable
):
    python = os.environ.get(variable, sys.executable)
    if not os.environ.get(variable):
        if not find_spec(binding) or not shutil.which(tool):
            pytest.skip(f"Set {variable} to a Python with {binding}")
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    monkeypatch.chdir(plugin)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
catalogs = [
 { lookup = "text", files = ["text/*.ts"] },
 { lookup = "id", files = ["ids/*.xlf"] },
]
""")
    Path("text").mkdir()
    Path("ids").mkdir()
    Path("panel.ui").write_text("""<ui version="4.0" idbasedtr="true">
<class>Panel</class><widget class="QWidget" name="Panel">
<property name="windowTitle"><string id="panel.title">Window</string>
</property></widget></ui>""")
    library = tmp_path / "binding.py"
    library.write_text("def QT_TRID_NOOP(identifier): return identifier\n")
    Path("labels.py").write_text(f"""from binding import QT_TRID_NOOP as mark
from {binding}.QtCore import QT_TRANSLATE_NOOP, QCoreApplication
labels = {{1: QT_TRANSLATE_NOOP("Menu", "Open")}}
key = mark("panel.title")
def label(i): return QCoreApplication.translate("Menu", labels[i])
def qtTrId(identifier, n=-1):
    return QCoreApplication.translate("", identifier, None, n)
def title(): return qtTrId(key)
""")
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, ["i18n", *args])
        assert result.exit_code == 0, result.output

    for mode in ("text", "id"):
        run("add", "ru", "--lookup", mode)
    ts = Path("text/ru.ts")

    tree = ET.parse(ts)
    node = tree.find(".//translation")
    assert node is not None
    node.attrib.clear()
    node.text = "Открыть"
    tree.write(ts, encoding="utf-8")
    run("update")
    run("check", "--release", "--strict")
    run("compile", "--lrelease", tool)
    probe = f"""from pathlib import Path
from i18n_host import install_host
from {binding} import QtCore
install_host(QtCore)
from {binding}.QtCore import QCoreApplication, QTranslator
from labels import label, title
from qgsmith.features.i18n.runtime import Translations
app = QCoreApplication([])
loader = Translations(Path('build/demo'), app, QTranslator)
loader.load('ru')
assert label(1) == 'Открыть'
assert title() == 'Window'
loader.unload()
assert label(1) == 'Open'
assert title() == 'panel.title'
"""
    tests = Path(__file__).resolve().parents[1]
    paths = [str(tmp_path), str(tests), str(tests.parent)]
    if binding == "PyQt5" and os.getenv("QGSMITH_QT5_PATH"):
        paths.append(os.environ["QGSMITH_QT5_PATH"])
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(paths))
    subprocess.run([python, "-c", probe], env=env, check=True)
    Path("panel.ui").unlink()
    before = Path("ids/ru.xlf").read_bytes()
    failed = runner.invoke(app, ["i18n", "update"])
    assert (
        failed.exit_code == 1
        and "Missing source for panel.title" in failed.output
    )
    assert Path("ids/ru.xlf").read_bytes() == before
