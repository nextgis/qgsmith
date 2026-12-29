# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import re
import shutil
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.catalogs.reader import read_catalog
from qgsmith.features.i18n.model import TextKey

TS = """<TS version="2.1" language="ru" sourcelanguage="en"><context>
<name>P</name><message><source>Hello</source><translation>Привет</translation>
</message></context></TS>"""
qt = pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)


def run(*args):
    return CliRunner().invoke(app, ["i18n", *args])


@pytest.mark.parametrize("width", [40, 80, 120])
def test_stats_adapts_to_unicode_catalog_and_aligns_counts(
    tmp_path, monkeypatch, width
):
    from rich.cells import cell_len

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", str(width))
    catalog = "地図 " + "測" * 10 + ".ts"
    Path("pyproject.toml").write_text(
        f'[project]\nname="demo"\n[tool.qgsmith.i18n]\nfiles=["{catalog}"]\n'
    )
    Path("__init__.py").write_text(
        'QCoreApplication.translate("P", "Hello")\n'
    )
    Path(catalog).write_text(TS)
    result = run("stats", "--color", "never")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert all(cell_len(line) <= width for line in lines)
    assert catalog in result.stdout and "100.0%" in result.stdout
    if width == 120:
        header, row = lines
        assert cell_len(
            header[: header.index("Total") + len("Total")]
        ) == cell_len(row[: row.index("1") + 1])
    else:
        assert "Total: 1" in lines and "Progress: 100.0%" in lines


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["src/demo/demo/demo_{language}.ts"]""")
    folder = Path("src/demo/demo")
    folder.mkdir(parents=True)
    Path("src/demo/main.py").write_text(
        'QCoreApplication.translate("P", "Hello")'
    )
    return folder


def test_command_order_and_errors():
    names = (
        "setup add list remove update check stats "
        "compile convert merge extract"
    ).split()
    help_text = run("-h").stdout
    offsets = [
        help_text.index(f" {name} ", help_text.index("Commands"))
        for name in names
    ]
    assert offsets == sorted(offsets)
    for name in names:
        assert run(name, "-h").exit_code == 0
    assert "without reading or writing catalogs" in run("extract", "-h").stdout
    for name in ["export", "import", "init"]:
        assert run(name).exit_code == 2
    for args in [
        ("add", "not_a_locale"),
        ("update", "--write"),
        ("update", "--dry-run", "--confirm-removal", "no"),
    ]:
        result = (
            run(*args, "-f", "json") if args[0] == "update" else run(*args)
        )
        assert result.exit_code == 2 and not result.stdout


def test_add_check_update_and_stats(project):
    assert run("add", "ru").exit_code == 0
    ru = project / "demo_ru.ts"
    assert ru.exists()
    before = ru.read_bytes()
    assert run("check", "--strict").exit_code == 0
    Path("src/demo/main.py").write_text(
        'QCoreApplication.translate("P", "Hello")\n'
        'QCoreApplication.translate("P", "New")'
    )
    assert run("check").exit_code == 0
    assert run("check", "--strict").exit_code == 1
    assert "added: P: New" in run("update", "--dry-run").stdout
    assert ru.read_bytes() == before
    assert run("add", "de").exit_code == 0
    de = project / "demo_de.ts"
    german = de.read_bytes()
    assert run("update", "-l", "ru").exit_code == 0
    assert ru.read_bytes() != before and de.read_bytes() == german
    assert run("check", "--strict").exit_code == 0
    Path("src/demo/main.py").write_text("(")
    assert run("stats").exit_code == 0
    stats = json.loads(run("stats", "-l", "DE", "-f", "json").stdout)
    assert stats["catalog_languages"] == {de.as_posix(): "de"}
    assert stats["complete"] and stats["command"] == "stats"
    preview = json.loads(run("update", "--dry-run", "-f", "json").stdout)
    assert not preview["complete"] and preview["confirm_removal"] is None
    assert "After review" not in run("update", "--dry-run").stdout


def test_location_modes(project):
    main = Path("src/demo/main.py")
    main.write_text(
        'QCoreApplication.translate("P", "A")\n\n'
        'QCoreApplication.translate("P", "B")'
    )
    assert run("add", "ru", "--locations", "relative").exit_code == 0
    path = project / "demo_ru.ts"
    assert 'line="+2"' in path.read_text()
    main.write_text('QCoreApplication.translate("P", "A")')
    assert run("update").exit_code == 0
    assert 'line="+2"' in path.read_text()
    assert run("update", "--locations", "absolute").exit_code == 0
    assert 'line="3"' in path.read_text()
    assert run("update", "--locations", "none").exit_code == 0
    assert "<location" not in path.read_text()


def test_repeated_filters(project):
    for lang in ("ru", "de", "fr"):
        assert run("add", lang).exit_code == 0
    result = run("stats", "-l", "ru", "-l", "de", "-f", "json")
    assert set(json.loads(result.stdout)["catalog_languages"].values()) == {
        "ru",
        "de",
    }
    assert run("stats", "-l", "ru", "-l", "it").exit_code == 1


def test_batch_validation_precedes_writes(project):
    primary = project / "demo_de.ts"
    primary.write_text(TS.replace('language="ru"', 'language="de"'))
    (project / "demo_ru.ts").write_text(TS)
    assert run("convert", "--to", "ts", "-o", "out").exit_code == 0
    before = primary.read_bytes()
    folder = Path("out/@default/text")
    assert (folder / "de.ts").read_bytes() == before
    (folder / "de.ts").write_text(
        primary.read_text().replace("Привет", "Hallo")
    )
    (folder / "ru.ts").write_text(TS.replace("Hello", "Other"))
    assert run("merge", "out").exit_code == 1
    assert primary.read_bytes() == before
    assert run("merge", "out", "-l", "de").exit_code == 0
    assert "Hallo" in primary.read_text()


def test_batch_merge_missing_and_ambiguous_inputs(project):
    primary = project / "demo_ru.ts"
    primary.write_text(TS)
    missing = project / "demo_de.ts"
    missing.write_text(TS.replace('language="ru"', 'language="de"'))
    before = missing.read_bytes()
    folder = Path("out/@default/text")
    folder.mkdir(parents=True)
    (folder / "ru.ts").write_text(TS.replace("Привет", "Здравствуйте"))
    duplicate = folder / "ru.po"
    duplicate.touch()
    rejected = run("merge", "out")
    assert rejected.exit_code == 1
    assert "Ambiguous translations for ru" in rejected.output
    assert primary.read_text() == TS
    duplicate.unlink()
    preview = run("merge", "out", "--dry-run")
    assert preview.exit_code == 0, preview.output
    assert f"No incoming catalog for {missing}" in preview.stdout
    assert primary.read_text() == TS
    result = run("merge", "out")
    assert result.exit_code == 0, result.output
    assert f"No incoming catalog for {missing}" in result.stdout
    assert "Здравствуйте" in primary.read_text()
    assert missing.read_bytes() == before


def test_batch_overwrite_requires_force_even_for_preview(project):
    primary = project / "demo_ru.ts"
    primary.write_text(TS)
    target = Path("out/@default/text/ru.ts")
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous")
    args = ("convert", "--to", "ts", "-o", "out")
    for options in [("--dry-run",), ()]:
        result = run(*args, *options)
        assert result.exit_code == 1 and "already exists" in result.output
        assert target.read_bytes() == b"previous"
    assert run(*args, "--force", "--dry-run").exit_code == 0
    assert target.read_bytes() == b"previous"
    assert run(*args, "--force").exit_code == 0
    assert target.read_bytes() == primary.read_bytes()


@qt
def test_batch_exchange(project):
    primary = project / "demo_ru.ts"
    primary.write_text(TS)
    args = ["convert", "--to", "po", "-o", "exchange"]
    assert run(*args, "--dry-run").exit_code == 0
    assert not Path("exchange").exists()
    result = run(*args)
    assert result.exit_code == 0, result.output
    po = Path("exchange/@default/text/ru.po")
    po.write_text(po.read_text().replace("Привет", "Здравствуйте"))
    assert run("merge", "exchange", "--dry-run").exit_code == 0
    assert primary.read_text() == TS
    assert run("merge", "exchange").exit_code == 0
    assert "Здравствуйте" in primary.read_text()


@pytest.mark.parametrize("source", ["ts", "xlf"])
@pytest.mark.parametrize("target", ["ts", "xlf"])
def test_xml_merge(project, source, target):
    xliff = """<xliff version="1.2"
    xmlns="urn:oasis:names:tc:xliff:document:1.2">
    <file original="a.py" source-language="en" target-language="ru"><body>
    <group resname="P" restype="x-trolltech-linguist-context">
    <trans-unit id="tech" approved="yes"><source>Hello</source>
    <target>Привет</target><note from="translator">Keep</note>
    </trans-unit></group></body></file></xliff>"""
    catalogs = {"ts": TS, "xlf": xliff}
    src = Path(f"incoming.{source}")
    dst = project / f"demo_ru.{target}"
    src.write_text(catalogs[source].replace("Привет", "Здравствуйте"))
    dst.write_text(
        catalogs[target].replace(
            "<source>", '<location filename="a.py" line="2"/><source>'
        )
        if target == "ts"
        else xliff
    )
    result = run("merge", str(dst), str(src))
    assert result.exit_code == 0, result.output
    assert "Здравствуйте" in dst.read_text() and "a.py" in dst.read_text()
    if target == "xlf":
        assert 'id="tech"' in dst.read_text() and "Keep" in dst.read_text()


def test_json_config_errors(project):
    Path("pyproject.toml").write_text("[project")
    for name in ("stats", "extract", "check", "update"):
        result = run(name, "-f", "json")
        assert result.exit_code == 1
        data = json.loads(result.stdout)
        assert data["command"] == name and not data["complete"]
        assert data["diagnostics"][0]["code"] == "I18N005"


def test_extract_does_not_open_catalog(project):
    catalog = project / "demo_ru.ts"
    catalog.write_bytes(b"not XML")
    result = run("extract")
    assert result.exit_code == 0 and "P: Hello" in result.output
    assert "src/demo/main.py:1:1" in result.output
    assert "TextKey(" not in result.output
    assert catalog.read_bytes() == b"not XML"
    assert run("check").exit_code == 1


def test_missing_configuration(project):
    Path("pyproject.toml").write_text('[project]\nname="demo"')
    created = run("add", "de", "-o", "src/demo/de.ts")
    assert created.exit_code == 0 and "Not configured" in created.output
    for args in [("stats",), ("update", "--dry-run"), ("update",)]:
        result = run(*args)
        assert result.exit_code == 1
        assert "No configured catalogs" in result.output


def test_add_mode_and_glob(project):
    Path("pyproject.toml").write_text("""[project]
