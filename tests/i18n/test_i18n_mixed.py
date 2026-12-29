# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app


def run(*args, code=0):
    result = CliRunner().invoke(app, ["i18n", *args])
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = Path("src/demo")
    root.mkdir(parents=True)
    Path("pyproject.toml").write_text(
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\nlanguages=["ru","de","fr"]\n'
    )
    return root


@pytest.mark.parametrize("order", [("text", "id"), ("id", "text")])
def test_creation_follows_declared_lookup_order(project, order):
    with Path("pyproject.toml").open("a") as config:
        for mode in order:
            config.write(
                f'[[tool.qgsmith.i18n.catalogs]]\nlookup="{mode}"\n'
                f'files=["src/demo/{mode}_{{language}}.ts"]\n'
            )
    (project / "main.py").write_text("")
    updated = json.loads(run("update", "-f", "json"))["updated"]
    assert updated == [
        f"src/demo/{mode}_{language}.ts"
        for language in ("ru", "de", "fr")
        for mode in order
    ]


def test_declared_xliff_ignores_ts_locations(project):
    with Path("pyproject.toml").open("a") as f:
        f.write('locations="none"\nfiles=["src/demo/app_{language}.xlf"]\n')
    (project / "main.py").write_text('QCoreApplication.translate("P","Open")')
    run("update")
    assert not json.loads(run("update", "-f", "json"))["updated"]


@pytest.mark.parametrize("ext", ["ts", "xlf"])
def test_missing_languages(project, ext):
    with Path("pyproject.toml").open("a") as f:
        f.write(
            'files=["src/demo/app_{language}.'
            + ext
            + '"]\nsource-language="fr"\n'
        )
    (project / "main.py").write_text('QCoreApplication.translate("P","Open")')
    run("update")
    path = project / f"app_ru.{ext}"
    target, source = (
        ("language", "sourcelanguage")
        if ext == "ts"
        else ("target-language", "source-language")
    )
    path.write_text(
        path.read_text()
        .replace(f' {target}="ru"', "")
        .replace(f' {source}="fr"', "")
    )
    before = path.read_bytes()
    run("check", "--strict", code=1)
    assert "fill missing language" in run("update", "--dry-run")
    assert path.read_bytes() == before
    run("update")
    assert f'{target}="ru"' in path.read_text()
    assert f'{source}="fr"' in path.read_text()
    run("check", "--strict")
    assert not json.loads(run("update", "-f", "json"))["updated"]


@pytest.mark.parametrize("ext", ["ts", "xlf"])
@pytest.mark.parametrize("problem", ["config", "invalid XML", "conflict"])
def test_source_language_errors_leave_catalogs_untouched(
    project, ext, problem
):
    config = Path("pyproject.toml")
    settings = (
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\n'
        f'languages=["ru"]\nfiles=["src/demo/i18n/*.{ext}"]\n'
        'source-language="en"\n'
    )
    config.write_text(settings)
    source = project / "main.py"
    source.write_text('QCoreApplication.translate("P", "Before")')
    run("update")
    catalog = project / f"i18n/ru.{ext}"
    attribute = "sourcelanguage" if ext == "ts" else "source-language"
    invalid = '"INVALID LOCALE"'
    if problem == "config":
        config.write_text(settings.replace('"en"', invalid))
    elif problem == "invalid XML":
        catalog.write_text(
            catalog.read_text().replace(
                f'{attribute}="en"', f"{attribute}={invalid}"
            )
        )
    else:
        config.write_text(settings.replace('"en"', '"fr"'))
    source.write_text('QCoreApplication.translate("P", "After")')
    before = catalog.read_bytes()
    expected = (
        "conflicts with"
        if problem == "conflict"
        else "Invalid source language"
    )
    for args in [("update", "--dry-run"), ("update",), ("check", "--release")]:
        assert expected in run(*args, code=1)
        assert catalog.read_bytes() == before


def test_invalid_source_locale_cannot_create_catalog_directory(project):
    with Path("pyproject.toml").open("a") as config:
        config.write('source-language="INVALID LOCALE"\n')
    (project / "main.py").write_text('QCoreApplication.translate("P", "Open")')
    for args in [("update", "--dry-run"), ("update",)]:
        assert "Invalid source language" in run(*args, code=1)
        assert not (project / "i18n").exists()


