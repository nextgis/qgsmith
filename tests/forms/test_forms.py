# SPDX-License-Identifier: GPL-2.0-or-later

import os
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.build.builder import BuildError, PluginBuilder
from qgsmith.features.forms.compiler import form_targets
from qgsmith.features.forms.generator import (
    FormCode,
    generate,
    prepare,
    qt5_form,
)
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.plugin.installer import InstallOptions, PluginInstaller
from qgsmith.features.project.context import ProjectLocator

FORM = """<ui version="4.0" idbasedtr="true"><class>Panel</class>
<widget class="QWidget" name="Panel">
<property name="windowTitle"><string id="open.action">Open</string></property>
<widget class="QLabel" name="label">
<property name="text"><string id="open.state">Open</string></property>
<property name="toolTip"><string notr="true">Fixed</string></property>
</widget><widget class="QLineEdit" name="edit"/></widget></ui>"""

CONFIG = """[project]
name="demo"
version="1.0"
description="Demo"
authors=[{name="Q",email="a@example.com"}]
[tool.qgsmith]
display-name="Demo"
description="Demo"
about="Translation check"
requires-qgis=">=3.32"
[tool.qgsmith.forms]
files=["src/demo/**/*.ui"]
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = Path("src/demo")
    (root / "shared/dialogs").mkdir(parents=True)
    (root / "__init__.py").touch()
    (root / "shared/__init__.py").touch()
    (root / "shared/dialogs/panel.ui").write_text(FORM)
    Path("pyproject.toml").write_text(CONFIG)
    return root


def run(*args):
    return CliRunner().invoke(app, list(args))


def test_qt5_scoped_enums_and_flags_only():
    data = b"""<ui><class>Panel</class>
    <enum>Qt::Orientation::Horizontal</enum>
    <enum>QSizePolicy::Policy::Preferred</enum>
    <enum>Qt::TextFormat::RichText</enum>
    <enum>QFrame::Shape::NoFrame</enum>
    <set>Qt::AlignmentFlag::AlignLeft|Qt::AlignTop</set>
    <set>QDialogButtonBox::StandardButton::Ok</set>
    <string>Qt::TextFormat::RichText</string>
    <enum>QCustom::Mode::Value</enum></ui>"""
    converted = qt5_form(data)
    for scoped in (
        b"Orientation",
        b"Policy",
        b"Shape",
        b"AlignmentFlag",
        b"StandardButton",
    ):
        assert b"::" + scoped + b"::" not in converted
    assert b"<enum>Qt::RichText</enum>" in converted
    assert b"Qt::AlignLeft|Qt::AlignTop" in converted
    assert b"<string>Qt::TextFormat::RichText</string>" in converted
    assert b"QCustom::Mode::Value" in converted
    assert qt5_form(converted) == converted


@pytest.mark.parametrize("minimum,warning", [("3.32", True), ("4.0", False)])
def test_runtime_enum_warning_preserves_source(project, minimum, warning):
    Path("pyproject.toml").write_text(
        CONFIG.replace("3.32", minimum) + "compile=false\n"
    )
    form = project / "shared/dialogs/panel.ui"
    xml = (
        '<ui><class>Panel</class><widget class="QSlider" name="Panel">'
        '<property name="orientation"><enum>Qt::Orientation::Horizontal</enum>'
        "</property></widget></ui>"
    )
    form.write_text(xml)
    result = run("project", "check")
    assert result.exit_code == 0, result.output
    assert ("scoped Qt enums" in result.output) is warning
    assert form.read_text() == xml


def test_override_inheritance_and_order(project, caplog):
    (project / "main.ui").touch()
    (project / "other.ui").touch()
    context = ProjectLocator().discover()
    settings = context.qgsmith_settings["forms"]
    settings.update(filename="ui_{stem}.py", output="generated")
    rules = {
        "src/demo/*.ui": {"output": "top"},
        "src/demo/other.ui": {"filename": "{stem}_ui.py"},
        "src/demo/shared/**/*.ui": {"compile": False},
        "outside.ui": {"compile": False},
    }
    Path("outside.ui").touch()
    for order in (rules, dict(reversed(rules.items()))):
        settings["overrides"] = order
        assert {p.as_posix() for p, _ in form_targets(context)} == {
            "top/ui_main.py",
            "top/other_ui.py",
            "shared/dialogs/panel.ui",
        }
    assert "Unused forms.overrides rule: outside.ui" in caplog.text


def test_overrides_switch_from_copy_and_reject_conflicts(project):
    context = ProjectLocator().discover()
    settings = context.qgsmith_settings["forms"]
    settings["compile"] = False
    settings["filename"] = "generated_{stem}.py"
    settings["output"] = "compiled"
    rules = {"src/demo/**/*.ui": {"compile": True}}
    settings["overrides"] = rules
    assert form_targets(context)[0][0] == Path("compiled/generated_panel.py")
    settings["overrides"]["src/demo/shared/dialogs/panel.ui"] = {
        "compile": False
    }
    with pytest.raises(
        ValueError, match="Conflicting forms.overrides.compile"
    ):
        form_targets(context)


def test_copy_mode_preserves_bytes_without_generation(project, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Copy mode must not invoke pyuic")

    monkeypatch.setattr("qgsmith.features.forms.compiler.generate", unexpected)
    Path("pyproject.toml").write_text(
        CONFIG + 'compile=false\n[tool.qgsmith.i18n]\nexclude=["**/*.ui"]\n'
    )
    source = project / "shared/dialogs/panel.ui"
    original = FORM.replace("\n", "\r\n").encode()
    source.write_bytes(original)
    builder = PluginBuilder(ProjectLocator().discover())
    relative = Path("demo/shared/dialogs/panel.ui")
    target = Path("build") / relative

    for args in (
        ("forms", "check"),
        ("project", "check"),
        ("i18n", "check", "--release"),
    ):
        result = run(*args)
        assert result.exit_code == 0, result.output
    assert not target.exists()
    result = run("forms", "compile", str(source))
    assert result.exit_code == 0, result.output
    assert target.read_bytes() == original
    assert "current" in run("forms", "list").stdout
    assert not target.with_name("ui_panel.py").exists()

    source.write_bytes(original + b"\n")
    assert "outdated" in run("forms", "list").stdout
    result = run("project", "build")
    assert result.exit_code == 0, result.output
    assert target.read_bytes() == source.read_bytes()
    assert "current" in run("forms", "list").stdout
    builder.verify_translations(Path("build"))
    target.write_bytes(original)
    with pytest.raises(ValueError, match="Missing or outdated form"):
        builder.verify_translations(Path("build"))


@pytest.mark.parametrize("enabled", [False, True])
def test_runtime_enum_delivery(project, enabled):
    source = project / "shared/dialogs/panel.ui"
    original = (
        b'<ui version="4.0"><class>Panel</class>\r\n'
        b'<widget class="QSlider" name="Panel"><property name="orientation">'
        b"<enum>Qt::Orientation::Horizontal</enum></property></widget></ui>"
    )
    source.write_bytes(original)
    Path("pyproject.toml").write_text(
        CONFIG
        + ("fix-ui=true\n" if enabled else "")
        + "[tool.qgsmith.forms.overrides]\n"
        '"src/demo/**/*.ui"={compile=false}\n'
    )
    expected = qt5_form(original) if enabled else original
    result = run("project", "check")
    assert result.exit_code == 0, result.output
    assert ("forms.fix-ui" in result.output) != enabled
    assert run("forms", "compile").exit_code == 0
    target = Path("demo/shared/dialogs/panel.ui")
    assert (Path("build") / target).read_bytes() == expected
    assert "current" in run("forms", "list").stdout
    context = ProjectLocator().discover()
    with ZipFile(PluginPackager(context).pack()) as archive:
        assert archive.read(target.as_posix()) == expected
    PluginBuilder(context).verify_translations(Path("build"))
    for editable in (False, True):
        output = context.root / f"profile-{editable}"
        PluginInstaller(context).install(
            InstallOptions(output=output, editable=editable)
        )
        installed = output / target
        assert installed.read_bytes() == expected
        assert installed.is_symlink() == (editable and not enabled)
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ('compile="false"', "forms.compile must be a boolean"),
        ('fix-ui="false"', "forms.fix-ui must be a boolean"),
        ('compile=false\nfilename="ui_{stem}.py"', "Expected a .ui filename"),
        ('compile=false\nfilename="../{stem}.ui"', "Invalid forms.filename"),
    ],
)
def test_invalid_form_settings(project, config, error):
    Path("pyproject.toml").write_text(CONFIG + config + "\n")
    with pytest.raises(BuildError, match=error):
        PluginBuilder(ProjectLocator().discover()).build()


def test_copy_mode_preflight_rejects_output_collision(project):
    source = project / "shared/dialogs/panel.ui"
    Path("pyproject.toml").write_text(
        CONFIG + "compile=false\n[[tool.qgsmith.build.files]]\n"
        'source="src/demo/__init__.py"\n'
        'target="shared/dialogs/panel.ui"\n'
    )
    result = run("forms", "check")
    assert result.exit_code == 1 and "Output conflict" in result.output
    assert source.read_text() == FORM
    assert not Path("build").exists()


def test_copy_mode_validates_designer_file_and_uses_configured_target(project):
    (project / "shared/dialogs/panel.ui").unlink()
    Path("pyproject.toml").write_text(
        CONFIG.replace("src/demo/**/*.ui", "widgets/main-panel.ui")
        + 'compile=false\noutput="dialogs"\nfilename="copy-{stem}.ui"\n'
    )
    source = Path("widgets/main-panel.ui")
    source.parent.mkdir()
    source.write_text("<ui>")
    result = run("forms", "check")
    assert result.exit_code == 1 and "main-panel.ui" in result.output
    assert not Path("build").exists()

    source.write_text("<ui><class>Panel</class></ui>")
    result = run("project", "build")
    assert result.exit_code == 0, result.output
    target = Path("build/demo/dialogs/copy-main-panel.ui")
    assert target.read_bytes() == source.read_bytes()


def test_excluded_id_form_blocks_release_and_pack(project):
    Path("pyproject.toml").write_text(
        CONFIG
        + """
