# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
from dataclasses import asdict
from pathlib import Path
from textwrap import dedent

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.catalogs.reader import (
    Lookup,
    Snapshot,
    read_catalog,
)
from qgsmith.features.i18n.extraction.python import Analyzer
from qgsmith.features.i18n.extraction.symbols import Index
from qgsmith.features.i18n.model import (
    Analysis,
    IdKey,
    Location,
    Message,
    TextKey,
)
from qgsmith.features.i18n.xml import DesignerForm
from qgsmith.features.project.context import ProjectLocator


def extract(code: str, helper: str = "", reverse: bool = False) -> Analysis:
    index = Index()
    modules = [("app.main", code), ("app.helper", helper)]
    for name, text in modules[::-1] if reverse else modules:
        index.module(name, name + ".py", dedent(text))
    result = Analysis()
    Analyzer(index, result, {}).run()
    result.finish()
    return result


def test_web_wrapper_and_shadowing():
    code = """
        from .helper import translate_web as web
        alias = web
        #: Button
        alias("Map")
        def unrelated(web): web("Wrong")
        painter.translate("Noise", "Wrong")
        "x".translate(table)
    """
    helper = """
        from qgis.PyQt.QtCore import QCoreApplication as App
        def translate_web(text): return App.translate("WebExport",text)
    """
    result = extract(code, helper)
    assert result == extract(code, helper, True)
    assert result.complete
    assert list(result.messages) == [TextKey("WebExport", "Map")]
    message = next(iter(result.messages.values()))
    assert message.locations[0].path == "app.main.py"
    assert message.extra_comments == ["Button"]


def test_wrapper_cycles():
    result = extract("""
        def first(x): return second(x)
        def second(x): return first(x)
        first("Never")
    """)
    assert not result.complete
    assert not result.messages
    assert any("Cyclic" in issue.reason for issue in result.diagnostics)


@pytest.mark.parametrize(
    ("extra", "suffix"),
    [
        (', 2: "Unmarked"', ""),
        (', 2: QT_TRANSLATE_NOOP("Other", "Two")', ""),
        (", **more", ""),
        ("", ', "noun"'),
        ("", ", None, n"),
    ],
)
def test_deferred_translation_mismatch(extra, suffix):
    result = extract(f"""
        table = {{1: QT_TRANSLATE_NOOP("P", "One"){extra}}}
        QCoreApplication.translate("P", table[i]{suffix})
    """)
    assert not result.complete
    assert [d.code for d in result.diagnostics] == ["I18N003"]
    assert TextKey("P", "One") in result.messages
    assert TextKey("P", "Unmarked") not in result.messages