@pytest.mark.parametrize("ext", ["ts", "xlf"])
def test_explicit_source_locale_controls_qm_and_keeps_xml(project, ext):
    if not shutil.which("lrelease6"):
        pytest.skip("needs lrelease6")
    Path("pyproject.toml").write_text(
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\n'
        f'languages=["ru"]\nfiles=["src/demo/i18n/*.{ext}"]\n'
        'source-language="fr"\nlookup="id"\n'
    )
    (project / "main.py").write_text('#% "Open"\nqtTrId("open")')
    run("update")
    catalog = project / f"i18n/ru.{ext}"
    attribute = "sourcelanguage" if ext == "ts" else "source-language"
    catalog.write_text(
        catalog.read_text().replace(
            f'{attribute}="fr"', f'{attribute}="fr_FR"'
        )
    )
    before = catalog.read_bytes()
    run("check", "--strict")
    run("update")
    run("compile", "--lrelease", "lrelease6")
    assert catalog.read_bytes() == before
    fallbacks = Path("build/demo/i18n").glob("ids_source_*.qm")
    assert [path.name for path in fallbacks] == ["ids_source_fr.qm"]
    run("convert", "--to", ext, "-o", "out", "-l", "ru")
    assert Path(f"out/@default/id/ru.{ext}").read_bytes() == before


@pytest.mark.parametrize(
    ("languages", "pattern"),
    [
        ('["ru"]', "src/demo/typo/*.ts"),
        ('["ru","de"]', "src/demo/typo/**/missing?.ts"),
    ],
)
def test_unmatched_catalog_glob_blocks_update(project, languages, pattern):
    Path("pyproject.toml").write_text(
        f'[project]\nname="demo"\n[tool.qgsmith.i18n]\nlanguages={languages}\n'
    )
    source = project / "main.py"
    source.write_text('QCoreApplication.translate("P", "Before")')
    run("update", "-l", "ru")
    catalog = project / "i18n/ru.ts"
    before = catalog.read_bytes()
    with Path("pyproject.toml").open("a") as config:
        config.write(f'files=["src/demo/i18n/*.ts", "{pattern}"]\n')
    source.write_text('QCoreApplication.translate("P", "After")')
    for args in [("update", "--dry-run"), ("update",), ("check", "--strict")]:
        assert "No catalog matches src/demo/typo/" in run(*args, code=1)
        assert catalog.read_bytes() == before
        assert not (project / "i18n/de.ts").exists()
        assert not (project / "typo").exists()


def test_overlapping_glob_matches_new_catalog_in_absent_directory(project):
    with Path("pyproject.toml").open("a") as config:
        config.write(
            'files=["src/demo/i18n/{language}.ts", "src/demo/**/*.ts"]\n'
        )
    (project / "main.py").write_text('QCoreApplication.translate("P", "Open")')
    preview = run("update", "--dry-run")
    assert "src/demo/i18n/ru.ts" in preview
    assert not (project / "i18n").exists()
    run("update")
    assert (project / "i18n/ru.ts").is_file()
    run("check", "--strict")


@pytest.mark.parametrize(
    ("plural", "rule", "conflict"),
    [
        (False, 'context="Panel"\nnumerus=true', "numerus"),
        (True, 'context="Panel"\nnumerus=false', "numerus"),
        (False, 'context="Other"', "Rule conflict"),
        (False, "id-argument=0", "Rule conflict"),
        (False, 'context="Panel"\nid-argument=0', "Incompatible ID rule"),
        (True, 'context="Panel"', ""),
        (True, 'context="Panel"\nnumerus=true', ""),
        (False, 'context="Panel"\nnumerus=false', ""),
    ],
)
def test_inferred_wrapper_rule_conflicts_before_writing(
    project, plural, rule, conflict
):
    source = project / "main.py"
    wrapper = project / "localization.py"
    arguments = ", None, 2" if plural else ""
    literal = "%n files" if plural else "Open"
    wrapper.write_text(
        "def label(text):\n"
        f'    return QCoreApplication.translate("Panel", text{arguments})\n'
    )
    source.write_text(
        f'from demo.localization import label\nlabel("{literal}")'
    )
    run("update")
    with Path("pyproject.toml").open("a") as config:
        config.write(
            "\n[[tool.qgsmith.i18n.functions]]\n"
            f'name="demo.localization.label"\n{rule}\n'
        )
    catalogs = {path: path.read_bytes() for path in project.rglob("*.ts")}
    if conflict:
        source.write_text(source.read_text() + f'\nlabel("Other {literal}")')
    for args in [("update", "--dry-run"), ("update",), ("check", "--strict")]:
        output = run(*args, code=int(bool(conflict)))
        if conflict:
            assert conflict in output
        assert {
            path: path.read_bytes() for path in project.rglob("*.ts")
        } == catalogs
    entry = ET.parse(project / "i18n/ru.ts").find(".//message")
    assert entry is not None
    assert (entry.get("numerus") == "yes") == plural


