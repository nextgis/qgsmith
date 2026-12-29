# SPDX-License-Identifier: GPL-2.0-or-later

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.catalogs.reader import Lookup, read_catalog
from qgsmith.features.i18n.catalogs.storage import CatalogWrites
from qgsmith.features.i18n.catalogs.update import CatalogUpdate
from qgsmith.features.i18n.model import IdKey, TextKey
from qgsmith.features.project.context import ProjectLocator
from qgsmith.infrastructure.filesystem.atomic import commit_files

TS = """<?xml version="1.0"?>
<!DOCTYPE TS>
<TS version="2.1" language="ru" sourcelanguage="en" xmlns:x="urn:test">
<dependencies><dependency catalog="base"/></dependencies>
<context><name>P</name><!-- keep --><message id="tech" x:state="ok">
<location filename="old.py" line="2"/><source>Open</source>
<oldsource>Before</oldsource><extracomment>Old hint</extracomment>
<translatorcomment>Leave me</translatorcomment>
<translation variants="yes"><lengthvariant>Открыть</lengthvariant>
<lengthvariant>Откр.</lengthvariant></translation><x:custom flag="1"/>
</message><message numerus="yes"><source>%n files</source>
<translation><numerusform>%n файл</numerusform>
<numerusform>%n файла</numerusform>
<numerusform>%n файлов</numerusform></translation></message>
</context></TS>"""

XLF = """<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"
 xmlns:ext="urn:test"><file source-language="en" target-language="ru"
 original="old.py"><body><group restype="x-trolltech-linguist-context"
 resname="P"><trans-unit id="tech" approved="yes" ext:attr="1">
 <source>Open</source><target>Откр<g id="x">ыть</g></target>
 <note from="translator">Keep</note><ext:data>yes</ext:data>
 </trans-unit></group></body></file></xliff>"""

SOURCE = """#: New hint
QCoreApplication.translate("P","Open")
QCoreApplication.translate("P","%n files", n=count)
QCoreApplication.translate("P","New")
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["ru.ts"]
""")
    Path("main.py").write_text(SOURCE)
    Path("ru.ts").write_text(TS)
    return ProjectLocator().discover()


def update(*args):
    return CliRunner().invoke(app, ["i18n", "update", "-f", "json", *args])


@pytest.mark.parametrize(
    "code",
    [
        "try:\n from PyQt6.QtCore import QCoreApplication\n"
        "except ImportError:\n from PyQt5.QtCore import QCoreApplication\n"
        'QCoreApplication.translate("P", "Open")',
        "from helpers import QT_TRANSLATE_N_NOOP as mark\n"
        'mark("P", "%n files")',
        "def QT_TRANSLATE_N_NOOP(context, source): return source\n"
        'QT_TRANSLATE_N_NOOP("P", "%n files")',
        "def QT_TRANSLATE_NOOP(context, source):\n"
        "    return QCoreApplication.translate(context, source)\n"
        'QT_TRANSLATE_NOOP("P", "Open")',
    ],
)
def test_recognized_import_keeps_active_translation(project, code):
    Path("main.py").write_text(code)
    result = update()
    assert result.exit_code == 0, result.output
    key = TextKey("P", "Open" if "Open" in code else "%n files")
    assert not read_catalog(Path("ru.ts").read_bytes()).entries[key].inactive


def test_module_capture_protects_qualified_translation(project):
    Path("main.py").write_text("""from PyQt5 import QtCore
QtCore.QCoreApplication.translate("P", "Open")
match value:
    case {"core": QtCore}:
        pass
""")
    assert update().exit_code == 1
    assert Path("ru.ts").read_text() == TS


def test_match_capture_blocks_update(project):
    Path("main.py").write_text("""TITLE = "Open"
def show(value):
    match value:
        case {"title": TITLE}:
            QCoreApplication.translate("P", TITLE)
""")
    assert update().exit_code == 1
    assert Path("ru.ts").read_text() == TS