name="demo"
[[tool.qgsmith.i18n.catalogs]]
lookup="id"
files=["src/demo/demo/*.ts"]""")
    Path("src/demo/main.py").write_text('#% "Title"\nqtTrId("org.title")')
    assert run("add", "fr").exit_code == 0
    assert 'id="org.title"' in (project / "fr.ts").read_text()
    assert run("add", "de", "--lookup", "text").exit_code == 1
    assert not (project / "de.ts").exists()


@pytest.mark.parametrize("format_args", [[], ["--json"], ["-f", "json"]])
def test_partial_commit_reports_actual_paths(
    project, monkeypatch, format_args
):
    for language in ["de", "ru"]:
        assert run("add", language).exit_code == 0
    with Path("src/demo/main.py").open("a") as source:
        source.write('\nQCoreApplication.translate("P", "New")')
    original = os.replace

    def fail_second(src, dst):
        if Path(dst).name == "demo_ru.ts":
            raise OSError("replacement failed")
        original(src, dst)

    monkeypatch.setattr(os, "replace", fail_second)
    result = run("update", *format_args)
    assert result.exit_code == 3, result.output
    updated = (project / "demo_de.ts").as_posix()
    if format_args:
        report = json.loads(result.stdout)
        if format_args == ["--json"]:
            report = report["data"]
        assert report["updated"] == [updated]
        assert not report["complete"]
        assert "--dry-run" in report["diagnostics"][0]["fix"]
    else:
        assert f"Updated {updated}" in result.stdout
        assert "--dry-run" in result.stderr
    assert "New" in (project / "demo_de.ts").read_text()
    assert "New" not in (project / "demo_ru.ts").read_text()


@qt
def test_compile_checks_final_paths_and_isolates_selection(project):
    (project / "demo_ru.ts").write_text(TS)
    existing = Path("src/demo/demo_ru.qm")
    existing.write_bytes(b"old")
    result = run("compile", "-o", "src")
    assert result.exit_code == 1 and "outside plugin sources" in result.output
    assert existing.read_bytes() == b"old" and not Path("src/i18n").exists()
    assert run("compile").exit_code == 0
    manifest = Path("build/demo/i18n/catalogs.json")
    before = manifest.read_bytes()
    assert run("compile", "-l", "ru").exit_code == 0
    assert Path("build/demo/selections/@all/ru/i18n/catalogs.json").exists()
    assert manifest.read_bytes() == before


@qt
def test_compile_partial_write_reports_published_files(project, monkeypatch):
    assert run("add", "de").exit_code == 0
    assert run("add", "ru").exit_code == 0
    original = os.link

    def fail(source, target, *args, **kwargs):
        if Path(target).name == "demo_ru.qm":
            raise OSError("replacement failed")
        return original(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        result = run("compile", "--json")
    assert result.exit_code == 3, result.output
    data = json.loads(result.stdout)["data"]
    assert any(Path(path).name == "demo_de.qm" for path in data["updated"])
    assert all(Path(path).is_file() for path in data["updated"])
    assert all(Path(path).name != "demo_ru.qm" for path in data["updated"])
    assert "rerun i18n compile" in data["recovery"]
    assert run("compile", "--json").exit_code == 0


def test_merge_multiple_sources(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = Path("base.ts")
    extra = (
        "<message><source>Bye</source>"
        "<translation>Пока</translation></message>"
    )
    target.write_text(TS.replace("</context>", extra + "</context>"))
    first, second = Path("one.ts"), Path("two.ts")
    first.write_text(TS.replace("Привет", "Здравствуйте"))
    second.write_text(
        TS.replace("Hello", "Bye").replace("Привет", "До встречи")
    )
    before = {p: p.read_bytes() for p in (target, first, second)}
    args = ["merge", str(target), str(first), str(second)]
    assert run(*args, "--dry-run").exit_code == 0
    assert all(p.read_bytes() == data for p, data in before.items())
    result = run(*args)
    assert result.exit_code == 0, result.output
    assert (
        "Здравствуйте" in target.read_text()
        and "До встречи" in target.read_text()
    )
    assert all(p.read_bytes() == before[p] for p in (first, second))
    assert run("merge", str(target)).exit_code == 2
    assert run(*args, str(target)).exit_code == 1


@pytest.mark.parametrize("preview", [[], ["--dry-run"]])
def test_merge_conflicts_are_atomic(tmp_path, monkeypatch, preview):
    monkeypatch.chdir(tmp_path)
    Path("base.ts").write_text(TS)
    Path("a.ts").write_text(TS.replace("Привет", "Здравствуйте"))
    Path("b.ts").write_text(TS.replace("Привет", "Добрый день"))
    for sources in [("a.ts", "b.ts"), ("b.ts", "a.ts")]:
        result = run("merge", "base.ts", *sources, *preview)
        assert result.exit_code == 1, result.output
        for value in (
            "a.ts",
            "b.ts",
            "P: Hello",
            "Здравствуйте",
            "Добрый день",
        ):
            assert value in result.output
        assert Path("base.ts").read_text() == TS
    Path("b.ts").write_bytes(Path("a.ts").read_bytes())
    assert run("merge", "base.ts", "a.ts", "b.ts", *preview).exit_code == 0


@qt
def test_standalone_conversion_and_merge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("ru.ts").write_text(TS)
    result = run("convert", "ru.ts", "ru.po")
    assert result.exit_code == 0, result.output
    assert "already exists" in run("convert", "ru.ts", "ru.po").output
    assert run("convert", "ru.ts", "ru.po", "--force").exit_code == 0
    po = Path("ru.po")
    po.write_text(po.read_text().replace("Привет", "Здравствуйте"))
    Path("other.ts").write_text(TS.replace("Привет", "Добрый день"))
    conflict = run("merge", "ru.ts", "ru.po", "other.ts")
    assert (
        conflict.exit_code == 1
        and "Conflicting translations" in conflict.output
    )
    assert Path("ru.ts").read_text() == TS
    result = run("merge", "ru.ts", "ru.po")
    assert result.exit_code == 0, result.output
    entry = read_catalog(Path("ru.ts").read_bytes()).entries[
        TextKey("P", "Hello")
    ]
    assert entry.translations == ("Здравствуйте",)
    assert "No changes" in run("merge", "ru.ts", "ru.po").stdout


@pytest.mark.parametrize(
    "code,comment",
    [
        (
            '@register(title=QCoreApplication.translate("P", "Hello"))\n'
            "class C: pass",
            "",
        ),
        ('class C(title=QCoreApplication.translate("P", "Hello")): pass', ""),
        (
            'def label(s, *, meaning="verb", n=-1):\n'
            ' return QCoreApplication.translate("P",s,meaning,n)\n'
            'label("Hello")',
            "verb",
        ),
        (
            'def label(s, meaning="verb"):\n'
            ' return QCoreApplication.translate("P",s,meaning)\n'
            'label("Hello", "noun")',
            "noun",
        ),
    ],
)
def test_active_translation_survives_update(project, code, comment):
    Path("src/demo/main.py").write_text(code)
    t = project / "demo_ru.ts"
    note = f"<comment>{comment}</comment>" if comment else ""
    t.write_text(TS.replace("<translation>", note + "<translation>"))
    result = run("update", "-f", "json")
    assert result.exit_code == 0, result.output
    plan = json.loads(result.stdout)["catalogs"][str(t.as_posix())]
    assert len(plan["unchanged"]) == 1 and not plan["added"]
    assert "vanished" not in t.read_text() and "Привет" in t.read_text()


def test_ambiguous_outer_alias_blocks_update(project):
    Path("src/demo/main.py").write_text("""lookup = QCoreApplication.translate