def test_inferred_numerus_rule_checks_forwarded_default_and_actual_count(
    project,
):
    with Path("pyproject.toml").open("a") as config:
        config.write(
            '[[tool.qgsmith.i18n.functions]]\nname="demo.main.label"\n'
            'context="Panel"\nnumerus=true\n'
        )
    source = project / "main.py"
    source.write_text("""def label(text, count=2):
    return QCoreApplication.translate("Panel", text, None, count)
def show(text, count=2):
    return label(text, count)
show("%n files")
""")
    run("update")
    catalog = project / "i18n/ru.ts"
    before = catalog.read_bytes()
    assert ET.parse(catalog).find('.//message[@numerus="yes"]') is not None
    source.write_text(
        source.read_text().replace('show("%n files")', 'show("Open", -1)')
    )
    assert "Rule conflict with inferred call: numerus" in run("update", code=1)
    assert catalog.read_bytes() == before


@pytest.mark.parametrize("ext", ["ts", "xlf"])
@pytest.mark.parametrize("name", ["app", "foo", "xx", "ru_RU"])
def test_wildcard_language_requires_confirmation(project, ext, name):
    config = Path("pyproject.toml")
    settings = (
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\n'
        f'files=["src/demo/*.{ext}"]\n'
    )
    if name == "ru_RU":
        settings += 'languages=["ru_RU"]\n'
    config.write_text(settings)
    (project / "main.py").touch()
    path = project / f"{name}.{ext}"
    if ext == "ts":
        path.write_text('<TS version="2.1"/>')
        target = "language"
    else:
        path.write_text("""<xliff version="1.2"
xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="main.py"><body/></file></xliff>""")
        target = "target-language"
    before = path.read_bytes()
    if name != "ru_RU":
        for args in [("--dry-run",), ()]:
            assert "Missing target language" in run("update", *args, code=1)
            assert path.read_bytes() == before
        return
    assert "fill missing language" in run("update", "--dry-run")
    assert path.read_bytes() == before
    run("update")
    assert f'{target}="ru_RU"' in path.read_text()
    run("check", "--strict")


def test_languages_and_roots(project):
    with Path("pyproject.toml").open("a") as f:
        f.write("""[tool.qgsmith.i18n.domains.shared]
root="src/demo/shared"
runtime=true
languages=["de"]
[tool.qgsmith.i18n.domains.tools]
root="src/demo/shared/tools"
""")
    for folder in (project, project / "shared", project / "shared/tools"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "x.py").write_text(
            f'QCoreApplication.translate("App","{folder.name}")'
        )
    run("update", "--dry-run")
    assert not list(project.rglob("i18n"))
    run("setup")
    assert (project / "shared/i18n/_runtime.py").exists()
    assert "Missing declared language" in run("check", "--strict", code=1)
    run("update", "-l", "ru")
    assert len(list(project.rglob("*.ts"))) == 2
    run("update")
    assert len(list(project.rglob("*.ts"))) == 7
    for ts in project.rglob("*.ts"):
        assert [n.text for n in ET.parse(ts).iter("source")] == [
            ts.parent.parent.name
        ]
    run("check", "--strict")
    run("add", "it", "-d", "plugin")
    run("update")
    assert (project / "i18n/it.ts").is_file()


@pytest.mark.parametrize("label", ["", "<label>Menu</label>"])
def test_named_id_exchange(project, label):
    (project / "main.py").write_text("""#% "Open"
qtTrId("open")
QCoreApplication.translate("P","Other")""")
    run("update")
    ts = project / "i18n/ru.ts"
    ts.write_text(f"""<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name><message id="open"><source>Open</source>{label}
<translation>Открыть</translation></message></context>
<context><name>P</name><message><source>Other</source>
<translation>Другое</translation></message></context></TS>""")
    before = ts.read_bytes()
    wrong = Path("wrong.ts")
    wrong.write_text(
        ts.read_text()
        .replace('id="open"', 'id="other"')
        .replace("Открыть", "Ошибка")
    )
    run("merge", str(ts), str(wrong), code=1)
    assert ts.read_bytes() == before
    run("convert", "--to", "ts", "-o", "out", "-l", "ru")
    exported = Path("out/@default/mixed/ru.ts")
    assert exported.read_bytes() == before
    exported.write_bytes(wrong.read_bytes())
    run("merge", "out", "-l", "ru", code=1)
    assert ts.read_bytes() == before
    exported.write_text(ts.read_text().replace("Открыть", "Правка"))
    run("merge", "out", "-l", "ru")
    assert "Правка" in ts.read_text()