def test_cleanup_failure_reports_created_file(project, monkeypatch):
    from qgsmith.infrastructure.filesystem.atomic import (
        CommitError,
        Replacement,
    )

    path = project.root / "new.ts"
    unlink = Path.unlink

    def fail(file, **kwargs):
        unlink(file, **kwargs)
        raise OSError("cleanup failed")

    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.raises(CommitError) as error:
        commit_files([Replacement(path, None, b"new")])
    assert path.read_bytes() == b"new"
    assert error.value.updated == [path]


def test_approval_scope_includes_other_writes(project):
    Path("main.py").write_text('QCoreApplication.translate("P", "Open")')
    Path("pyproject.toml").write_text(
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\nfiles=["*.ts"]'
    )
    Path("de.ts").write_text(
        '<TS version="2.1" language="de" sourcelanguage="en"/>'
    )
    result = update("--dry-run", "--no-obsolete", "--language", "ru")
    token = json.loads(result.stdout)["confirm_removal"]
    assert update("--no-obsolete", "--confirm-removal", token).exit_code == 1
    assert Path("ru.ts").read_text() == TS
    assert "Open" not in Path("de.ts").read_text()


@pytest.mark.parametrize(
    "settings,reason",
    [
        (
            '[tool.qgsmith.translations]\nts-files=["ru.ts"]',
            "tool.qgsmith.i18n",
        ),
        ('[tool.qgsmith.i18n]\nid-files=["ru.ts"]', "id-files"),
        ('[tool.qgsmith.i18n]\nfiles=["ru.ts"]\ncatalogs=[]', "either"),
        (
            '[[tool.qgsmith.i18n.catalogs]]\nfiles=["ru.ts"]\nlookup="ts"',
            "lookup",
        ),
        ("[[tool.qgsmith.i18n.catalogs]]\nfiles=[]", "lookup"),
        ('[tool.qgsmith.i18n]\nfiles=["../ru.ts"]', "relative"),
        (
            '[tool.qgsmith.i18n]\nfiles=["ru.ts"]\n[tool.qgsmith.i18n.domains.p]\ninclude=["*.py"]',
            "named domains",
        ),
    ],
)
def test_invalid_i18n_configuration(project, settings, reason):
    Path("pyproject.toml").write_text('[project]\nname="demo"\n' + settings)
    before = {p: p.read_bytes() for p in project.root.iterdir()}
    run = update()
    assert run.exit_code == 1
    report = json.loads(run.stdout)
    (issue,) = report["diagnostics"]
    assert issue["code"] == "I18N005" and reason in issue["reason"]
    assert not report["updated"] and not report["complete"]
    init = CliRunner().invoke(app, ["i18n", "add", "de", "-o", "de.ts"])
    assert init.exit_code == 1 and reason in init.output
    assert {p: p.read_bytes() for p in project.root.iterdir()} == before


def test_update_preserves_extensions_and_is_idempotent(project):
    path = Path("ru.ts")
    output = update()
    assert output.exit_code == 0, output.stdout
    assert json.loads(output.stdout)["updated"] == ["ru.ts"]
    data = path.read_bytes()
    catalog = read_catalog(data)
    assert (
        catalog.root.find("dependencies/dependency[@catalog='base']")
        is not None
    )
    assert (catalog.language, catalog.source_language) == ("ru", "en")
    assert b"<!-- keep -->" in data
    item = catalog.entries[TextKey("P", "Open")].element
    assert item.get("{urn:test}state") == "ok"
    assert item.find("{urn:test}custom[@flag='1']") is not None
    assert item.findtext("oldsource") == "Before"
    assert item.findtext("translatorcomment") == "Leave me"
    assert item.findtext("extracomment") == "New hint"
    assert item.find("location[@filename='main.py'][@line='2']") is not None
    assert [v.text for v in item.findall("translation/lengthvariant")] == [
        "Открыть",
        "Откр.",
    ]
    assert catalog.entries[TextKey("P", "%n files")].translations == (
        "%n файл",
        "%n файла",
        "%n файлов",
    )
    assert catalog.entries[TextKey("P", "New")].status == "unfinished"
    stamp = path.stat().st_mtime_ns
    assert json.loads(update().stdout)["updated"] == []
    assert path.read_bytes() == data and path.stat().st_mtime_ns == stamp