def title(): return lookup("P", "Hello")
if use_alternative: lookup = alternative""")
    t = project / "demo_ru.ts"
    t.write_text(TS)
    result = run("update")
    assert result.exit_code == 1 and "I18N002" in result.output
    assert t.read_text() == TS


def test_designer_comment(project):
    Path("src/demo/main.py").write_text("")
    Path("src/demo/p.ui").write_text("""<ui><class>P</class><widget>
    <property name="title"><string><!--prefix-->Hel<!--mid-->lo</string>
    </property></widget></ui>""")
    assert "P: Hello" in run("extract").output


def test_batch_repair_and_empty_progress(project):
    target = project / "demo_ru.ts"
    target.write_text(TS.replace("Привет", ""))
    assert run("stats").stdout.split()[-1] == "0.0%"
    folder = Path("out/@default/text")
    folder.mkdir(parents=True)
    target.write_text(TS.replace("Hello", "Hello %1"))
    (folder / "ru.ts").write_text(
        target.read_text().replace("Привет", "Привет %1")
    )
    preview = run("merge", "out", "--dry-run")
    assert "translations: 1" in preview.output
    assert "Привет %1" not in target.read_text()
    assert run("merge", "out").exit_code == 0
    assert "Привет %1" in target.read_text()


def test_filtered_export_protects_other_domains(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n.domains.A]
include=["a/**"]
files=["a/ru.ts"]
[tool.qgsmith.i18n.domains.B]
include=["b/**"]
files=["out/A/text/ru.ts"]""")
    primary = Path("out/A/text/ru.ts")
    primary.parent.mkdir(parents=True)
    primary.write_text(TS)
    Path("a").mkdir()
    Path("a/ru.ts").write_text(TS.replace("Привет", "Другой"))
    result = run("convert", "--to", "ts", "-o", "out", "-d", "A", "--force")
    assert result.exit_code == 1 and "overlaps" in result.output
    assert primary.read_text() == TS