@pytest.mark.parametrize("mode", ["id", "text"])
def test_missing_lookup(project, mode):
    with Path("pyproject.toml").open("a") as f:
        f.write(f'lookup="{mode}"\n')
    (project / "main.py").write_text("")
    run("update")
    (project / "main.py").write_text("""#% "Open"
qtTrId("open")
QCoreApplication.translate("P","Other")""")
    before = {p: p.read_bytes() for p in project.rglob("*.ts")}
    for args in [
        ("check",),
        ("check", "--release"),
        ("update",),
        ("compile",),
    ]:
        assert "I18N016" in run(*args, code=1)
    assert all(p.read_bytes() == data for p, data in before.items())


def test_linguist_save_and_extra_language(project):
    with Path("pyproject.toml").open("a") as config:
        config.write(
            '[[tool.qgsmith.i18n.catalogs]]\nfiles=["src/demo/i18n/*.ts"]\n'
        )
    (project / "main.py").write_text('#@ File\n#% "Open"\nqtTrId("open")')
    run("update")
    ts = project / "i18n/ru.ts"
    ts.write_text(
        ts.read_text().replace('"ru"', '"ru_RU"').replace('"en"', '"en_US"')
    )
    before = ts.read_bytes()
    run("check", "--strict")
    run("update")
    assert ts.read_bytes() == before
    assert len(list(ts.parent.glob("*.ts"))) == 3
    run("convert", "--to", "ts", "-o", "out")
    run("merge", "out")
    assert ts.read_bytes() == before


def test_add_resolves_distinct_ids_with_same_named_context(project):
    (project / "main.py").write_text("""#% "Open"
qtTrId("first")
#% "Open"
qtTrId("second")""")
    run("update")
    ts = project / "i18n/ru.ts"
    tree = ET.parse(ts)
    context = tree.find("context/name")
    assert context is not None
    context.text = "Panel"
    tree.write(ts, encoding="utf-8")
    before = ts.read_bytes()
    run("add", "it")
    assert ts.read_bytes() == before
    messages = ET.parse(ts.parent / "it.ts").iter("message")
    assert {m.get("id") for m in messages} == {"first", "second"}


@pytest.mark.parametrize(
    "command",
    [
        "update",
        "check",
        "stats",
        "convert",
        "merge",
        "compile",
        "batch-convert",
        "batch-merge",
    ],
)
def test_explicit_text_rejects_active_id(project, command):
    with Path("pyproject.toml").open("a") as config:
        config.write('lookup="text"\n')
    (project / "main.py").write_text('#% "Open"\nqtTrId("open")')
    ts = project / "i18n/ru.ts"
    ts.parent.mkdir()
    ts.write_text("""<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name><message id="open"><source>Open</source>
<translation>Открыть</translation></message></context></TS>""")
    for language in ("de", "fr"):
        (ts.parent / f"{language}.ts").write_text(
            ts.read_text().replace('"ru"', f'"{language}"')
        )
    wrong = Path("exchange/@default/text/ru.ts")
    wrong.parent.mkdir(parents=True)
    wrong.write_text(
        ts.read_text()
        .replace('id="open"', 'id="other"')
        .replace("Открыть", "Ошибка")
    )
    args = {
        "merge": ["merge", str(ts), str(wrong)],
        "convert": ["convert", str(ts), "copy.ts"],
        "batch-convert": ["convert", "--to", "ts", "-o", "out"],
        "batch-merge": ["merge", "exchange"],
    }

    def files():
        return {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}

    before = files()
    assert "Ambiguous text/ID lookup: open" in run(
        *args.get(command, [command]), code=1
    )
    assert files() == before


