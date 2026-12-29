# SPDX-License-Identifier: GPL-2.0-or-later

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.setup import FILES, RECEIPT


def run(*args):
    return CliRunner().invoke(app, ["i18n", *args])


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = Path("src/demo")
    (root / "shared").mkdir(parents=True)
    (
        root / "shared/labels.py"
    ).write_text("""from .i18n import qtTranslate as label
label("Shared", "Save")""")
    (
        root / "main.py"
    ).write_text("""from demo.i18n import qtTranslate, QT_TRANSLATE_NOOP
labels = {1: QT_TRANSLATE_NOOP("Menu", "Open")}
qtTranslate("Menu", labels[1])""")
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n.domains.main]
include=["src/demo/main.py"]
files=["src/demo/i18n/*.ts"]
[tool.qgsmith.i18n.domains.shared]
include=["src/demo/shared/**"]
files=["src/demo/shared/i18n/*.ts"]
runtime="src/demo/shared/i18n"
""")
    return root


def test_setup_installs_autonomous_packages(project):
    assert run("setup", "--dry-run").exit_code == 0
    assert run("setup", "--check").exit_code == 1
    assert not (project / "i18n").exists()
    result = run("setup")
    assert result.exit_code == 0, result.output
    assert run("setup", "--check").exit_code == 0
    for name in FILES:
        assert (project / "i18n" / name).read_bytes() == (
            project / "shared/i18n" / name
        ).read_bytes()
    for domain in ("main", "shared"):
        result = run("add", "ru", "-d", domain)
        assert result.exit_code == 0, result.output
    assert "Open" in (project / "i18n/ru.ts").read_text()
    assert "Save" in (project / "shared/i18n/ru.ts").read_text()
    assert run("check", "--strict").exit_code == 0
    assert run("setup", "--update").exit_code == 0
    assert run("setup", "-o", "src/demo/more/i18n").exit_code == 0
    (project / "more/i18n/_markers.py").write_text("# edited")
    assert run("setup", "--check").exit_code == 1


def test_object_translation_contexts(project):
    from xml.etree import ElementTree as ET

    assert run("setup").exit_code == 0
    (project / "main.py").write_text("""from demo.i18n import qtTr as label
from qgis.PyQt.QtCore import QObject
class Panel(QObject):
    def title(self):
        return label(self, "Open", "verb")
class Child(Panel): pass
class Presenter:
    def __init__(self, view: Panel): self._view = view
    def refresh(self): return label(self._view, "Refresh")
def count(panel: Panel, n):
    return label(obj=panel, source="%n items", n=n)
panel = Panel()
label(panel, "Exact")
""")
    result = run("add", "ru", "-d", "main")
    assert result.exit_code == 0, result.output
    contexts = ET.parse(project / "i18n/ru.ts").findall("context")
    assert {c.findtext("name") for c in contexts} == {"Panel", "Child"}
    for context in contexts:
        assert context.find('message[source="Refresh"]') is not None
        assert context.findtext('message[source="Open"]/comment') == "verb"
        assert (
            context.find('message[@numerus="yes"][source="%n items"]')
            is not None
        )
        assert (context.find('message[source="Exact"]') is not None) == (
            context.findtext("name") == "Panel"
        )


def test_object_translation_follows_diamond_mro(project):
    assert run("setup").exit_code == 0
    (project / "main.py").write_text("""from demo.i18n import qtTr, qtTranslate
from qgis.PyQt.QtCore import QObject
class Root(QObject):
    def tr(self, source, disambiguation=None, n=-1):
        return qtTranslate("Root", source, disambiguation, n)
class Left(Root): pass
class Right(Root):
    def tr(self, source, disambiguation=None, n=-1):
        return qtTranslate("Right", source, disambiguation, n)
class Panel(Left, Right):
    def title(self): return super().tr("Super")
panel = Panel()
qtTr(panel, "Exact")
""")
    result = run("extract", "-f", "json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert not report["diagnostics"]
    assert {
        (m["context"], m["source"])
        for m in report["messages"]
        if m["domain"] == "main"
    } == {("Right", "Exact"), ("Right", "Super")}


def test_rebound_runtime_translate_alias_is_reported(project):
    assert run("setup").exit_code == 0
    (project / "main.py").write_text("""from demo.i18n import qtTranslate
translate = qtTranslate
translate = other_translate
translate("Menu", "Ambiguous")
qtTranslate("Menu", "Known")
""")
    result = run("extract", "-f", "json")
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    (issue,) = report["diagnostics"]
    assert issue["code"] == "I18N002" and issue["location"]["line"] == 4
    assert [
        m["source"] for m in report["messages"] if m["domain"] == "main"
    ] == ["Known"]


@pytest.mark.parametrize(
    ("options", "conflict"),
    [
        ("", False),
        ("disambiguation-argument=1\ncount-argument=2", False),
        ("disambiguation-argument=3\ncount-argument=2", True),
        ("disambiguation-argument=1\ncount-argument=3", True),
    ],
)
def test_wrapper_rule_comment_and_count(project, options, conflict):
    assert run("setup").exit_code == 0
    config = Path("pyproject.toml")
    config.write_text(
        config.read_text()
        + '\n[[tool.qgsmith.i18n.functions]]\nname="demo.main.label"\n'
        + f'context="Menu"\n{options}\n'
    )
    (project / "main.py").write_text("""from demo.i18n import qtTranslate
def label(source, qualifier, count, unused=None):
    return qtTranslate("Menu", source, qualifier, count)