[tool.qgsmith.i18n]
exclude=["src/demo/shared/dialogs/**"]
"""
    )
    assert run("i18n", "setup").exit_code == 0
    result = run("i18n", "check", "--release")
    assert result.exit_code == 1 and "panel.ui" in result.output
    with pytest.raises(BuildError, match="panel.ui"):
        PluginBuilder(ProjectLocator().discover()).build(release=True)


@pytest.mark.parametrize("action", ["check", "compile"])
def test_excluded_id_form_blocks_component_check_and_compile(project, action):
    Path("pyproject.toml").write_text(
        CONFIG
        + """
[tool.qgsmith.i18n]
exclude=["src/demo/shared/dialogs/**"]
"""
    )
    assert run("i18n", "setup").exit_code == 0
    result = run("forms", action)
    assert result.exit_code == 1, result.output
    assert "ID form excluded from translation extraction" in result.stderr
    assert not Path("build").exists()


def test_release_rejects_conflicting_form_target(project):
    (project / "shared/dialogs/panel.ui").write_text(
        '<ui version="4.0"><class>Panel</class>'
        '<widget class="QWidget" name="Panel"/></ui>'
    )
    (project / "shared/dialogs/ui_panel.py").touch()
    result = run("i18n", "check", "--release")
    assert result.exit_code == 1 and "Output conflict" in result.output


def test_id_list_translation(project, monkeypatch):
    if qt := os.getenv("QGSMITH_QT5_PATH"):
        monkeypatch.setenv(
            "PATH", qt + "/bin" + os.pathsep + os.environ["PATH"]
        )
        monkeypatch.setenv("PYTHONPATH", qt)
    if not shutil.which("pyuic5"):
        pytest.skip("Requires pyuic5")
    data, ids = (
        prepare(b"""<ui version="4.0" idbasedtr="true"><class>Panel</class>