@pytest.mark.parametrize(
    "separate", ["missing", "active", "other-language", "vanished"]
)
@pytest.mark.parametrize(
    "command", ["stats", "convert", "merge", "batch-convert", "batch-merge"]
)
def test_explicit_id_requires_separate_text_key(project, separate, command):
    groups = ['{lookup="id", files=["src/demo/ids.ts"]}']
    if separate != "missing":
        groups.append('{lookup="text", files=["src/demo/text.ts"]}')
    config = Path("pyproject.toml")
    config.write_text(
        config.read_text().split("languages")[0]
        + "catalogs=["
        + ",".join(groups)
        + "]"
    )
    (
        project / "main.py"
    ).write_text("""QCoreApplication.translate("Panel","Open")
#% "Open"
qtTrId("open")""")
    ids = project / "ids.ts"
    ids.write_text("""<TS version="2.1" language="ru">
<context><name>Panel</name>
<message id="open"><source>Open</source><translation>Открыть</translation>
</message></context></TS>""")
    text = ids.read_text().replace(' id="open"', "")
    if separate == "other-language":
        text = text.replace('"ru"', '"de"')
    if separate == "vanished":
        text = text.replace("<translation>", '<translation type="vanished">')
    (project / "text.ts").write_text(text)
    incoming = Path("exchange/@default/id/ru.ts")
    incoming.parent.mkdir(parents=True)
    incoming.write_text(ids.read_text().replace("Открыть", "Правка"))
    args = {
        "stats": ["stats"],
        "convert": ["convert", str(ids), "copy.ts"],
        "merge": ["merge", str(ids), str(incoming)],
        "batch-convert": ["convert", "--to", "ts", "-o", "out"],
        "batch-merge": ["merge", "exchange"],
    }
    before = {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}
    if separate == "active":
        run(*args[command])
        if command.endswith("merge"):
            assert "Правка" in ids.read_text()
        return
    assert "Ambiguous text/ID lookup: open" in run(*args[command], code=1)
    assert before == {
        p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()
    }


@pytest.mark.parametrize("explicit", [False, True], ids=["auto", "text"])
@pytest.mark.parametrize("label", ["", "<label>Menu</label>"])
@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
def test_technical_id_label_exchange(project, explicit, label, batch):
    if explicit:
        with Path("pyproject.toml").open("a") as config:
            config.write('lookup="text"\n')
    (project / "main.py").write_text(
        '#= tech\nQCoreApplication.translate("Panel","Open")'
    )
    run("update")
    ts = project / "i18n/ru.ts"
    ts.write_text(f"""<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name><message id="tech"><source>Open</source>{label}
<translation>Открыть</translation></message></context></TS>""")
    before = ts.read_bytes()
    if batch:
        run("convert", "--to", "ts", "-o", "out", "-l", "ru")
        exported = Path("out/@default/text/ru.ts")
        merge = ["merge", "out", "-l", "ru"]
    else:
        exported = Path("copy.ts")
        run("convert", str(ts), str(exported))
        merge = ["merge", str(ts), str(exported)]
    assert exported.read_bytes() == before
    changed = ts.read_text().replace("Открыть", "Правка")
    exported.write_text(
        changed.replace("</source>" + label, "</source><label>Other</label>")
    )
    assert "Cannot merge different labels" in run(*merge, code=1)
    assert ts.read_bytes() == before
    exported.write_text(changed)
    run(*merge)
    run("stats")
    run("update")
    run("check", "--strict")
    item = ET.parse(ts).find('.//message[@id="tech"]')
    assert item is not None and item.findtext("translation") == "Правка"
    assert item.findtext("label") == ("Menu" if label else None)


def test_explicit_text_merge_checks_technical_ids(project):
    with Path("pyproject.toml").open("a") as config:
        config.write('lookup="text"\n')
    (project / "main.py").write_text(
        '#= tech\nQCoreApplication.translate("P","Open")'
    )
    run("update")
    ts = project / "i18n/ru.ts"
    before = ts.read_bytes()
    tree = ET.parse(ts)
    item = tree.find(".//message")
    assert item is not None and item.get("id") == "tech"
    item.set("id", "other")
    target = item.find("translation")
    assert target is not None
    target.attrib.clear()
    target.text = "Ошибка"
    tree.write("wrong.ts", encoding="utf-8")
    assert "Conflicting TS identifiers" in run(
        "merge", str(ts), "wrong.ts", code=1
    )
    assert ts.read_bytes() == before


def test_release_without_catalog(project):
    Path("pyproject.toml").write_text('[project]\nname="demo"')
    (project / "main.py").write_text('QCoreApplication.translate("P","Other")')
    assert "I18N016" in run("check", "--release", code=1)


def test_no_guessing_language_from_app_name(project):
    Path("pyproject.toml").write_text(
        '[project]\nname="demo"\n[tool.qgsmith.i18n]\nfiles=["src/demo/app.ts"]'
    )
    (project / "main.py").touch()
    path = project / "app.ts"
    path.write_text('<TS version="2.1"/>')
    before = path.read_bytes()
    assert "Missing target language" in run("update", code=1)
    assert path.read_bytes() == before