def test_json_and_plan_ignore_walk_order(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["ru.ts"]""")
    Path("ru.ts").write_text("""<TS version="2.1" language="ru">
<context><name>P</name><message><source>Old</source>
<translation>Old</translation></message></context></TS>""")
    for folder in ("left", "right"):
        Path(folder).mkdir()
        for name in ("a", "b"):
            Path(folder, f"{name}.py").write_text(
                f'QT_TRANSLATE_NOOP("P", "{name}")\n'
                'QT_TRANSLATE_NOOP("P", "Shared")'
            )
    args = ["i18n", "update", "--dry-run", "--format", "json"]
    runner = CliRunner()
    first = runner.invoke(app, args)
    walk = os.walk

    def backwards(*args, **kwargs):
        for root, dirs, files in reversed(list(walk(*args, **kwargs))):
            yield root, dirs[::-1], files[::-1]

    monkeypatch.setattr(os, "walk", backwards)
    second = runner.invoke(app, args)
    assert first.exit_code == second.exit_code == 0
    assert first.stdout_bytes == second.stdout_bytes
    plan = json.loads(first.stdout)["catalogs"]["ru.ts"]
    assert {k["source"] for k in plan["added"]} == {"a", "b", "Shared"}
    assert [k["source"] for k in plan["vanished"]] == ["Old"]


@pytest.mark.parametrize("arg", ['"Open " f"{name}"', '"Open " + name'])
def test_dynamic_fragment_has_no_key_and_suggests_template(arg):
    result = extract(f'QCoreApplication.translate("Panel", {arg})')
    assert not result.complete and not result.messages
    (issue,) = result.diagnostics
    assert 'tr("Open {name}").format(name=name)' in issue.fix


def test_static_expression_boundaries():
    result = extract("""
        CONTEXT="Pan"+"el"
        PREFIX="Open"
        t=QCoreApplication.translate
        t(CONTEXT,"Open" " file")
        t(CONTEXT,"Open" + " file")
        t(CONTEXT,PREFIX + " file")
        t(CONTEXT, ("Open " + ("a" + " file")),)
        labels=[t(CONTEXT,"Open "),t(CONTEXT,"file")]
    """)
    DesignerForm(
        b"""<ui><class>Panel</class>
    <property><string>First</string></property>
    <property><string>Second</string></property></ui>"""
    ).extract("panel.ui", result)
    assert result.complete
    assert {k: len(m.locations) for k, m in result.messages.items()} == {
        TextKey("Panel", s): 3 if s == "Open file" else 1
        for s in (
            "Open file",
            "Open a file",
            "Open ",
            "file",
            "First",
            "Second",
        )
    }


def test_equivalent_plural_and_distinct_qualifiers():
    result = extract("""
        t=QCoreApplication.translate
        t("P","%n files",None,count)
        t("P","%n files",n=count)
        t("P","Open","verb")
        t("P","Open","state")
    """)
    assert result.complete
    plural = result.messages[TextKey("P", "%n files")]
    assert plural.numerus and len(plural.locations) == 2
    assert set(result.messages) == {
        plural.key,
        TextKey("P", "Open", "verb"),
        TextKey("P", "Open", "state"),
    }


@pytest.mark.parametrize(
    "call",
    [
        'self.tr("Save")',
        'self.tr("Save",None)',
        'self.tr("Save",None,count)',
        'self.tr("Save",disambiguation=None,n=count)',
        'App.translate("Panel","Save",None,count)',
        'App.translate("Panel","Save")',
        'App.translate("Panel","Save",None)',
        'App.translate("Panel","Save","verb")',
        'App.translate("Panel",("Sa"+"ve"))',
        'QCoreApplication.translate("Panel","Save",n=count)',
        'QgsApplication.translate("Panel","Save",None,count)',
        'App.translate("Panel","Save",n=count)',
        'QtCore.QT_TR_NOOP("Save")',
        'QT_TR_N_NOOP("Save")',
        'QT_TRANSLATE_NOOP("Panel","Save")',
        'QT_TRANSLATE_N_NOOP("Panel","Save")',
        'QT_TRANSLATE_NOOP3("Panel","Save","verb")',
        'QT_TRANSLATE_N_NOOP3("Panel","Save","verb")',
        'qtTrId("org.save",count)',
        'qtTrId("org.save")',
        'qtTrId("org.save",n=count)',
        'qtTrId(("org."+"save"))',
        'QT_TRID_NOOP("org.save")',
        'QT_TRID_N_NOOP("org.save")',
        'self.tr(("Sa"+"ve"))',
    ],
)
def test_trailing_commas(call):
    code = """
        from PyQt6 import QtCore
        from PyQt6.QtWidgets import QApplication as App
        class Panel(QtCore.QObject):
            def label(self):
                #: Action
                #% "Save"
                CALL
    """
    first = extract(code.replace("CALL", call))
    second = extract(
        code.replace("CALL", call[:-1] + ",  # final\n                )")
    )
    assert first == second and first.complete
    (message,) = first.messages.values()
    assert message.numerus == ("count" in call or "_N_" in call)
    assert message.extra_comments == ["Action"]
    assert message.source == "Save"
    assert message.disambiguation == ("verb" if "verb" in call else None)


def test_tuple_is_not_a_trailing_comma():
    result = extract("""
        from PyQt6.QtCore import QObject
        class Panel(QObject):
            def label(self): self.tr(("Save",))
    """)
    assert not result.messages
    assert [issue.code for issue in result.diagnostics] == ["I18N003"]


def test_inherited_contexts():
    result = extract("""
        from PyQt6.QtCore import QObject
        class Mixin:
            def other(self): return self.tr("Mixin")
        class Parent(QObject):
            def label(self): return self.tr("Inherited")
        class Child(Parent,Mixin):
            def show(self):
                super().tr("Super")
                Parent.tr("Explicit")
        class Other(Parent): pass
        class Leaf(Child): pass
        class Shared(Parent):
            def tr(self,text): return QCoreApplication.translate("Fixed",text)
            def label(self): return self.tr("Override")
    """)
    assert result.complete
    assert set(result.messages) == {
        *(
            TextKey(c, "Inherited")
            for c in ("Parent", "Child", "Other", "Leaf")
        ),
        *(
            TextKey(c, s)
            for c in ("Child", "Leaf")
            for s in ("Mixin", "Super")
        ),
        TextKey("Parent", "Explicit"),
        TextKey("Fixed", "Override"),
        TextKey("Fixed", "Inherited"),
    }


def test_boundaries_and_errors():
    result = extract(r"""
        from qgis.core import QgsApplication
        t=QgsApplication.translate
        PREFIX='Open'
        t('P'+'anel', PREFIX + (' a' + ' file'),)
        t('Panel','Open' # no space
          'file')
        t('Panel','Line 1\n' 'Line 2')
        t('Panel',r'Line 1\n')
        t('Panel','Open ' f'file','ver'+'b')
        t('Panel','Open ') + t('Panel','file')
        t('Panel','Open ') + name
        t('Panel','File {name}').format(name=name)
        t('Panel',f'File {name}')
        t('Panel','File {}'.format(name))
        t('Panel','Open ' + name)
        t('Panel',('Save',))
    """)
    assert not result.complete
    assert set(result.messages) == {
        TextKey("Panel", "Open file", "verb"),
        *(
            TextKey("Panel", s)
            for s in (
                "Open a file",
                "Openfile",
                "Line 1\nLine 2",
                r"Line 1\n",
                "Open ",
                "file",
                "File {name}",
            )
        ),
    }
    codes = [d.code for d in result.diagnostics]
    assert codes.count("I18N001") == 2
    assert codes.count("I18N003") == 2
    assert "I18N009" in codes


def test_designer_and_ids():
    result = extract("""
        #: Start
        #% "Export"
        qtTrId("org."+"export")
        QT_TRID_NOOP("org.export")
    """)
    DesignerForm(
        b"""<ui idbasedtr="true"><class>Group</class><property>
        <string id="org.export">Export</string></property></ui>"""
    ).extract("id.ui", result)
    DesignerForm(
        b"""<ui><class>Panel</class><property>
        <stringlist notr="true"><string notr="false">No</string></stringlist>
        <stringlist><string notr="true">No</string>
        <string comment="noun" extracomment="tip"> A &amp; B </string>
        </stringlist></property></ui>"""
    ).extract("text.ui", result)
    assert result.complete
    assert len(result.messages) == 2
    assert result.messages[
        TextKey("Panel", " A & B ", "noun")
    ].extra_comments == ["tip"]
    assert len(result.messages[IdKey("org.export")].locations) == 3
    assert result.messages[IdKey("org.export")].extra_comments == ["Start"]
    assert any(issue.code == "I18N008" for issue in result.diagnostics)
    DesignerForm(
        b"""<ui idbasedtr="true"><class>Group</class><property>
        <string id="org.export">Conflict</string></property></ui>"""
    ).extract("bad.ui", result)
    assert result.diagnostics[-1].code == "I18N004"


def test_reject_xliff_2():
    with pytest.raises(ValueError):
        read_catalog(
            b'<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" '
            b'version="2.0"/>'
        )


def plural_catalog(suffix: str, by_id: bool, forms: tuple[str, ...]) -> str:
    identifier = "demo.files" if by_id else "technical"
    if suffix == "ts":
        comment = "" if by_id else "<comment>selection</comment>"
        targets = "".join(f"<numerusform>{s}</numerusform>" for s in forms)
        return f'''<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name><message id="{identifier}" numerus="yes">
<source>%n files</source>{comment}<translation>{targets}</translation>
</message></context></TS>'''
    hint = (
        ""
        if by_id
        else """<context-group>
<context context-type="x-gettext-msgctxt">selection</context>
</context-group>"""
    )
    units = "".join(
        f'''<trans-unit id="{identifier}[{i}]" approved="yes">
<source>%n files</source><target>{s}</target></trans-unit>'''
        for i, s in enumerate(forms)
    )
    return f'''<xliff version="1.2"
 xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="main.py" datatype="plaintext" source-language="en"
 target-language="ru"><body>
<group restype="x-trolltech-linguist-context" resname="Panel">
<group restype="x-gettext-plurals" id="{identifier}">{hint}{units}</group>
</group></body></file></xliff>'''


def write_plural_project(suffix: str, forms: tuple[str, ...]) -> None:
    Path("pyproject.toml").write_text(f"""[project]
name="demo"
[[tool.qgsmith.i18n.catalogs]]
files=["text.{suffix}"]
lookup="text"
[[tool.qgsmith.i18n.catalogs]]
files=["ids.{suffix}"]
lookup="id"
""")
    Path("main.py").write_text("""
QCoreApplication.translate("Panel", "%n files", "selection", n=count)
QCoreApplication.translate("Panel", "New")
#% "%n files"
qtTrId("demo.files", count)
#% "New"
qtTrId("demo.new")""")
    for name in ("text", "ids"):
        Path(f"{name}.{suffix}").write_text(
            plural_catalog(suffix, name == "ids", forms), encoding="utf-8"
        )


def check_plural_cli(result: Analysis, suffix: str) -> str:
    runner = CliRunner()
    check, preview = [
        runner.invoke(app, ["i18n", *args, "--format", "json"])
        for args in [("check",), ("update", "--dry-run")]
    ]
    assert check.exit_code == preview.exit_code == int(not result.complete)
    assert json.loads(check.stdout) | {"command": "update"} == json.loads(
        preview.stdout
    )
    report = json.loads(check.stdout)
    assert report["complete"] == result.complete
    assert report["messages"] == [asdict(m) for m in result.all_messages()]
    assert report["catalogs"] == json.loads(
        json.dumps(result.catalogs.plans, default=asdict)
    )
    assert report["diagnostics"] == json.loads(
        json.dumps(result.diagnostics, default=asdict)
    )
    return check.stdout.replace(f'"text.{suffix}"', '"text"').replace(
        f'"ids.{suffix}"', '"ids"'
    )


@pytest.mark.parametrize("count", [3, 2], ids=["valid", "missing-form"])
def test_catalog_equivalence(tmp_path, monkeypatch, count):
    forms = ("%n файл", "%n файла", "%n файлов")[:count]
    reports = []
    for suffix in ("ts", "xlf"):
        root = tmp_path / suffix
        root.mkdir()
        monkeypatch.chdir(root)
        write_plural_project(suffix, forms)
        expected = {
            f"text.{suffix}": (
                TextKey("Panel", "%n files", "selection"),
                TextKey("Panel", "New"),
            ),
            f"ids.{suffix}": (IdKey("demo.files"), IdKey("demo.new")),
        }
        before = {p: p.read_bytes() for p in root.iterdir()}
        result = analyze(
            ProjectLocator().discover(root),
            catalog_action="compare",
        )
        assert result.complete == (count == 3), result.diagnostics
        assert set(result.messages) == {
            key for pair in expected.values() for key in pair
        }
        assert set(result.catalogs.snapshots) == set(expected)
        for path, (key, new) in expected.items():
            catalog = result.catalogs.snapshots[path].catalog
            assert (catalog.language, catalog.source_language) == ("ru", "en")
            assert list(catalog.entries) == [key]
            entry = catalog.entries[key]
            assert entry.plural and result.messages[key].numerus
            assert entry.source == "%n files" and entry.status == "finished"
            assert entry.translations == forms
            assert result.catalogs.plans[path] == dict(
                added=[new],
                unchanged=[key],
                changed=[],
                restored=[],
                vanished=[],
            )
            assert result.catalogs.statistics[path]["finished"] == 1
        assert [d.code for d in result.diagnostics] == (
            [] if count == 3 else ["I18N007"] * 2
        )
        if count == 2:
            assert {d.location.path for d in result.diagnostics} == set(
                expected
            )
            assert all(
                "Wrong plural count" in d.reason for d in result.diagnostics
            )
        reports.append(check_plural_cli(result, suffix))
        assert before == {p: p.read_bytes() for p in root.iterdir()}
    assert reports[0] == reports[1]


def test_multiple_function_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
functions = [
    {name="utils.label", context="Panel"},
    {name="utils.translate", context-argument=0},
    {name="utils.explicit", context="Other", source-argument=1},
]""")
    Path("main.py").write_text("""import utils
utils.label("One")
utils.translate("Button", "Two")
utils.explicit(0, "Three")""")
    result = analyze(ProjectLocator().discover())
    assert result.complete
    assert set(result.messages) == {
        TextKey("Panel", "One"),
        TextKey("Button", "Two"),
        TextKey("Other", "Three"),
    }