def test_xliff_preserves_inline_markup_and_notes(project):
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["ru.xlf"]""")
    path = Path("ru.xlf")
    path.write_text(XLF)
    output = update()
    assert output.exit_code == 0, output.stdout
    catalog = read_catalog(path.read_bytes())
    item = catalog.entries[TextKey("P", "Open")].element
    assert item.get("{urn:test}attr") == "1"
    assert item.findtext("target/g") == "ыть"
    assert item.findtext('note[@from="translator"]') == "Keep"
    assert item.findtext("{urn:test}data") == "yes"
    assert item.findtext('note[@from="developer"]') == "New hint"
    assert catalog.entries[TextKey("P", "%n files")].plural
    assert json.loads(update().stdout)["updated"] == []


@pytest.mark.parametrize(
    "bad",
    [
        "(",
        'QCoreApplication.translate("P",dynamic)',
        'QCoreApplication.translate("P","Open",n=count)',
    ],
)
def test_refuse_incomplete_or_conflicting_analysis(project, bad):
    Path("main.py").write_text(SOURCE + bad)
    assert update().exit_code == 1
    assert Path("ru.ts").read_text() == TS


def test_repeated_preparation_preserves_snapshot_and_plan(project):
    Path("main.py").write_text('QCoreApplication.translate("P", "New")')
    result = analyze(project, catalog_action="update")
    update = CatalogUpdate(project.root, result, True)
    snapshot = result.catalogs.snapshots["ru.ts"]
    original = ET.tostring(snapshot.catalog.root)
    token = update.preview()
    assert token and update.analysis.complete
    (first,) = CatalogWrites(project.root, update.analysis).prepare(token)
    assert set(read_catalog(first.data).entries) == {TextKey("P", "New")}
    assert ET.tostring(snapshot.catalog.root) == original
    assert Path("ru.ts").read_text() == TS
    assert update.write(token) == ["ru.ts"]
    assert Path("ru.ts").read_bytes() == first.data
    assert ET.tostring(snapshot.catalog.root) == original


def test_removal_preview_does_not_change_analysis(project):
    Path("main.py").write_text("")
    result = analyze(project, catalog_action="update")
    preview = CatalogUpdate(project.root, result, True)
    assert preview.preview()
    plan = preview.analysis.catalogs.plans["ru.ts"]
    assert not plan["vanished"] and len(plan["removed"]) == 2
    assert "removed" not in result.catalogs.plans["ru.ts"]
    assert CatalogUpdate(project.root, result, False).write(None) == ["ru.ts"]
    assert Path("ru.ts").read_text().count('type="vanished"') == 2


def test_vanished_retention_and_restoration(project):
    Path("main.py").write_text("")
    preview = json.loads(update("--dry-run").stdout)
    assert preview["confirm_removal"] is None
    assert len(preview["catalogs"]["ru.ts"]["vanished"]) == 2
    assert update("--no-obsolete").exit_code == 1
    assert update("--no-obsolete", "--confirm-removal", "wrong").exit_code == 1
    assert Path("ru.ts").read_text() == TS
    assert update().exit_code == 0
    assert Path("ru.ts").read_text().count('type="vanished"') == 2
    Path("main.py").write_text(SOURCE)
    assert update().exit_code == 0
    assert Path("ru.ts").read_text().count('type="unfinished"') == 3


def test_source_annotations_and_metadata_preview(project):
    Path("main.py").write_text("#= tech\n#~ domain maps\n" + SOURCE)
    preview = json.loads(update("--dry-run").stdout)
    assert len(preview["metadata_changes"]["ru.ts"]) == 2
    assert update().exit_code == 0
    item = read_catalog(Path("ru.ts").read_bytes()).entries[
        TextKey("P", "Open")
    ]
    assert item.element.findtext("extra-domain") == "maps"
    assert item.element.get("id") == "tech"
    assert (
        json.loads(update("--dry-run").stdout)["metadata_changes"]["ru.ts"]
        == []
    )


def test_invalid_extension_blocks_all_catalogs(project):
    path = Path("ru.ts")
    path.write_text(TS.replace("<location ", '<location custom="yes" '))
    original = path.read_bytes()
    assert update().exit_code == 1
    assert path.read_bytes() == original


@pytest.mark.parametrize("suffix", ["ts", "xlf"])
def test_metadata_update_from_subdirectory(project, suffix):
    root = project.root
    name = f"ru.{suffix}"
    if suffix == "xlf":
        Path(name).write_text(XLF)
    Path("pyproject.toml").write_text(f'''[project]
name="demo"
[tool.qgsmith]
description="Map"
about={{file="details.txt"}}
[tool.qgsmith.i18n]
files=["{name}"]''')
    Path("details.txt").write_text("Details")
    folder = root / "nested"
    folder.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(folder)
        preview = json.loads(update("--dry-run").stdout)
        keys = {
            (m["source"], m["disambiguation"])
            for m in preview["messages"]
            if m["context"] == "demo.metadata"
        }
        assert keys == {("Map", "description"), ("Details", "about")}
        run = update()
        assert run.exit_code == 0, run.stdout
        assert json.loads(update().stdout)["updated"] == []
    entries = read_catalog(Path(name).read_bytes()).entries
    assert TextKey("demo.metadata", "Details", "about") in entries


def test_direct_removal_plan_matches_confirmation(project, monkeypatch):
    Path("main.py").write_text("")
    preview = json.loads(update("--no-obsolete", "--dry-run").stdout)
    plan = preview["catalogs"]["ru.ts"]
    assert not plan["vanished"] and len(plan["removed"]) == 2
    before = Path("ru.ts").read_bytes()
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    args = ["i18n", "update", "--no-obsolete"]
    rejected = CliRunner().invoke(app, args, input="n\n")
    assert rejected.exit_code == 1 and Path("ru.ts").read_bytes() == before
    assert "0 vanished, 2 removed" in rejected.output
    accepted = CliRunner().invoke(app, args, input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert "0 vanished, 2 removed" in accepted.output
    assert not read_catalog(Path("ru.ts").read_bytes()).entries


@pytest.mark.parametrize("format_args", [["--json"], ["-f", "json"]])
def test_json_update_never_prompts(project, monkeypatch, format_args):
    Path("main.py").write_text("")
    monkeypatch.setattr(
        "qgsmith.cli.commands.i18n.confirm_removal",
        lambda *args: pytest.fail("JSON update tried to prompt"),
    )
    result = CliRunner().invoke(
        app, ["i18n", "update", "--no-obsolete", *format_args], input="y\n"
    )
    assert result.exit_code == 1, result.output
    assert Path("ru.ts").read_text() == TS
    report = json.loads(result.stdout)
    if format_args == ["--json"]:
        assert report["schemaVersion"] == 1
        report = report["data"]
    assert report["updated"] == [] and not report["complete"]


def test_remove_only_after_preview(project):
    Path("main.py").write_text("")
    assert update().exit_code == 0
    before = Path("ru.ts").read_bytes()
    preview = json.loads(update("--no-obsolete", "--dry-run").stdout)
    assert len(preview["catalogs"]["ru.ts"]["removed"]) == 2
    assert update("--no-obsolete").exit_code == 1
    assert Path("ru.ts").read_bytes() == before
    result = update(
        "--no-obsolete", "--confirm-removal", preview["confirm_removal"]
    )
    assert result.exit_code == 0, result.output
    assert not read_catalog(Path("ru.ts").read_bytes()).entries


def test_outdated_confirmation_rejected(project):
    Path("main.py").write_text("")
    token = json.loads(update("--dry-run", "--no-obsolete").stdout)[
        "confirm_removal"
    ]
    path = Path("ru.ts")
    path.write_text(TS.replace("Leave me", "Changed"))
    assert update("--no-obsolete", "--confirm-removal", token).exit_code == 1
    assert "Changed" in path.read_text() and "vanished" not in path.read_text()


def test_printed_removal_approval_is_bound_to_selected_root(
    project, monkeypatch
):
    import shlex

    Path("main.py").write_text("")
    Path("pyproject.toml").write_text(
        '[project]\nname="demo"\n[tool.qgsmith.i18n.domains.maps]\n'
        'include=["main.py"]\nfiles=["ru.ts"]\n'
    )
    other = project.root.parent / "plugin B's copy"
    other.mkdir()
    for name in ("pyproject.toml", "main.py", "ru.ts"):
        (other / name).write_bytes((project.root / name).read_bytes())
    before = (other / "ru.ts").read_bytes()
    runner = CliRunner()
    args = [
        "--project",
        str(other),
        "i18n",
        "update",
        "--no-obsolete",
        "--dry-run",
        "--locations",
        "relative",
        "--domain",
        "maps",
        "--language",
        "ru",
    ]
    preview = runner.invoke(app, args)
    assert preview.exit_code == 0, preview.output
    copied = shlex.split(
        next(
            line.removeprefix("After review: ")
            for line in preview.stdout.splitlines()
            if line.startswith("After review: ")
        )
    )[1:]
    assert copied[:2] == args[:2]
    assert copied[:-2] == [value for value in args if value != "--dry-run"]
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: (
            False if no_input else pytest.fail("must not inspect stdin")
        ),
    )
    assert (
        runner.invoke(
            app, [*args[:2], "i18n", "update", "--no-obsolete", "--no-input"]
        ).exit_code
        == 1
    )
    wrong = runner.invoke(app, ["--project", str(project.root), *copied[2:]])
    assert wrong.exit_code == 1
    assert (
        Path("ru.ts").read_bytes() == before == (other / "ru.ts").read_bytes()
    )
    result = runner.invoke(app, copied)
    assert result.exit_code == 0, result.output
    assert Path("ru.ts").read_bytes() == before
    assert not read_catalog((other / "ru.ts").read_bytes()).entries


def test_concurrent_edit_blocks_entire_batch(project):
    second = project.root / "other.ts"
    second.write_text(TS.replace('language="ru"', 'language="uk"'))
    project.qgsmith_settings["i18n"] = {"files": ["*.ts"]}
    result = analyze(project, catalog_action="compare")
    files = CatalogWrites(project.root, result).prepare()
    Path("ru.ts").write_text("concurrent")
    before = set(project.root.iterdir())
    with pytest.raises(ValueError, match="Concurrent"):
        commit_files(files)
    assert Path("ru.ts").read_text() == "concurrent"
    assert "old.py" in second.read_text()
    assert set(project.root.iterdir()) == before


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("existing", ["ts", "xlf"])
@pytest.mark.parametrize("suffix", ["ts", "xlf"])
def test_add_rejects_duplicate_primary(project, named, existing, suffix):
    Path("ru.ts").unlink()
    folder = Path("translations")
    folder.mkdir()
    old = folder / f"old.{existing}"
    old.write_text(TS if existing == "ts" else XLF, encoding="utf-8")
    settings = (
        '[tool.qgsmith.i18n.domains.maps]\ninclude=["*.py"]'
        if named
        else "[tool.qgsmith.i18n]"
    )
    settings += '\nfiles=["translations/*.ts","**/*.xlf"]\n'
    Path("pyproject.toml").write_text('[project]\nname="demo"\n' + settings)
    args = ["i18n", "add", "ru", "-o", f"translations/new.{suffix}"]
    if named:
        args += ["--domain", "maps"]
    before = {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 1, result.output
    assert "Ambiguous primary catalogs" in result.output
    assert str(old.as_posix()) in result.output and args[4] in result.output
    assert {
        p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()
    } == before


def test_add_rechecks_existing_primary_before_creation(project, monkeypatch):
    original = Path("ru.ts")
    changed = original.read_bytes().replace(b'language="ru"', b'language="fr"')

    def concurrent_edit(files):
        original.write_bytes(changed)
        return commit_files(files)

    monkeypatch.setattr(
        "qgsmith.features.i18n.catalogs.update.commit_files", concurrent_edit
    )
    result = CliRunner().invoke(app, ["i18n", "add", "fr", "-o", "fr.ts"])
    assert result.exit_code == 1 and "Concurrent change" in result.output
    assert original.read_bytes() == changed
    assert not Path("fr.ts").exists()


def test_add_distinguishes_domain_mode_and_language(project):
    Path("viewer.py").write_text(SOURCE)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n.domains.maps]
include=["main.py"]
catalogs=[
    {files=["ru.ts","ru*.ts","maps*.ts"], lookup="text"},
    {files=["ids*.ts"], lookup="id"},
]
[tool.qgsmith.i18n.domains.viewer]
include=["viewer.py"]
files=["viewer*.ts"]
""")
    original = Path("ru.ts").read_bytes()
    for path, language, domain in [
        ("viewer.ts", "ru", "viewer"),
        ("maps.ts", "fr", "maps"),
        ("ids.ts", "ru", "maps"),
    ]:
        args = ["i18n", "add", language, "-o", path, "--domain", domain]
        if path == "ids.ts":
            args.extend(["--lookup", "id"])
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        assert Path(path).exists()
    duplicate = CliRunner().invoke(
        app,
        [
            "i18n",
            "add",
            "RU",
            "-o",
            "ids2.ts",
            "--domain",
            "maps",
            "--lookup",
            "id",
        ],
    )
    assert duplicate.exit_code == 1
    assert "Ambiguous primary catalogs" in duplicate.output
    assert not Path("ids2.ts").exists()
    for path in ("viewer2.ts", "ids2.ts"):
        result = CliRunner().invoke(
            app,
            [
                "i18n",
                "add",
                "de",
                "-o",
                path,
                "--domain",
                "maps",
                "--lookup",
                "text",
            ],
        )
        assert result.exit_code == 1 and not Path(path).exists()
    assert Path("ru.ts").read_bytes() == original