def test_domain_selection_keeps_id_owners(project):
    with Path("pyproject.toml").open("a") as f:
        f.write('[tool.qgsmith.i18n.domains.shared]\nroot="src/demo/shared"\n')
    (project / "shared").mkdir()
    (project / "shared/id.py").write_text('#% "Open"\nqtTrId("shared.open")')
    (project / "main.py").write_text('QCoreApplication.translate("P","Open")')
    run("update")
    path = project / "i18n/ru.ts"
    path.write_text(
        path.read_text().replace("<message>", '<message id="shared.open">')
    )
    before = path.read_bytes()
    for cmd in ("update", "check", "stats"):
        run(cmd, "-d", "plugin", code=1)
    assert path.read_bytes() == before


def test_auto_merge_rejects_configured_id_xliff(project):
    with Path("pyproject.toml").open("a") as f:
        f.write("""[tool.qgsmith.i18n.domains.shared]
root="src/demo/shared"
lookup="id"
files=["src/demo/shared/i18n/*.xlf"]""")
    (project / "shared").mkdir()
    (project / "shared/id.py").write_text('#% "Open"\nqtTrId("shared.open")')
    (project / "main.py").write_text('QCoreApplication.translate("P","Open")')
    run("update")
    path = project / "i18n/ru.ts"
    before = path.read_bytes()
    incoming = project / "shared/i18n/ru.xlf"
    incoming.write_text("""<xliff version="1.2"
xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="a.py" source-language="en" target-language="ru"><body>
<group restype="x-trolltech-linguist-context" resname="P">
<trans-unit id="shared.open" approved="yes"><source>Open</source>
<target>Чужой</target></trans-unit></group></body></file></xliff>""")
    assert "lookup mode" in run("merge", str(path), str(incoming), code=1)
    assert path.read_bytes() == before


def test_add_after_linguist_expands_locale(project):
    (project / "main.py").touch()
    run("update")
    ts = project / "i18n/ru.ts"
    ts.write_text(ts.read_text().replace('"ru"', '"ru_RU"'))
    before = ts.read_bytes()
    run("add", "ru_RU")
    assert ts.read_bytes() == before
    assert (ts.parent / "ru_RU.ts").exists()
    run("check", "--strict")


def test_batch_import_rejects_other_domain(project):
    with Path("pyproject.toml").open("a") as f:
        f.write("""[tool.qgsmith.i18n.domains.shared]
root="src/demo/shared"
files=["src/demo/shared/plugin/text/*.ts"]""")
    (project / "shared").mkdir()
    for folder in (project, project / "shared"):
        (folder / "main.py").write_text(
            'QCoreApplication.translate("P","Open")'
        )
    run("update")
    ts = project / "i18n/ru.ts"
    before = ts.read_bytes()
    incoming = project / "shared/plugin/text/ru.ts"
    tree = ET.parse(incoming)
    target = tree.find(".//translation")
    assert target is not None
    target.attrib.clear()
    target.text = "Чужой"
    tree.write(incoming, encoding="utf-8")
    assert "Conflicting domain" in run(
        "merge", str(project / "shared"), "-d", "plugin", "-l", "ru", code=1
    )
    assert ts.read_bytes() == before


def test_explicit_id_rejects_foreign_owner(project):
    with Path("pyproject.toml").open("a") as f:
        f.write('''[tool.qgsmith.i18n.domains.shared]
root="src/demo/shared"
lookup="id"''')
    (project / "shared").mkdir()
    (project / "main.py").write_text('#% "Open"\nqtTrId("plugin.open")')
    (project / "shared/main.py").write_text('#% "Open"\nqtTrId("shared.open")')
    run("update")
    ts = project / "shared/i18n/ru.ts"
    ts.write_text(ts.read_text().replace("shared.open", "plugin.open"))
    before = ts.read_bytes()
    for args in [
        ("stats", "-d", "shared"),
        ("convert", str(ts), "copy.ts"),
        ("update", "-d", "shared"),
    ]:
        assert "ID collision" in run(*args, code=1)
    assert ts.read_bytes() == before and not Path("copy.ts").exists()