@pytest.fixture
def mixed_catalogs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
catalogs=[{files=["ru.ts"],lookup="text"},{files=["ids.ts"],lookup="id"}]""")
    Path("main.py").write_text('QCoreApplication.translate("P","Hello")')
    Path("ru.ts").write_text(TS)
    ids = Path("ids.ts")
    ids.write_text(
        TS.replace("<message>", '<message id="demo.start">').replace(
            "Привет", "Другой"
        )
    )
    return ids


def test_force_cannot_override_configured_lookup(mixed_catalogs):
    before = mixed_catalogs.read_bytes()
    result = run("convert", "ru.ts", "ids.ts", "--force")
    assert result.exit_code == 1 and "lookup mode" in result.output
    assert mixed_catalogs.read_bytes() == before


def test_no_cross_lookup_merge(mixed_catalogs):
    Path("extra.ts").write_text(TS)
    for options in [[], ["--dry-run"]]:
        result = run("merge", "ru.ts", "extra.ts", "ids.ts", *options)
        assert result.exit_code == 1 and "lookup mode" in result.output
        assert Path("ru.ts").read_text() == TS


@qt
def test_last_id_and_physical_collision(mixed_catalogs):
    assert run("update").exit_code == 0
    assert "vanished" in mixed_catalogs.read_text()
    assert run("check", "--release").exit_code == 0
    assert run("compile").exit_code == 0
    manifest = json.loads(Path("build/demo/i18n/catalogs.json").read_text())[
        "catalogs"
    ]
    assert [item["mode"] for item in manifest] == ["text"]
    Path("main.py").write_text('#% "Start"\nqtTrId("demo.start")')
    Path("ru.ts").write_text(
        TS.replace(">P<", "><").replace("Hello", "demo.start")
    )
    result = run("check", "--release")
    assert result.exit_code == 1 and "collides with ID" in result.output


@pytest.mark.parametrize(
    "incoming",
    [
        '<translation variants="yes"><lengthvariant>Кр.</lengthvariant>'
        "</translation>",
        '<translation type="unfinished">Привет</translation>',
        "<translatorcomment>Note</translatorcomment>"
        "<translation>Привет</translation>",
    ],
)
def test_structured_merge_refuses_loss(project, incoming):
    target = project / "demo_ru.ts"
    target.write_text(TS)
    Path("a.ts").write_text(TS)
    Path("b.ts").write_text(
        TS.replace("<translation>Привет</translation>", incoming)
    )
    for sources in [("a.ts", "b.ts"), ("b.ts", "a.ts")]:
        assert run("merge", str(target), *sources).exit_code == 1
        assert target.read_text() == TS
    if "lengthvariant" in incoming:
        assert run("merge", str(target), "b.ts").exit_code == 1
        assert target.read_text() == TS


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_processing_instruction_blocks_loss(project, encoding):
    target = project / "demo_ru.ts"
    data = ('<?xml-stylesheet href="style.xsl"?>' + TS).encode(encoding)
    target.write_bytes(data)
    result = run("update")
    assert result.exit_code == 1 and "instructions" in result.output
    assert target.read_bytes() == data


@qt
def test_missing_po_metadata_and_mislabeled_xml(project):
    target = project / "demo_ru.ts"
    target.write_text(
        TS.replace(
            "<source>", '<location filename="a.py" line="1"/><source>'
        ).replace(
            "<translation>", "<extracomment>Hint</extracomment><translation>"
        )
    )
    original = target.read_bytes()
    assert run("convert", str(target), "out.po").exit_code == 0
    po = Path("out.po")
    po.write_text(
        "".join(
            line
            for line in po.read_text().splitlines(True)
            if not line.startswith("#")
        ).replace("Привет", "Другой")
    )
    result = run("merge", str(target), str(po))
    assert result.exit_code == 1 and "PO comments" in result.output
    assert target.read_bytes() == original
    Path("input.xlf").write_text(TS)
    assert run("convert", "input.xlf", "output.ts").exit_code == 0
    assert Path("output.ts").read_text() == TS


def test_mixed_xliff_approval_is_rejected(project):
    target = project / "demo_ru.ts"
    target.write_text(TS)
    Path("input.xlf").write_text("""<xliff version="1.2"
 xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file target-language="ru"><body><group restype="x-gettext-plurals">