<widget class="QWidget" name="Panel"><property name="custom" stdset="0">
<stringlist><string notr="false" id="app.item">Item</string></stringlist>
</property></widget></ui>""")
    )
    code = FormCode(ids).render(
        generate(data, "pyuic5"), "demo.i18n", "panel.ui"
    )
    assert "app.item" in code and "__QGSMITH_TR_" not in code


def test_opt_in_and_conflicts(project):
    config = Path("pyproject.toml")
    config.write_text(CONFIG.replace('files=["src/demo/**/*.ui"]', ""))
    assert "disabled" in run("forms", "compile").output
    assert not Path("build").exists()
    config.write_text(CONFIG)
    result = run("forms", "compile")
    assert result.exit_code == 1 and "i18n setup" in result.output
    target = project / "shared/dialogs/ui_panel.py"
    target.write_text("custom")
    assert "Output conflict" in run("forms", "compile").output
    assert target.read_text() == "custom"


def test_missing_id_and_unknown_output():
    with pytest.raises(ValueError, match="Missing Designer ID"):
        prepare(FORM.replace(' id="open.state"', "").encode())
    _, ids = prepare(FORM.encode())
    with pytest.raises(ValueError, match="missing translations"):
        FormCode(ids).render(
            "from PyQt6 import QtCore\ndef retranslateUi(): pass",
            "demo.i18n",
            "panel.ui",
        )


@pytest.mark.skipif(not shutil.which("pyuic6"), reason="Requires pyuic6")
def test_root_runtime(project):
    assert run("i18n", "setup").exit_code == 0
    result = run("forms", "compile")
    assert result.exit_code == 0, result.output
    target = Path("build/demo/shared/dialogs/ui_panel.py")
    assert "from demo.i18n import qtTrId" in target.read_text()
    target.write_text("custom")
    assert run("forms", "compile").exit_code == 1
    assert target.read_text() == "custom"


PROBE = """import sys
from importlib import import_module
from types import ModuleType
if sys.argv[1] == '5':
    import PyQt5
    sys.modules['qgis'] = ModuleType('qgis')
    core = sys.modules['qgis.core'] = ModuleType('qgis.core')
    core.QgsApplication = core.QgsSettings = None
    sys.modules['qgis.PyQt'] = PyQt5
    for sub in ('QtCore','QtGui','QtWidgets'):
        sys.modules['qgis.PyQt.'+sub] = import_module('PyQt5.'+sub)