def test_exchange_preserves_id_identity_and_labels(project):
    (project / "main.py").write_text("""#@ Menu
#% "Open"
qtTrId("first")
#@ Action
#% "Open"
qtTrId("second")
QCoreApplication.translate("Panel","Open")""")
    run("update")
    ts = project / "i18n/ru.ts"
    run("convert", str(ts), "copy.ts")
    tree = ET.parse("copy.ts")
    for msg in tree.iter("message"):
        target = msg.find("translation")
        assert target is not None
        target.attrib.clear()
        target.text = "A" if msg.get("id") == "first" else "B"
    tree.write("copy.ts", encoding="utf-8")
    run("merge", str(ts), "copy.ts")
    assert ET.parse(ts).findtext('.//message[@id="first"]/translation') == "A"
    assert ET.parse(ts).findtext('.//message[@id="second"]/label') == "Action"
    before = ts.read_bytes()
    for filename in ("copy.ts", "renamed.xlf"):
        Path(filename).write_bytes(
            before.replace(b"<label>Action</label>", b"")
        )
        assert "different labels" in run("merge", str(ts), filename, code=1)
        assert ts.read_bytes() == before
    Path("copy.ts").write_bytes(
        before.replace(b"<label>Action", b"<label>Other")
    )
    run("merge", str(ts), "copy.ts", code=1)
    assert ts.read_bytes() == before


@pytest.mark.parametrize("bad", ['["ru","RU"]', '["../ru"]', '"fr"'])
def test_language_validation(project, bad):
    config = Path("pyproject.toml")
    config.write_text(config.read_text().replace('["ru","de","fr"]', bad))
    run("update", code=1)
    assert not list(project.rglob("*.ts"))


def test_label_definitions_and_diagnostics(project):
    p = project / "panel.py"
    p.write_text("""class Panel:
    def show(self):
        #@ <file>:<context>:<class>
        #% "Open"
        QT_TRID_NOOP("open")
        qtTrId("open")
#@ <class>
#% "Close"
qtTrId("close")
#@ Invalid
QCoreApplication.translate("App","Title")
""")
    report = json.loads(run("extract", "-f", "json"))
    assert (
        len([d for d in report["diagnostics"] if d["code"] == "I18N014"]) == 2
    )
    run("update")
    ts = project / "i18n/ru.ts"
    assert (
        ET.parse(ts).findtext('.//message[@id="open"]/label')
        == "panel.py:demo.panel.Panel:Panel"
    )
    assert (
        ET.parse(ts).findtext('.//message[@id="close"]/label') == "<unnamed>"
    )
    before = ts.read_bytes()
    p.write_text(p.read_text() + '\n#@ Other\nqtTrId("open")')
    assert "Conflicting labels" in run("update", code=1)
    assert ts.read_bytes() == before


@pytest.mark.parametrize("explicit", [False, True])
def test_ambiguous_lookup_blocks_all_writes(project, explicit):
    if explicit:
        with Path("pyproject.toml").open("a") as config:
            config.write('lookup="id"\n')
    (project / "main.py").write_text("""#% "Open"
qtTrId("action")
#% "Save"
qtTrId("save")
QCoreApplication.translate("Panel","Open")""")
    folder = project / "i18n"
    folder.mkdir()
    ts = folder / "ru.ts"
    ts.write_text("""<TS version="2.1" language="ru">
<context><name>Panel</name>
<message id="action"><source>Open</source><translation>Открыть</translation>
</message></context><context><name></name><message id="save">
<source>Save</source><translation>Сохранить</translation>
</message></context></TS>""")
    before = ts.read_bytes()
    assert "Ambiguous" in run("update", code=1)
    assert ts.read_bytes() == before and not (folder / "de.ts").exists()


@pytest.mark.parametrize("designer", [False, True])
def test_remove_label_preserves_finished_translation(project, designer):
    if designer:
        source = project / "panel.ui"
        marker = ' label="File"'
        source.write_text("""<ui version="4.0" idbasedtr="true" label="File">
<class>Panel</class><widget class="QWidget" name="Panel">
<property name="windowTitle"><string id="save">Save</string></property>
</widget></ui>""")
    else:
        source = project / "panel.py"
        marker = "#@ File"
        source.write_text('#@ File\n#% "Save"\nqtTrId("save")')
    run("update")
    ts = project / "i18n/ru.ts"
    tree = ET.parse(ts)
    assert tree.findtext(".//label") == "File"
    target = tree.find(".//translation")
    assert target is not None
    target.attrib.clear()
    target.text = "Сохранить"
    tree.write(ts, encoding="utf-8")
    run("check", "--strict")
    source.write_text(source.read_text().replace(marker, ""))
    assert "out of date" in run("check", "--strict", code=1)
    assert "save: Remove source label 'File'" in run("update", "--dry-run")
    run("update")
    tree = ET.parse(ts)
    assert tree.find(".//label") is None
    target = tree.find('.//message[@id="save"]/translation')
    assert target is not None and not target.attrib
    assert target.text == "Сохранить"
    run("check", "--strict")