<trans-unit id="a[0]" approved="yes"><source>Hi</source></trans-unit>
<trans-unit id="a[1]"><source>Hi</source></trans-unit>
</group></body></file></xliff>""")
    result = run("merge", str(target), "input.xlf")
    assert result.exit_code == 1 and "Mixed XLIFF" in result.output
    assert target.read_text() == TS


@qt
def test_first_translation_guide(tmp_path, monkeypatch):
    page = Path(__file__).parents[2] / "docs/translations/start.md"
    guide = page.read_text(encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    package = Path("src/maps")
    catalog = package / "i18n/de.ts"
    for kind, body in re.findall(
        r"```(bash|toml|python)\n(.*?)```", guide, re.S
    ):
        if kind == "toml":
            with Path("pyproject.toml").open("a", encoding="utf-8") as config:
                config.write("\n" + body)
            continue
        if kind == "python":
            (package / "plugin.py").write_text(body, encoding="utf-8")
            continue
        for line in body.splitlines():
            if line == "cd maps":
                monkeypatch.chdir(tmp_path / "maps")
                continue
            command, *args = line.split()
            assert command == "qgsmith"
            result = CliRunner().invoke(app, args)
            assert result.exit_code == 0, (line, result.output)
            if args == ["i18n", "update", "--dry-run"]:
                assert "MapsToolbar: Zoom to full extent" in result.output
                assert not catalog.exists()
            if args == ["i18n", "update"]:
                finish_guide_translations(catalog)
            if args == ["i18n", "stats"]:
                assert "50.0%" in result.output
    with ZipFile("dist/maps-0.1.0.zip") as archive:
        assert "maps/i18n/de.qm" in archive.namelist()
        metadata = archive.read("maps/metadata.txt").decode()
        assert "description[de]=Kartenwerkzeuge für QGIS" in metadata


def finish_guide_translations(catalog):
    translations = {
        "Zoom to full extent": "Auf volle Ausdehnung zoomen",
        "QGIS plugin maps": "Kartenwerkzeuge für QGIS",
    }
    tree = ET.parse(catalog)
    for message in tree.iter("message"):
        source = message.findtext("source")
        if source in translations:
            target = message.find("translation")
            assert target is not None
            target.attrib.pop("type")
            target.text = translations[source]
    tree.write(catalog, encoding="utf-8")


def test_guide_mixed_workflow(tmp_path, monkeypatch):
    root = Path(__file__).parents[2]
    page = root / "docs/translations/reference.md"
    guide = page.read_text(encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    mixed = guide.split("## Mixed text and ID lookup", 1)[1]
    config = mixed.split("```toml\n", 1)[1].split("```", 1)[0]
    Path("pyproject.toml").write_text('[project]\nname="my_plugin"\n' + config)
    commands = (
        mixed.split("### Maintain catalogs", 1)[1]
        .split("```bash\n", 1)[1]
        .split("```", 1)[0]
        .splitlines()
    )
    for folder in commands[0].split()[2:]:
        Path(folder).mkdir(parents=True)
    Path("src/my_plugin/main.py").write_text(
        'QCoreApplication.translate("P","Hello")\n'
        '#% "Start"\nqtTrId("demo.start")'
    )
    ambiguous = run("add", "de")
    assert ambiguous.exit_code == 1
    assert (
        "--lookup text" in ambiguous.output
        and "--lookup id" in ambiguous.output
    )
    for command in commands[1:]:
        result = run(*command.split()[2:])
        assert result.exit_code == 0, (command, result.output)
    assert Path("src/my_plugin/ids/de.xlf").is_file()
    assert Path("src/my_plugin/i18n/de.ts").is_file()
    assert run("check", "--strict").exit_code == 0


def test_automatic_field_order(project):
    from qgsmith.features.i18n.checks.quality import fields

    assert fields("{:d}: {:.2f}") != fields("{:.2f}: {:d}")
    assert fields("{0:d}: {1:.2f}") == fields("{1:.2f}: {0:d}")
    t = project / "demo_ru.ts"
    t.write_text(
        TS.replace("Hello", "{:d}: {:.2f}").replace("Привет", "{:.2f}: {:d}")
    )
    assert "I18N007" in run("check").output