from qgis.PyQt import QtCore, QtWidgets
from demo.i18n import Translations, qtTr, qtTranslate
from demo.ui_text import Ui_Panel as Text
from demo.shared.dialogs.ui_panel import Ui_Panel as Id
from demo.shared.i18n import qtTrId
from demo.shared.dialogs import ui_panel
assert ui_panel.qtTrId is qtTrId
app = QtWidgets.QApplication([])
class Panel(QtWidgets.QWidget):
    def __init__(self, form):
        super().__init__()
        self.ui = form()
        self.ui.setupUi(self)
        self.ui.edit.setText('user data')
        self.show()
    def changeEvent(self,event):
        if event.type()==QtCore.QEvent.Type.LanguageChange:
            self.ui.retranslateUi(self)
        super().changeEvent(event)
loader = Translations()
from demo.objects import Child
child = Child()
for invalid in (Child, object()):
    try:
        qtTr(invalid, 'Open')
    except TypeError:
        pass
    else:
        raise AssertionError('Expected QObject instance')
loader.load('ru')
assert qtTr(child, '{user.title}', user=type('U',(),{'title':'ABC'}))=='ABC'
assert qtTranslate('P','{data[x]:.{digits}f}',data={'x':1.25},digits=2)=='1.25'
assert qtTranslate('P','literal {')=='literal {'
assert qtTrId('files.saved', n=2, folder='tmp')=='tmp: 2 файла'
assert child.title() == 'Открыть файл'
assert [child.files(n) for n in (1,2,5)] == ['1 файл','2 файла','5 файлов']
loader.load('en')
assert qtTrId('files.saved', n=2, folder='tmp')=='2 files in tmp'
panel, text = Panel(Id), Panel(Text)
for lang, expected in [('en',('Open','Open','Open')),
                       ('ru',('Открыть','Открыто','Текст')),
                       ('en',('Open','Open','Open'))]:
    loader.load(lang)
    app.processEvents()
    actual = panel.windowTitle(),panel.ui.label.text(),text.windowTitle()
    assert actual == expected, actual
    assert panel.property('custom') == [expected[0], 'Fixed']
    assert panel.ui.label.toolTip() == 'Fixed'
    assert panel.ui.edit.text() == 'user data'
    print(QtCore.PYQT_VERSION_STR, QtCore.qVersion(), actual)