@pytest.mark.parametrize("suffix", ["ts", "xlf"])
def test_add_and_changed_id_source(project, suffix):
    name = "ids." + suffix
    Path("pyproject.toml").write_text(f'''[project]
name="demo"
[tool.qgsmith.i18n]
catalogs=[{{files=["{name}"],lookup="id"}}]''')
    Path("main.py").write_text('#% "Old"\nqtTrId("org.id")')
    args = ["i18n", "add", "ru", "-o", name, "--lookup", "id"]
    assert CliRunner().invoke(app, args).exit_code == 0
    assert CliRunner().invoke(app, args).exit_code == 1
    data = Path(name).read_text()
    if suffix == "ts":
        data = data.replace(
            '<translation type="unfinished" />',
            "<translation>Старый</translation>",
        )
    else:
        data = data.replace(
            '<target xml:space="preserve" />',
            '<target xml:space="preserve">Старый</target>',
        )
    Path(name).write_text(data)
    Path("main.py").write_text('#% "New"\nqtTrId("org.id")')
    output = update()
    assert output.exit_code == 0, output.stdout
    entries = read_catalog(Path(name).read_bytes(), Lookup.ID).entries
    assert list(entries) == [IdKey("org.id")]
    entry = entries[IdKey("org.id")]
    assert (entry.source, entry.status, entry.translations) == (
        "New",
        "unfinished",
        ("Старый",),
    )
    assert "Old" in ET.tostring(entry.element, encoding="unicode")