label("%n items", "selection", 2)
""")
    result = run("extract", "-f", "json")
    assert result.exit_code == int(conflict), result.output
    report = json.loads(result.stdout)
    messages = [m for m in report["messages"] if m["domain"] == "main"]
    if conflict:
        assert not messages
        assert any(
            issue["code"] == "I18N004"
            and issue["reason"] == "Rule conflict with demo.main.label"
            for issue in report["diagnostics"]
        )
    else:
        assert not report["diagnostics"]
        (message,) = messages
        assert message["disambiguation"] == "selection" and message["numerus"]


@pytest.mark.parametrize("obj", ["unknown", "Panel", "object()", "cls"])
def test_invalid_receiver_blocks_update(project, obj):
    assert run("setup").exit_code == 0
    assert run("add", "ru", "-d", "main").exit_code == 0
    ts = project / "i18n/ru.ts"
    before = ts.read_bytes()
    (project / "main.py").write_text(f"""from demo.i18n import qtTr
from qgis.PyQt.QtCore import QObject
class Panel(QObject):
    @classmethod
    def title(cls): return qtTr({obj}, "Title")
""")
    result = run("update", "-d", "main")
    assert result.exit_code == 1 and "I18N002" in result.output
    assert ts.read_bytes() == before


def test_runtime_upgrade_and_conflict(project):
    assert run("setup").exit_code == 0
    first = project / "i18n" / RECEIPT
    current = first.read_bytes()
    record = json.loads(current)
    record["version"] = "0.9.0"
    first.write_text(json.dumps(record))
    other = project / "shared/i18n/_runtime.py"
    other.write_text("# personal changes")
    assert run("setup", "--update").exit_code == 1
    assert first.read_bytes() != current
    assert other.read_text() == "# personal changes"
    assert run("setup", "--update", "-o", str(first.parent)).exit_code == 0
    assert first.read_bytes() == current
    assert run("setup", "--update", "-d", "shared").exit_code == 1
    assert run("setup", "-d", "main").exit_code == 1


def test_no_overwrites_or_escape(project):
    target = project / "shared/i18n"
    target.mkdir()
    (target / "__init__.py").write_text("custom = True")
    assert run("setup").exit_code == 1
    assert not (project / "i18n").exists()
    assert run("setup", "-o", "src/demo/../outside").exit_code == 1
    assert run("setup", "--check", "--update").exit_code == 2
    assert (target / "__init__.py").read_text() == "custom = True"


@pytest.mark.parametrize("document", [[], {"version": 2, "catalogs": []}])
def test_manifest_mismatch_precedes_unload(
    tmp_path, document, translation_runtime
):
    (tmp_path / "i18n").mkdir()
    (tmp_path / "i18n/catalogs.json").write_text(json.dumps(document))
    app = Mock()
    loader = translation_runtime.Translations(tmp_path, app, Mock)
    loader.installed.append(Mock())
    with pytest.raises(ValueError, match="version"):
        loader.load("ru")
    app.removeTranslator.assert_not_called()


def test_setup_keeps_catalogs_and_detects_missing_runtime(project):
    folder = project / "i18n"
    folder.mkdir()
    ts = folder / "ru.ts"
    ts.write_bytes(b"untouched")
    assert run("setup").exit_code == 0
    assert run("setup", "--update").exit_code == 0
    assert ts.read_bytes() == b"untouched"
    (folder / "__init__.py").unlink()
    assert run("setup", "--check").exit_code == 1
    assert run("extract").exit_code == 1


def test_setup_managed_id_markers(project):
    assert run("setup").exit_code == 0
    (
        project / "main.py"
    ).write_text("""from demo.i18n import QT_TRID_NOOP, qtTrId
#% "Start"
key = QT_TRID_NOOP("demo.start")
qtTrId(key)
""")
    result = run("extract", "-f", "json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert not report["diagnostics"]
    (message,) = [m for m in report["messages"] if m["id"]]
    assert message["id"] == "demo.start" and len(message["locations"]) == 2


def test_runtime_formatting_and_labels(project):
    assert run("setup").exit_code == 0
    (project / "shared/__init__.py").write_text("""from .i18n import qtTrId
#@ <module>:<package>
qtTrId('shared.value', value=x, precision=2)
""")
    (project / "shared/labels.py").write_text("""from .i18n import QT_TRID_NOOP
#% "{value:.{precision}f}"
QT_TRID_NOOP('shared.value')
""")
    (
        project / "main.py"
    ).write_text("""from demo.i18n import qtTr, qtTranslate as tr, qtTrId
from qgis.PyQt.QtCore import QObject
class Panel(QObject):
    def show(self):
        #@ <package>/<module>/<class>/<file>/<context>
        #% "{data[key]}: {user.name}"
        qtTrId('main.title',data=values,user=user)
        qtTr(self, "{text!r}", text=title)
        tr("Menu", "{name}", **values)
""")
    result = run("extract", "-f", "json")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    labels = {m["id"]: m["label"] for m in report["messages"] if m["id"]}
    assert labels == {
        "main.title": "demo/demo.main/Panel/main.py/demo.main.Panel",
        "shared.value": "demo.shared:demo.shared",
    }
    assert not report["diagnostics"]
    path = project / "shared/__init__.py"
    path.write_text(path.read_text().replace(", precision=2", ""))
    assert "Missing format arguments" in run("extract").output


@pytest.mark.parametrize(
    ("field", "argument", "expected"),
    [
        ("{name}", "username=1", "Missing format arguments"),
        ("{n}", "value=1", "reserved format field"),
        ("{value", "value=1", "I18N015"),
        ("{name}", "id=1", "Invalid translation argument"),
    ],
)
def test_runtime_format_errors(project, field, argument, expected):
    assert run("setup").exit_code == 0
    (project / "main.py").write_text(
        "from demo.i18n import qtTranslate\n"
        + f'qtTranslate("Panel", "{field}", {argument})'
    )
    result = run("extract")
    assert result.exit_code == 1 and expected in result.output, result.output