loader.unload()
"""


@pytest.mark.parametrize(
    "major,variable",
    [("5", "QGSMITH_QT5_PYTHON"), ("6", "QGSMITH_QGIS_PYTHON")],
)
def test_widget_from_archive(project, tmp_path, major, variable, monkeypatch):
    python = os.getenv(variable)
    if not python:
        pytest.skip(f"Set {variable} for real widget checks")
    if major == "5" and (qt := os.getenv("QGSMITH_QT5_PATH")):
        monkeypatch.setenv(
            "PATH", qt + "/bin" + os.pathsep + os.environ["PATH"]
        )
        monkeypatch.setenv("PYTHONPATH", qt)
        monkeypatch.setenv(
            "QT_QPA_PLATFORM_PLUGIN_PATH", "/usr/lib/qt/plugins/platforms"
        )
    assert shutil.which("pyuic" + major)
    Path("pyproject.toml").write_text(
        CONFIG
        + f"""compiler="pyuic{major}"
[tool.qgsmith.i18n.domains.main]
include=["src/demo/text.ui", "src/demo/objects.py"]
files=["src/demo/text.ts"]
[tool.qgsmith.i18n.domains.shared]
include=["src/demo/shared/**"]
runtime="src/demo/shared/i18n"
catalogs=[{{lookup="id",files=["src/demo/shared/ids.ts"]}}]
"""
    )
    (project / "objects.py").write_text("""from qgis.PyQt.QtCore import QObject
from demo.i18n import qtTr
class Parent(QObject):
    def files(self, n):
        return qtTr(obj=self, source='%n files', disambiguation='noun', n=n)
class Child(Parent):
    def title(self): return qtTr(self, 'Open', 'verb')
""")
    (project / "text.ui").write_text(
        FORM.replace('idbasedtr="true"', 'idbasedtr="false"').replace(
            '<widget class="QLabel" name="label">',
            '<widget class="QLabel" name="label">'
            '<property name="alignment"><set>Qt::AlignmentFlag::AlignLeft|'
            "Qt::AlignmentFlag::AlignTop</set></property>",
        )
    )
    (project / "text.ts").write_text("""<TS version="2.1" language="ru">
<context><name>Panel</name><message><source>Open</source>
<translation>Текст</translation></message></context>
<context><name>Child</name><message><source>Open</source><comment>verb</comment>
<translation>Открыть файл</translation></message>
<message numerus="yes"><source>%n files</source><comment>noun</comment>
<translation><numerusform>%n файл</numerusform>
<numerusform>%n файла</numerusform><numerusform>%n файлов</numerusform>
</translation></message></context></TS>""")
    original = FORM.replace(
        '<property name="windowTitle">',
        '<property name="custom" stdset="0"><stringlist>'
        '<string notr="false" id="open.action">Open</string>'
        '<string notr="true">Fixed</string></stringlist></property>'
        '<property name="windowTitle">',
    )
    (project / "shared/dialogs/panel.ui").write_text(original)
    (project / "shared/saved.py").write_text("""from .i18n import qtTrId
#% "%n files in {folder}"
qtTrId("files.saved", n=2, folder="tmp")""")
    (project / "shared/ids.ts").write_text("""<TS version="2.1" language="ru">
<context><name/><message id="files.saved" numerus="yes">
<source>%n files in {folder}</source><translation>
<numerusform>{folder}: %n файл</numerusform>
<numerusform>{folder}: %n файла</numerusform>
<numerusform>{folder}: %n файлов</numerusform>
</translation></message></context>
<context><name>Panel</name><message id="open.action"><source>Open</source>
<translation>Открыть</translation></message><message id="open.state">
<source>Open</source><translation>Открыто</translation></message></context></TS>""")
    for args in [("i18n", "setup"), ("forms", "compile")]:
        result = run(*args)
        assert result.exit_code == 0, (result.output, result.exception)
    context = ProjectLocator().discover()
    output = tmp_path / "unpacked"
    path = Path("demo/shared/dialogs/ui_panel.py")
    previous = (Path("build") / path).read_bytes()
    with ZipFile(PluginPackager(context).pack()) as archive:
        assert archive.read(path.as_posix()) == previous
        archive.extractall(output)
    builder = PluginBuilder(context)
    builder.verify_translations(output)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    subprocess.run(
        [python, "-c", PROBE, major], cwd=output, env=env, check=True
    )
    (output / path).write_text("tampered")
    with pytest.raises(ValueError, match="outdated form"):
        builder.verify_translations(output)
    form = project / "shared/dialogs/panel.ui"
    assert form.read_text() == original
    form.write_text("<invalid>")
    assert run("forms", "compile").exit_code == 1
    assert (Path("build") / path).read_bytes() == previous