def test_update_preserves_manual_label_until_source_adopts_it(project):
    source = project / "panel.py"
    code = '#% "Save"\nqtTrId("save")'
    source.write_text(code)
    folder = project / "i18n"
    folder.mkdir()
    catalog = folder / "ru.ts"
    catalog.write_text("""<TS version="2.1" language="ru">
<context><name></name><message id="save"><source>Save</source>
<label>Manual</label><translation type="unfinished">Сохранить</translation>
</message></context></TS>""")

    def assert_entry(label):
        tree = ET.parse(catalog)
        assert tree.findtext(".//label") == label
        target = tree.find('.//message[@id="save"]/translation')
        assert target is not None and target.attrib == {"type": "unfinished"}
        assert target.text == "Сохранить"

    run("update")
    assert_entry("Manual")
    run("check", "--strict")
    source.write_text("#@ Manual\n" + code)
    before = catalog.read_bytes()
    assert "save: Adopt label 'Manual' from source" in run(
        "update", "--dry-run"
    )
    assert catalog.read_bytes() == before
    run("update")
    assert_entry("Manual")
    source.write_text("#@ Menu\n" + code)
    assert "save: Change label 'Manual' to 'Menu'" in run(
        "update", "--dry-run"
    )
    run("update")
    assert_entry("Menu")
    source.write_text(code)
    assert "save: Remove source label 'Menu'" in run("update", "--dry-run")
    run("update")
    assert_entry(None)
    run("check", "--strict")


@pytest.mark.skipif(not shutil.which("lupdate6"), reason="needs lupdate6")
def test_lupdate_mixed(project):
    folder = project / "i18n"
    folder.mkdir()
    ts = folder / "ru.ts"
    ui = project / "ids.ui"
    ui.write_text("""<ui version="4.0" idbasedtr="true" label="File">
<class>Panel</class><widget class="QWidget" name="Panel">
<property name="windowTitle"><string id="panel.save">Save</string></property>
</widget></ui>""")
    text = project / "text.ui"
    text.write_text("""<ui version="4.0"><class>Panel</class>
<widget class="QWidget" name="Panel"><property name="windowTitle">
<string>Open</string></property></widget></ui>""")
    subprocess.run(
        ["lupdate6", ui, text, "-target-language", "ru", "-ts", ts], check=True
    )
    tree = ET.parse(ts)
    assert tree.findtext(".//label") == "File"
    for message in tree.iter("message"):
        target = message.find("translation")
        assert target is not None
        target.attrib.clear()
        target.text = "Сохранить" if message.get("id") else "Открыть"
    tree.write(ts, encoding="utf-8")
    run("update")
    run("check", "--strict")
    ui.write_text(ui.read_text().replace('label="File"', 'label="Menu"'))
    assert "out of date" in run("check", "--strict", code=1)
    run("update")
    assert ET.parse(ts).findtext(".//label") == "Menu"
    assert "vanished" not in ts.read_text() and "Сохранить" in ts.read_text()
    run("check", "--strict", "--release")
    run("convert", str(ts), "copy.ts")
    assert ts.read_bytes() == Path("copy.ts").read_bytes()
    for ext in ("po", "xlf"):
        run("convert", str(ts), "copy." + ext, code=1)
        assert not Path("copy." + ext).exists()
    run("compile", "--lrelease", "lrelease6")
    manifest = json.loads(Path("build/demo/i18n/catalogs.json").read_text())
    assert {item["mode"] for item in manifest["catalogs"]} == {
        "text",
        "id",
        "source",
    }
    for version, variable in [
        ("6", "QGSMITH_QT_PYTHON"),
        ("5", "QGSMITH_QT5_PYTHON"),
    ]:
        python = os.getenv(variable)
        if not python:
            continue
        env = os.environ.copy()
        if version == "5" and "QGSMITH_QT5_PATH" in env:
            env["PYTHONPATH"] = env["QGSMITH_QT5_PATH"]
        subprocess.run(
            [
                python,
                "-c",
                f"""
from PyQt{version}.QtCore import QCoreApplication,QTranslator
app=QCoreApplication([])
translators=[]
for path in ('ru.qm','ru_id.qm'):
    tr=QTranslator()
    assert tr.load('build/demo/i18n/'+path)
    assert app.installTranslator(tr)
    translators.append(tr)
assert app.translate('Panel','Open')=='Открыть'
assert app.translate('','panel.save')=='Сохранить'
print('Qt {version} lookup OK: Открыть / Сохранить')""",
            ],
            env=env,
            check=True,
        )