def test_cli_read_only(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["ru.ts"]
exclude=["ignore/**"]
[[tool.qgsmith.i18n.functions]]
name="main.Panel._translate"
context="Injected"
source-argument=0
""")
    Path("main.py").write_text("""raise RuntimeError("never import")
class Panel:
    def label(self): self._translate("Text")
""")
    Path("ignore").mkdir()
    Path("ignore/bad.py").write_text("(")
    runner = CliRunner()

    def run(*args):
        return runner.invoke(app, ["i18n", *args, "--format", "json"])

    assert run("extract").exit_code == 0
    assert run("check").exit_code == 1
    Path("ru.ts").write_text('<TS version="2.1" language="ru"/>')

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    output = run("update", "--dry-run")
    assert output.exit_code == 0, output.exception
    assert json.loads(output.stdout) == json.loads(run("check").stdout) | {
        "command": "update"
    }
    assert json.loads(output.stdout)["catalogs"]["ru.ts"]["added"] == [
        {"context": "Injected", "source": "Text", "disambiguation": None}
    ]
    assert (
        run("update", "--dry-run", "--confirm-removal", "bad").exit_code == 2
    )
    assert before == snapshot()
    Path("bad.py").write_text("(")
    Path("bad.ui").write_text("<ui>")
    before = snapshot()
    failed = run("check")
    assert failed.exit_code == 1
    assert len(json.loads(failed.stdout)["diagnostics"]) == 2
    assert before == snapshot()


def test_untrusted_files(tmp_path):
    root = tmp_path / "plugin"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname="demo"')
    project = ProjectLocator().discover(root)
    (
        root / "bad.ui"
    ).write_text("""<!DOCTYPE ui [<!ENTITY file SYSTEM "file:///outside">]>
    <ui><class>Panel</class><property><string>&file;</string></property></ui>""")
    assert not analyze(project).complete
    (root / "bad.ui").unlink()
    (root / "escape.py").symlink_to(tmp_path / "outside.py")
    assert not analyze(project).complete
    project.qgsmith_settings["i18n"] = {"include": ["../*.py"]}
    assert "relative" in analyze(project).diagnostics[0].reason


def test_id_collisions_and_review():
    result = extract("""
        #% "New"
        qtTrId("org.label")
    """)
    data = b"""<TS version="2.1" language="ru"><context><name>A</name>
        <message id="org.label"><source>Old</source>
        <translation>Text</translation>
        </message></context></TS>"""
    catalog = read_catalog(data, Lookup.ID)
    first = Snapshot(data, catalog, Lookup.ID)
    result.compare_catalog("one.ts", first)
    assert result.catalogs.plans["one.ts"]["changed"] == [IdKey("org.label")]
    assert result.complete
    second = Snapshot(data, catalog, Lookup.ID)
    result.compare_catalog("two.ts", second)
    assert not result.complete
    assert result.diagnostics[-1].code == "I18N004"
    assert result.diagnostics[-1].related[0].path == "one.ts"
    assert result.catalogs.id_catalogs == {"ru": {"org.label": "one.ts"}}
    assert result.catalogs.plans["two.ts"]["changed"] == [IdKey("org.label")]


def check_extraction(code: str, expected: list[Message]) -> Analysis:
    Path("pyproject.toml").write_text('[project]\nname="demo"')
    Path("main.py").write_text(code, encoding="utf-8")
    result = analyze(ProjectLocator().discover(Path.cwd()))
    assert result.messages == {m.key: m for m in expected}
    output = CliRunner().invoke(app, ["i18n", "extract", "--format", "json"])
    assert output.exit_code == int(not result.complete), output.output
    report = json.loads(output.stdout)
    assert report["complete"] == result.complete
    assert report["messages"] == [
        asdict(m) for m in sorted(expected, key=lambda m: repr(m.key))
    ]
    assert report["diagnostics"] == json.loads(
        json.dumps(result.diagnostics, default=asdict)
    )
    return result


@pytest.mark.parametrize("reference_first", [True, False])
def test_python_annotation_blocks(tmp_path, monkeypatch, reference_first):
    monkeypatch.chdir(tmp_path)
    block = r"""#: Выберите "слой"\n
#:
#: Выберите "слой"\n
#% "Open \"map\"\n"
#% "C:\\maps\\%n"
#~ area map viewer
qtTrId("demo.open", count)
"""
    reference = 'qtTrId("demo.open", count)\n'
    code = (
        reference + block if reference_first else block + reference
    ) + block
    code += r"""#: Next action
#= menu.save
#~ path C:\maps\new
#~ label "Save as"
QT_TRANSLATE_NOOP("Panel", "Save")  #: inline
QT_TRANSLATE_NOOP("Panel", "Close")
"""
    lines = [1, 8, 15] if reference_first else [7, 8, 15]
    hint = r'Выберите "слой"\n'
    expected = [
        Message(
            "",
            'Open "map"\nC:\\maps\\%n',
            numerus=True,
            id="demo.open",
            locations=[Location("main.py", n, 1) for n in lines],
            extra_comments=[hint, "", hint],
            annotations=["#~ area map viewer"],
        ),
        Message(
            "Panel",
            "Save",
            locations=[Location("main.py", 20, 1)],
            extra_comments=["Next action"],
            annotations=[
                "#= menu.save",
                r"#~ path C:\maps\new",
                '#~ label "Save as"',
            ],
        ),
        Message("Panel", "Close", locations=[Location("main.py", 21, 1)]),
    ]
    result = check_extraction(code, expected)
    assert result.complete and not result.diagnostics


def test_python_annotation_shared_lines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = """#: Button
#: Start
QT_TRANSLATE_NOOP("P", "Run")
#: Menu
#: Start
QT_TRANSLATE_NOOP("P", "Run")
#: Button
#: Start
QT_TRANSLATE_NOOP("P", "Run")"""
    expected = Message(
        "P",
        "Run",
        locations=[Location("main.py", n, 1) for n in (3, 6, 9)],
        extra_comments=["Button", "Start", "Menu", "Start"],
    )
    result = check_extraction(code, [expected])
    assert result.complete and not result.diagnostics


def test_python_annotation_blank_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = """#: Detached
#% "Detached"
#= old
#~ field old

#: Attached
qtTrId("demo.missing")
"""
    location = Location("main.py", 7, 1)
    expected = Message(
        "",
        None,
        id="demo.missing",
        locations=[location],
        extra_comments=["Attached"],
    )
    result = check_extraction(code, [expected])
    (issue,) = result.diagnostics
    assert not result.complete and issue.code == "I18N003"
    assert (
        issue.location == location
        and issue.reason == "Missing source for demo.missing"
    )


def test_python_annotation_same_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = """#: Ambiguous
#% "Wrong"
#= wrong
#~ area wrong
QT_TRANSLATE_NOOP("P","A"); QT_TRANSLATE_NOOP("P","B")
QT_TRANSLATE_NOOP("P","C")"""
    expected = [
        Message("P", s, locations=[Location("main.py", line, col)])
        for s, line, col in [("A", 5, 1), ("B", 5, 29), ("C", 6, 1)]
    ]
    result = check_extraction(code, expected)
    assert not result.complete
    assert [(d.code, d.location, d.reason) for d in result.diagnostics] == [
        ("I18N002", Location("main.py", 5, col), "Ambiguous annotation")
        for col in (1, 29)
    ]


def test_binding_specific_call_and_annotation_ambiguity():
    result = extract("""
        from PyQt5.QtCore import QObject
        class Panel(QObject): pass
        Panel.tr("Explicit")
        #: Ambiguous
        QT_TRANSLATE_NOOP("P", "A"); QT_TRANSLATE_NOOP("P", "B")
    """)
    assert not result.complete
    assert len(result.diagnostics) == 3
    assert all(not m.extra_comments for m in result.messages.values())


def test_wrapper_comment_and_constant():
    result = extract("""
        def display(text):
            return QCoreApplication.translate("Panel",text,"noun")
        LABEL="Open"
        display(LABEL)
    """)
    assert result.complete
    assert list(result.messages) == [TextKey("Panel", "Open", "noun")]


def test_incomplete_inputs_and_conflicts(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="demo"')
    project = ProjectLocator().discover(tmp_path)
    (tmp_path / "source.py").write_bytes(
        b"# coding: latin-1\n"
        b'def translate(t): return QCoreApplication.translate("P",t)\n'
        b'translate("caf\xe9")\n'
    )
    (tmp_path / "different.py").write_bytes(b"# coding: bad-encoding\n")
    result = analyze(project)
    assert not result.complete
    assert list(result.messages) == [TextKey("P", "café")]
    rule = {
        "name": "source.translate",
        "context": "Other",
        "source-argument": 0,
    }
    project.qgsmith_settings["i18n"] = {
        "functions": [rule],
        "include": ["**/source.py"],
    }
    result = analyze(project)
    assert not result.messages
    assert result.diagnostics[0].code == "I18N004"
    project.qgsmith_settings["i18n"] = {"functions": [rule, rule]}
    assert "duplicate" in analyze(project).diagnostics[0].reason


def test_repeated_and_conflicting_references():
    result = extract("""
        from PyQt6.QtCore import QCoreApplication as App
        App.translate("Panel","Items",None,n=count)
        App.translate("Panel","Items","",count)
        App.translate("Panel","Items","verb")
        App.translate("Panel","Items")
        QT_TRID_NOOP("org.unknown")
        QT_TRID_NOOP("")
    """)
    assert not result.complete
    assert {d.code for d in result.diagnostics} == {"I18N004", "I18N003"}
    assert len(result.messages[TextKey("Panel", "Items")].locations) == 3
    assert TextKey("Panel", "Items", "verb") in result.messages


def test_import_cycle_and_shadowed_comprehension():
    result = extract(
        """
        from .helper import loop
        from PyQt6.QtCore import QCoreApplication as App
        tr=App.translate
        [tr('Noise','Ignored') for tr in callbacks]
        tr('Panel','Keep')
        loop('Ignored')
    """,
        "from .main import loop",
    )
    assert list(result.messages) == [TextKey("Panel", "Keep")]
    assert any("Cyclic import" in d.reason for d in result.diagnostics)


def test_custom_id_marker_and_nested_class(tmp_path):
    (tmp_path / "pyproject.toml").write_text("""[project]
name="demo"
[[tool.qgsmith.i18n.functions]]
name="lib.lookup"
id-argument=0
count-argument=1
""")
    (tmp_path / "panel.py").write_text("""from lib import lookup
from PyQt6.QtCore import QObject
class Outer:
    class Inner(QObject):
        def display(self):
            self.tr("Open")
            #: First
            #: Second
            #% "%n files"
            lookup("demo." + "count", size,)
""")
    result = analyze(ProjectLocator().discover(tmp_path))
    assert result.complete
    assert TextKey("Inner", "Open") in result.messages
    message = result.messages[IdKey("demo.count")]
    assert message.numerus and message.extra_comments == ["First", "Second"]


def test_reassigned_translator_is_distinct_from_unrelated_callable():
    result = extract("""
        lookup=QCoreApplication.translate
        lookup=unrelated
        lookup("Noise","Text")
        factory=First
        factory=Second
        factory("data")
    """)
    assert not result.messages
    (issue,) = result.diagnostics
    assert issue.code == "I18N002" and "lookup" in issue.reason


@pytest.mark.parametrize("reverse", [False, True])
def test_library_id_functions_and_local_marker(reverse):
    result = extract(
        """
        from .helper import QT_TRID_NOOP as mark
        from translation_lib import qtTrId as lookup
        import translation_lib as lib
        #% "Open"
        key = mark("panel.open")
        lookup(key)
        #% "%n files"
        lib.QT_TRID_N_NOOP("panel.files")
        lib.qtTrId("panel.files", n=count)
    """,
        "def QT_TRID_NOOP(identifier): return identifier",
        reverse,
    )
    assert result.complete, result.diagnostics
    assert set(result.messages) == {IdKey("panel.open"), IdKey("panel.files")}
    for message in result.messages.values():
        assert len(message.locations) == 2
    assert result.messages[IdKey("panel.files")].numerus
    assert result.messages[IdKey("panel.open")].source == "Open"
