# SPDX-License-Identifier: GPL-2.0-or-later

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.build.builder import BuildError
from qgsmith.features.i18n.catalogs.reader import Lookup, read_catalog
from qgsmith.features.i18n.checks.quality import CatalogQuality, fields
from qgsmith.features.i18n.compilation.compiler import compile_project
from qgsmith.features.i18n.exchange import conversion as exchange
from qgsmith.features.i18n.exchange.conversion import (
    export,
    read_exchange,
)
from qgsmith.features.i18n.exchange.merge import merge_catalogs
from qgsmith.features.i18n.model import Analysis, TextKey
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.plugin.installer import InstallOptions, PluginInstaller
from qgsmith.features.project.context import ProjectLocator
from qgsmith.infrastructure.filesystem.atomic import commit_files

TEXT = """<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name>
<message><source>Open</source><comment>verb</comment>
<translation>Открыть</translation></message>
<message><source>Open</source><comment>state</comment>
<translation>Открыто</translation></message>
<message numerus="yes"><source>%n files</source>
<translation><numerusform>%n файл</numerusform>
<numerusform>%n файла</numerusform><numerusform>%n файлов</numerusform>
</translation></message></context></TS>"""


@pytest.mark.parametrize(
    "content",
    [
        '<source>Open <ph id="1"/></source><target>Другой</target>',
        "<source>Open </source><alt-trans><source>Old</source>"
        "<target>Старый</target></alt-trans>",
    ],
)
def test_merge_rejects_ambiguous_xliff(tmp_path, content):
    target = tmp_path / "ru.ts"
    target.write_text(
        '<TS version="2.1" language="ru" sourcelanguage="en">'
        "<context><name>P</name><message>"
        "<source>Open </source><translation>Открыть</translation>"
        "</message></context></TS>"
    )
    incoming = tmp_path / "in.xlf"
    incoming.write_text(
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="p" source-language="en" target-language="ru"><body>'
        '<group restype="x-trolltech-linguist-context" resname="P">'
        f'<trans-unit id="_msg1" approved="yes">{content}</trans-unit>'
        "</group></body></file></xliff>"
    )
    before = target.read_bytes()
    with pytest.raises(ValueError, match="XLIFF source|alternative"):
        commit_files([merge_catalogs(target, [incoming], Lookup.TEXT)])
    assert target.read_bytes() == before


def test_fill_empty_plural_translation(tmp_path):
    target = tmp_path / "ru.ts"
    incoming = tmp_path / "in.ts"
    incoming.write_text(TEXT)
    target.write_text(
        re.sub(
            r"<translation><numerusform>.*?</translation>",
            '<translation type="unfinished"/>',
            TEXT,
            flags=re.S,
        )
    )
    commit_files([merge_catalogs(target, [incoming])])
    entry = read_catalog(target.read_bytes()).entries[
        TextKey("Panel", "%n files")
    ]
    assert entry.translations == ("%n файл", "%n файла", "%n файлов")


def test_conversion_preserves_or_rejects_document_comment(tmp_path):
    source = tmp_path / "ru.ts"
    source.write_text("<!-- provenance -->" + TEXT)
    assert export(source, tmp_path / "copy.ts").data == source.read_bytes()
    with pytest.raises(ValueError, match="comment"):
        export(source, tmp_path / "out.xlf")


@pytest.fixture
def annotated_ts(tmp_path):
    if not shutil.which("lconvert"):
        pytest.skip("Qt Linguist required")
    source = tmp_path / "annotated.ts"
    source.write_text(
        TEXT.replace(
            "<source>%n files</source>",
            """<location filename="a.py" line="9"/>
<location filename="b.py" line="13"/>
<source>%n files</source><oldsource>%n items</oldsource>
<comment>count</comment><extracomment>Developer</extracomment>
<translatorcomment>Translator</translatorcomment>""",
        ),
        encoding="utf-8",
    )
    return source


@pytest.fixture(params=["ts", "xlf"])
def po_import(tmp_path, monkeypatch, request):
    if not shutil.which("lconvert"):
        pytest.skip("Qt Linguist required")
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nname="example"')
    target = Path("ru." + request.param)
    data = TEXT.encode()
    target.write_bytes(
        data if request.param == "ts" else exchange.convert(data, "ts", "xlf")
    )
    po = Path("ru.po")
    po.write_bytes(exchange.convert(data, "ts", "po"))
    return po, target


@pytest.fixture
def commented_po(po_import):
    po, target = po_import
    data = (
        TEXT.replace(
            "<translation>Открыть",
            "<extracomment>Developer</extracomment><translatorcomment>Old</translatorcomment><translation>Открыть",
        )
        .replace(
            "<translation><numerusform>",
            "<translatorcomment>Plural</translatorcomment><translation><numerusform>",
        )
        .encode()
    )
    target.write_bytes(
        data if target.suffix == ".ts" else exchange.convert(data, "ts", "xlf")
    )
    po.write_bytes(
        export(target, po)
        .data.replace(b"# Old\n", "# Новый\n# Second line\n".encode())
        .replace(b"# Plural\n", b"# New plural\n")
        .replace(b'msgctxt "Panel|state"', b'# Added\nmsgctxt "Panel|state"')
    )
    return po, target


def test_import_translator_comments_and_export(commented_po):
    po, target = commented_po
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 0, result.output
    data = target.read_bytes()
    entries = read_catalog(data).entries
    ts = target.suffix == ".ts"
    selector = "translatorcomment" if ts else "note[@from='translator']"
    verb = entries[TextKey("Panel", "Open", "verb")].element
    assert verb.findtext(selector) == "Новый\nSecond line"
    assert (
        verb.findtext("extracomment" if ts else "note[@from='developer']")
        == "Developer"
    )
    assert (
        entries[TextKey("Panel", "Open", "state")].element.findtext(selector)
        == "Added"
    )
    assert (
        entries[TextKey("Panel", "%n files")].element.findtext(selector)
        == "New plural"
    )
    assert merge_catalogs(target, [po]).data == data
    output = export(target, Path("again.po")).data
    assert "# Новый\n# Second line\n#. Developer".encode() in output
    assert b"# Added\n" in output and b"# New plural\n" in output
    exchange.check_roundtrip(
        read_exchange(po.read_bytes(), "po", Lookup.TEXT),
        read_exchange(output, "po", Lookup.TEXT),
    )


def test_padded_translator_comment_is_not_silently_trimmed(commented_po):
    po, target = commented_po
    original = target.read_bytes()
    po.write_bytes(po.read_bytes().replace(b"# Added", b"#  Added  "))
    with pytest.raises(ValueError, match="translator comment whitespace"):
        merge_catalogs(target, [po])
    assert target.read_bytes() == original


def test_per_form_note_blocks_group_comment_import(annotated_ts):
    target = annotated_ts.with_suffix(".xlf")
    po = annotated_ts.with_suffix(".po")
    po.write_bytes(
        exchange.convert(annotated_ts.read_bytes(), "ts", "po").replace(
            b"# Translator", b"# Revised"
        )
    )
    data = exchange.convert(annotated_ts.read_bytes(), "ts", "xlf")
    note = b'<note from="translator">Individual form</note>'
    body, closing, tail = data.rpartition(b"</trans-unit>")
    original = body + note + closing + tail
    target.write_bytes(original)
    with pytest.raises(ValueError, match="per-form translator comments"):
        merge_catalogs(target, [po])
    assert target.read_bytes() == original


@pytest.mark.parametrize("problem", ["missing", "multiple", "markup"])
def test_unrepresentable_translator_comment_blocks_import(
    commented_po, problem
):
    po, target = commented_po
    note = (
        b"<translatorcomment>Plural</translatorcomment>"
        if target.suffix == ".ts"
        else b'<note from="translator">Plural</note>'
    )
    original = target.read_bytes()
    assert note in original
    if problem == "missing":
        po.write_bytes(po.read_bytes().replace(b"# New plural\n", b""))
    elif problem == "multiple":
        original = original.replace(note, note + note)
    else:
        original = original.replace(
            note, note.replace(b"Plural", b"<b>Plural</b>")
        )
    target.write_bytes(original)
    po.write_bytes(
        po.read_bytes().replace("Открыть".encode(), "Показать".encode())
    )
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 1
    assert (
        "translator comment" in result.output and "%n files" in result.output
    )
    assert target.read_bytes() == original


@pytest.mark.parametrize(
    "indices",
    [
        (0, 1),
        (0, 2),
        (1, 2),
        (0, 1, 1),
        (0, 1, 2, 2),
        (0, 1, 2, 3),
        (0, 2, 1),
        (),
        (0, 1, 9),
    ],
)
def test_invalid_po_slots_preserve_catalog(po_import, indices, monkeypatch):
    po, target = po_import
    original = target.read_bytes()
    prefix = po.read_text(encoding="utf-8").split("msgstr[0]")[0]
    forms = "".join(f'msgstr[{i}] "%n changed {i}"\n' for i in indices)
    po.write_text(prefix + forms, encoding="utf-8")

    def unexpected_conversion(*args):
        pytest.fail("Invalid PO reached lconvert")

    monkeypatch.setattr(exchange, "convert", unexpected_conversion)
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 1
    assert "msgstr[2]" in result.output
    assert target.read_bytes() == original


@pytest.mark.parametrize(
    "plural", [b'"%n folders"', b'""', b'""\n"%n "\n"folders"']
)
def test_changed_po_plural_source_blocks_import(po_import, plural):
    po, target = po_import
    original = target.read_bytes()
    payload = po.read_bytes().replace(
        b'msgid_plural "%n files"', b"msgid_plural " + plural
    )
    payload = payload.replace("Открыть".encode(), "Показать".encode())
    po.write_bytes(payload)
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 1, result.output
    assert "msgid_plural" in result.output and "%n files" in result.output
    assert target.read_bytes() == original


def test_explicit_ts_plural_source_survives_import(annotated_ts):
    extra = b"<extra-po-msgid_plural>%n folders</extra-po-msgid_plural>"
    original = annotated_ts.read_bytes().replace(
        b"</translation></message></context>",
        b"</translation>" + extra + b"</message></context>",
    )
    assert extra in original
    annotated_ts.write_bytes(original)
    po = annotated_ts.with_suffix(".po")
    payload = exchange.convert(original, "ts", "po").replace(
        "%n файла".encode(), "%n документа".encode()
    )
    assert b'msgid_plural "%n folders"' in payload
    po.write_bytes(payload)
    commit_files([merge_catalogs(annotated_ts, [po])])
    saved = annotated_ts.read_bytes()
    assert extra in saved and "%n документа".encode() in saved
    po.write_bytes(payload.replace(b"%n folders", b"%n files"))
    with pytest.raises(ValueError, match="msgid_plural"):
        merge_catalogs(annotated_ts, [po])
    assert annotated_ts.read_bytes() == saved


@pytest.mark.parametrize(
    "metadata",
    [
        b"#, vendor-review",
        b"#. ts-context hidden",
        b"#. first\n#. second",
        b"#. replacement hint",
        b"#. ts-id extra",
        b"#: unknown.py:12",
        b'#| msgid "Former"',
        b"#= vendor",
        b'"X-Vendor: keep\\n"',
    ],
)
def test_original_po_metadata_loss_blocks_import(po_import, metadata):
    po, target = po_import
    original = target.read_bytes()
    anchor = (
        b'"X-Qt-Contexts:'
        if metadata.startswith(b'"')
        else b'msgctxt "Panel|verb"'
    )
    payload = po.read_bytes().replace(anchor, metadata + b"\n" + anchor)
    payload = payload.replace("Открыть".encode(), "Показать".encode())
    po.write_bytes(payload)
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 1, result.output
    assert "PO" in result.output
    assert target.read_bytes() == original
    assert po.read_bytes() == payload


def test_header_comment_cannot_disappear_on_import(po_import):
    po, target = po_import
    original = target.read_bytes()
    po.write_bytes(b"# Translation team\n" + po.read_bytes())
    with pytest.raises(ValueError, match="PO header comments"):
        merge_catalogs(target, [po])
    assert target.read_bytes() == original


def test_first_conversion_detects_lost_comments(po_import):
    po, _ = po_import
    payload = po.read_bytes().replace(
        b'msgctxt "Panel|verb"', b'#. ts-context hidden\nmsgctxt "Panel|verb"'
    )
    with pytest.raises(ValueError, match="PO record 2 changed.*Open"):
        read_exchange(payload, "po", Lookup.TEXT)


def test_first_conversion_preserves_comment_boundaries(po_import):
    po, _ = po_import
    payload = po.read_bytes().replace(
        b'msgctxt "Panel|verb"', b'#. first\n#. second\nmsgctxt "Panel|verb"'
    )
    catalog = read_exchange(payload, "po", Lookup.TEXT)
    entry = catalog.entries[TextKey("Panel", "Open", "verb")]
    assert entry.element.findtext("extracomment") == "first\nsecond"
    assert (
        exchange.convert(exchange.serialize(catalog.root), "ts", "po")
        == payload
    )


def test_original_po_comments_survive_first_read_and_export(po_import):
    po, target = po_import
    comments = "# Первая\n#\n# Last\n".encode()
    payload = po.read_bytes().replace(
        b'msgctxt "Panel|verb"', comments + b'msgctxt "Panel|verb"'
    )
    po.write_bytes(payload)
    commit_files([merge_catalogs(target.resolve(), [po])])
    restored = export(target, Path("restored.po")).data
    assert restored.split(b"\n\n", 1)[1] == payload.split(b"\n\n", 1)[1]


def test_multiline_po_forms_keep_their_indices(po_import):
    po, target = po_import
    text = po.read_text(encoding="utf-8").replace(
        'msgstr[1] "%n файла"', 'msgstr[1] ""\n"%n "\n"документа"'
    )
    text = text.replace("#, qt-format", "# msgstr[8] comment\n#, qt-format")
    text = text.replace(
        'msgid_plural "%n files"', 'msgid_plural ""\n"%n "\n"files"'
    )
    po.write_bytes(text.replace("\n", "\r\n").encode())
    result = CliRunner().invoke(app, ["i18n", "merge", str(target), str(po)])
    assert result.exit_code == 0, result.output
    entry = read_catalog(target.read_bytes()).entries[
        TextKey("Panel", "%n files")
    ]
    assert entry.translations == ("%n файл", "%n документа", "%n файлов")


def test_shortened_po_header_cannot_hide_missing_form(po_import, monkeypatch):
    po, target = po_import
    original = target.read_bytes()
    payload = po.read_bytes().split(b"msgstr[2]")[0]
    po.write_bytes(payload.replace(b"nplurals=3", b"nplurals=2"))
    monkeypatch.setattr(
        exchange, "convert", lambda *args: pytest.fail("Unexpected conversion")
    )
    with pytest.raises(ValueError, match="plural count"):
        merge_catalogs(target, [po])
    assert target.read_bytes() == original


@pytest.fixture(params=["ts", "xlf"])
def metadata_catalog(tmp_path, monkeypatch, request):
    if not shutil.which("lconvert"):
        pytest.skip("Qt Linguist required")
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nname="example"')
    data = b"""<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>P</name><message id="tech.key">
<location filename="first.py" line="19"/>
<location filename="second.py" line="27"/><source>Open</source>
<extracomment>Developer

More details</extracomment><translatorcomment>Translator
Second line</translatorcomment><translation>Translated</translation>
</message></context></TS>"""
    source = Path("ru." + request.param)
    source.write_bytes(
        data if request.param == "ts" else exchange.convert(data, "ts", "xlf")
    )
    return source


@pytest.mark.parametrize("suffix", ["ts", "xlf"])
def test_direct_po_export_preserves_multiline_metadata(
    tmp_path, monkeypatch, suffix
):
    if not shutil.which("lconvert"):
        pytest.skip("Qt Linguist required")
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nname="example"')
    header = exchange.convert(TEXT.encode(), "ts", "po").split(b"\n\n", 1)[0]
    record = b"""# Translator
#
# Second line
#. Developer
#.
#. More details
#. ts-id tech.key
#: first.py:19 second.py:27
msgctxt "Panel|verb"
msgid "Open"
msgstr "Translated"
"""
    original = header + b"\n\n" + record
    Path("input.po").write_bytes(original)
    output = Path("output." + suffix)
    runner = CliRunner()
    result = runner.invoke(app, ["i18n", "convert", "input.po", str(output)])
    assert result.exit_code == 0, result.output
    catalog = read_catalog(output.read_bytes())
    entry = catalog.entries[TextKey("Panel", "Open", "verb")]
    assert entry.translations == ("Translated",)
    item = entry.element
    assert item.get("id") == "tech.key"
    if suffix == "ts":
        developer = item.findtext("extracomment")
        translator = item.findtext("translatorcomment")
        assert [
            (loc.get("filename"), loc.get("line"))
            for loc in item.findall("location")
        ] == [("first.py", "19"), ("second.py", "27")]
    else:
        developer = item.findtext("note[@from='developer']")
        translator = item.findtext("note[@from='translator']")
        assert catalog.root.findall("file")[0].get("original") == "first.py"
        locations = item.findall("context-group[@purpose='location']/context")
        assert [node.text for node in locations] == ["19", "second.py", "27"]
    assert developer == "Developer\n\nMore details"
    assert translator == "Translator\n\nSecond line"
    result = runner.invoke(app, ["i18n", "convert", str(output), "again.po"])
    assert result.exit_code == 0, result.output
    assert Path("again.po").read_bytes() == original
    assert Path("input.po").read_bytes() == original


def test_direct_po_export_rejects_lost_hint(po_import):
    po, target = po_import
    original = po.read_bytes().replace(
        b'msgctxt "Panel|verb"', b'#. ts-context hidden\nmsgctxt "Panel|verb"'
    )
    po.write_bytes(original)
    output = Path("rejected" + target.suffix)
    result = CliRunner().invoke(app, ["i18n", "convert", str(po), str(output)])
    assert result.exit_code == 1 and "PO record 2 changed" in result.output
    assert not output.exists() and po.read_bytes() == original


def test_po_export_metadata_verbatim(metadata_catalog):
    original = metadata_catalog.read_bytes()
    result = CliRunner().invoke(
        app, ["i18n", "convert", str(metadata_catalog), "out.po"]
    )
    assert result.exit_code == 0, result.output
    payload = Path("out.po").read_bytes()
    assert payload.split(b"\n\n", 1)[1].splitlines()[:7] == [
        b"# Translator",
        b"# Second line",
        b"#. Developer",
        b"#.",
        b"#. More details",
        b"#. ts-id tech.key",
        b"#: first.py:19 second.py:27",
    ]
    assert merge_catalogs(metadata_catalog, [Path("out.po")]).data == original


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"# Second line\n", b""),
        (b"# Translator", b"# Changed"),
        (b"#. More details\n", b""),
        (b"#. Developer", b"#. Changed"),
        (b"#.\n", b""),
        (b"#: first.py:19 second.py:27\n", b""),
        (b"second.py:27", b"second.py:28"),
        (b"first.py:19", b"other.py:19"),
        (b"#. ts-id tech.key\n", b""),
        (b"ts-id tech.key", b"ts-id other"),
        (b"# Translator", b"  # Translator"),
        (b"#. Developer", b"\t#. Developer"),
    ],
)
def test_corrupt_po_metadata_blocks_export(
    metadata_catalog, monkeypatch, old, new
):
    original = metadata_catalog.read_bytes()
    convert = exchange.convert

    def corrupt(data, source, target):
        payload = convert(data, source, target)
        monkeypatch.setattr(exchange, "convert", convert)
        assert target == "po" and old in payload
        return payload.replace(old, new)

    monkeypatch.setattr(exchange, "convert", corrupt)
    result = CliRunner().invoke(
        app, ["i18n", "convert", str(metadata_catalog), "out.po"]
    )
    assert result.exit_code == 1 and result.output, result.exception
    assert not Path("out.po").exists()
    assert metadata_catalog.read_bytes() == original


@pytest.fixture(params=["ts", "xlf"])
def unfinished_catalog(tmp_path, monkeypatch, request):
    if not shutil.which("lconvert"):
        pytest.skip("Qt Linguist required")
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nname="example"')
    source = Path("ru." + request.param)
    data = (
        TEXT.replace("%n файлов", "")
        .replace(
            "<translation><numerusform>",
            '<translation type="unfinished"><numerusform>',
        )
        .encode()
    )
    source.write_bytes(
        data if request.param == "ts" else exchange.convert(data, "ts", "xlf")
    )
    return source


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        (b'msgstr[2] ""\n', b"", "msgstr[2]"),
        (b"msgstr[2]", b"msgstr[1]", "msgstr[2]"),
        (b'msgstr[2] ""', b'msgstr[2] ""\nmsgstr[2] ""', "msgstr[2]"),
        (
            'msgstr[0] "%n файл"\nmsgstr[1] "%n файла"'.encode(),
            'msgstr[1] "%n файл"\nmsgstr[0] "%n файла"'.encode(),
            "msgstr[0]",
        ),
        (b"#, ", b"#, vendor-review, ", "vendor-review"),
    ],
)
def test_invalid_po_export_stops_before_reverse_conversion(
    unfinished_catalog, monkeypatch, old, new, error
):
    original = unfinished_catalog.read_bytes()
    convert = exchange.convert

    def corrupt(data, source, target):
        assert source != "po", "Invalid PO reached reverse conversion"
        output = convert(data, source, target)
        assert target == "po" and old in output
        return output.replace(old, new)

    monkeypatch.setattr(exchange, "convert", corrupt)
    result = CliRunner().invoke(
        app, ["i18n", "convert", str(unfinished_catalog), "out.po"]
    )
    assert result.exit_code == 1 and error in result.output, result.output
    assert not Path("out.po").exists()
    assert unfinished_catalog.read_bytes() == original


def test_export_preserves_explicit_empty_last_form(unfinished_catalog):
    result = CliRunner().invoke(
        app, ["i18n", "convert", str(unfinished_catalog), "out.po"]
    )
    assert result.exit_code == 0, result.output
    assert Path("out.po").read_bytes().splitlines().count(b'msgstr[2] ""') == 1


def test_template_and_po_preserve_metadata(annotated_ts):
    template = export(annotated_ts, annotated_ts.with_suffix(".pot")).data
    assert b'msgstr[0] ""\nmsgstr[1] ""\nmsgstr[2] ""' in template
    entries = read_exchange(template, "po", Lookup.TEXT).entries
    entry = entries[TextKey("Panel", "%n files", "count")]
    assert entry.translations == ("", "", "") and entry.status == "unfinished"
    assert entry.element.findtext("oldsource") == "%n items"
    assert entry.element.findtext("extracomment") == "Developer"
    assert entry.element.findtext("translatorcomment") == "Translator"
    assert [loc.attrib for loc in entry.element.findall("location")] == [
        {"filename": "a.py", "line": "9"},
        {"filename": "b.py", "line": "13"},
    ]
    po = export(annotated_ts, annotated_ts.with_suffix(".po")).data
    model = read_exchange(po, "po", Lookup.TEXT)
    again = exchange.convert(exchange.serialize(model.root), "ts", "po")
    exchange.check_roundtrip(model, read_exchange(again, "po", Lookup.TEXT))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"a.py:9", b"a.py:8"),
        (b"Developer", b""),
        (b"Translator", b""),
        (b'msgstr[2] ""', b""),
        (b'msgstr[1] ""', b'msgstr[1] "leaked"'),
        (b"%n items", b"changed"),
    ],
)
def test_corrupt_template_rejected_before_write(
    annotated_ts, monkeypatch, old, new
):
    convert = exchange.convert

    def corrupt(data, source, target):
        output = convert(data, source, target)
        if target == "po":
            monkeypatch.setattr(exchange, "convert", convert)
            assert old in output
            return output.replace(old, new)
        return output

    monkeypatch.setattr(exchange, "convert", corrupt)
    target = annotated_ts.with_suffix(".pot")
    with pytest.raises(ValueError):
        export(annotated_ts, target)
    assert not target.exists()


@pytest.mark.parametrize("suffix", [".pot", ".po", ".xlf"])
def test_ts_extension_loss_rejected(annotated_ts, suffix):
    data = annotated_ts.read_bytes().replace(
        b"<name>", b'<name custom="keep">'
    )
    annotated_ts.write_bytes(data)
    with pytest.raises(ValueError, match="metadata|extension"):
        export(annotated_ts, annotated_ts.with_suffix(suffix))
    assert annotated_ts.read_bytes() == data


def test_ts_order_with_absolute_and_relative_locations(annotated_ts):
    original = annotated_ts.read_bytes()
    for data in (original, original.replace(b'line="9"', b'line="+9"')):
        first = read_catalog(data)
        second = read_catalog(data)
        context = second.root[0]
        context.insert(1, context[-1])
        del context[-1]
        if data == original:
            exchange.check_roundtrip(first, second)
        else:
            with pytest.raises(ValueError, match="metadata"):
                exchange.check_roundtrip(first, second)


IDS = """<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>Panel</name>
<message id="demo.start"><source>Start</source>
<translation>Начать</translation></message>
<message id="demo.fallback"><source>Original</source>
<translation type="unfinished">Draft</translation></message>
<message id="demo.files" numerus="yes"><source>%n files</source>
<translation><numerusform>%n файл</numerusform>
<numerusform>%n файла</numerusform><numerusform>%n файлов</numerusform>
</translation></message></context></TS>"""


def mixed_project(root: Path):
    plugin = root / "src/demo"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").touch()
    (plugin / "actions.py").write_text("""#% "New action"
qtTrId("demo.new")
#% "%n pending"
qtTrId("demo.pending", count)
""")
    extra = """<message numerus="yes"><source>%Ln %1 %L1</source>
    <translation><numerusform>%Ln %1 %L1</numerusform>
    <numerusform>%Ln %1 %L1</numerusform><numerusform>%Ln %1 %L1</numerusform>
    </translation></message><message><source>Short</source>
    <translation variants="yes"><lengthvariant>Длинный</lengthvariant>
    <lengthvariant>Кр.</lengthvariant></translation></message>"""
    (plugin / "ru.ts").write_text(
        TEXT.replace("</context>", extra + "</context>")
    )
    (plugin / "ids.ts").write_text(IDS)
    (plugin / "regional.ts").write_text("""<TS version="2.1" language="ru_RU">
        <context><name>P</name><message id="demo.start"><source>Start</source>
        <translation>Старт</translation></message></context></TS>""")
    (root / "pyproject.toml").write_text("""[project]
name="demo"
version="1.0"
description="Demo"
authors=[{name="Q",email="a@example.com"}]
[tool.qgsmith]
display-name="Demo"
description="Demo"
about="Translation check"
requires-qgis=">=3.32"
[tool.qgsmith.i18n]
catalogs=[
    {files=["src/demo/ru.ts"], lookup="text"},
    {files=["src/demo/ids.ts","src/demo/regional.ts"], lookup="id"},
]
""")
    return ProjectLocator().discover(root)


def test_release_check_and_coverage(tmp_path, monkeypatch):
    project = mixed_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    args = ["i18n", "check", "--release", "-f", "json"]
    runner = CliRunner()
    checked = runner.invoke(app, args)
    assert checked.exit_code == 0, checked.output
    with Path("pyproject.toml").open("a") as config:
        config.write("\n[tool.qgsmith.i18n.release.coverage]\nru=100\n")
    failed = runner.invoke(app, args)
    assert failed.exit_code == 1
    assert (
        "Release coverage"
        in json.loads(failed.stdout)["diagnostics"][-1]["reason"]
    )
    with pytest.raises(BuildError, match="Release coverage"):
        PluginPackager(ProjectLocator().discover()).pack()
    assert not (project.root / "dist").exists()
    assert runner.invoke(app, args + ["-l", "ru"]).exit_code == 2


def test_release_blocks_technical_id_as_translation(tmp_path, monkeypatch):
    project = mixed_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    path = project.source_root / "ids.ts"
    path.write_text(IDS.replace("Начать", "demo.start"))
    result = CliRunner().invoke(app, ["i18n", "check", "--release"])
    assert result.exit_code == 1 and "demo.start" in result.output
    with pytest.raises(BuildError, match="technical ID demo.start"):
        PluginPackager(project).pack()


def test_release_existing_zip(tmp_path, monkeypatch):
    from qgsmith.features.package.publishing.service import snapshot
    from qgsmith.features.package.validation import check

    project = mixed_project(tmp_path)
    archive = PluginPackager(project).pack()
    monkeypatch.setattr(check, "_bandit", lambda root: None)
    monkeypatch.setattr(check, "scan_secrets", lambda root: None)
    monkeypatch.setattr(check, "style_report", lambda root: "")
    with snapshot(project, archive) as artifact:
        assert artifact.package == project.name
    with ZipFile(archive) as source:
        files = {path: source.read(path) for path in source.namelist()}
    for path in [
        "demo/i18n/catalogs.json",
        "demo/i18n/ids_source_en.qm",
        "demo/ids_id.qm",
        "demo/actions.py",
    ]:
        assert path in files
        with ZipFile(tmp_path / "bad.zip", "w") as bad:
            for name, data in files.items():
                bad.writestr(name, b"" if name == path else data)
        with pytest.raises(ValueError, match="translation"):
            with snapshot(project, tmp_path / "bad.zip"):
                pytest.fail("Corrupt archive reached publication")


def domain_project(root: Path):
    plugin = mixed_project(root).source_root
    config = root / "pyproject.toml"
    settings = config.read_text().split("[tool.qgsmith.i18n]")[0]
    for domain, word, start, regional in [
        ("viewer", "Просмотреть", "Смотреть", "Просмотр"),
        ("editor", "Редактировать", "Изменить", "Правка"),
    ]:
        folder = plugin / domain
        folder.mkdir()
        if domain == "viewer":
            (plugin / "actions.py").rename(folder / "actions.py")
        (folder / "panel.py").write_text(
            'QCoreApplication.translate("Panel", "Open", "verb")'
        )
        text = TEXT.replace("Открыть", word)
        unique = (
            f"<message><source>{domain}</source>"
            f"<translation>{word}</translation></message>"
        )
        (folder / "ru.ts").write_text(
            text.replace("</context>", unique + "</context>")
        )
        ids = (
            IDS.replace("demo.", domain + ".")
            .replace("Начать", start)
            .replace("Original", domain + " original")
        )
        (folder / "ids.ts").write_text(ids)
        region = (
            (plugin / "regional.ts")
            .read_text()
            .replace("demo.", domain + ".")
            .replace("Старт", regional)
        )
        (folder / "regional.ts").write_text(region)
        settings += f"""[tool.qgsmith.i18n.domains.{domain}]
include=["src/demo/{domain}/**"]
catalogs=[
    {{files=["src/demo/{domain}/ru.ts"], lookup="text"}},
    {{files=[
        "src/demo/{domain}/ids.ts", "src/demo/{domain}/regional.ts"
    ], lookup="id"}},
]
"""
    config.write_text(settings)
    return ProjectLocator().discover(root)


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_domain_runtime_bundle(tmp_path):
    project = domain_project(tmp_path)
    with ZipFile(PluginPackager(project).pack()) as archive:
        manifest = json.loads(archive.read("demo/i18n/catalogs.json"))[
            "catalogs"
        ]
        assert len({item["path"] for item in manifest}) == len(manifest) == 8
        for domain in ("viewer", "editor"):
            items = [item for item in manifest if item["domain"] == domain]
            source = next(item for item in items if item["mode"] == "source")
            data = archive.read("demo/" + source["path"])
            assert source["sha256"] == sha256(data).hexdigest()
            extra = ["demo.new", "demo.pending"] if domain == "viewer" else []
            assert source["plural_ids"] == extra[1:] + [f"{domain}.files"]
            assert source["required_ids"] == extra + [
                f"{domain}.{key}" for key in ("fallback", "files", "start")
            ]
            assert {(item["mode"], item["language"]) for item in items} == {
                ("source", "en"),
                ("text", "ru"),
                ("id", "ru"),
                ("id", "ru_ru"),
            }
            for item in items:
                assert archive.read("demo/" + item["path"])


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
@pytest.mark.parametrize("configured", [True, False])
def test_source_only_ids_reach_all_deliveries(
    tmp_path, monkeypatch, configured
):
    project = mixed_project(tmp_path)
    if not configured:
        config = tmp_path / "pyproject.toml"
        configure_text_only(config)
        project = ProjectLocator().discover(tmp_path)
    monkeypatch.chdir(tmp_path)
    before = {p: p.read_bytes() for p in project.source_root.glob("*.ts")}
    assert all(
        b"demo.new" not in data and b"demo.pending" not in data
        for data in before.values()
    )
    result = CliRunner().invoke(app, ["i18n", "compile"])
    assert result.exit_code == 0, result.output
    installed = PluginInstaller(project).install(
        InstallOptions(output=tmp_path / "profile")
    )
    with ZipFile(PluginPackager(project).pack()) as archive:
        archive.extractall(tmp_path / "zip")
    for root in [tmp_path / "build/demo", installed, tmp_path / "zip/demo"]:
        manifest = json.loads((root / "i18n/catalogs.json").read_bytes())[
            "catalogs"
        ]
        source = next(item for item in manifest if item["mode"] == "source")
        assert "demo.new" in source["required_ids"]
        assert "demo.pending" in source["plural_ids"]
        data = (root / source["path"]).read_bytes()
        entries = read_catalog(exchange.convert(data, "qm", "ts")).entries
        assert entries[TextKey("", "demo.new")].translations == ("New action",)
        assert (
            entries[TextKey("", "demo.pending")].translations
            == ("%n pending",) * 2
        )
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ('qtTrId("demo.new")', "Missing source for demo.new"),
        (
            '#% "Changed"\nqtTrId("demo.start")',
            "stale source for ID demo.start",
        ),
    ],
)
def test_unproven_original_blocks_delivery(
    tmp_path, monkeypatch, code, reason
):
    project = mixed_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    profile = tmp_path / "profile"
    installed = PluginInstaller(project).install(
        InstallOptions(output=profile)
    )
    installed_before = (installed / "actions.py").read_bytes()
    manifest = tmp_path / "build/demo/i18n/catalogs.json"
    manifest_before = manifest.read_bytes()
    (project.source_root / "actions.py").write_text(code)
    paths = [
        tmp_path / "dist/demo-1.0.zip",
    ]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_bytes(b"old")
    result = CliRunner().invoke(app, ["i18n", "compile"])
    assert result.exit_code == 1 and reason in result.output
    with pytest.raises(BuildError, match=reason):
        PluginPackager(project).pack()
    with pytest.raises(BuildError, match=reason):
        PluginInstaller(project).install(
            InstallOptions(output=profile, force=True)
        )
    assert all(path.read_bytes() == b"old" for path in paths)
    assert (installed / "actions.py").read_bytes() == installed_before
    assert manifest.read_bytes() == manifest_before


def configure_text_only(config: Path) -> None:
    settings = config.read_text().split("[tool.qgsmith.i18n]")[0]
    config.write_text(
        settings + '[tool.qgsmith.i18n]\nfiles=["src/demo/ru.ts"]\n'
    )


def plain_text_project(root: Path):
    project = mixed_project(root)
    config = root / "pyproject.toml"
    configure_text_only(config)
    for name in ("ids.ts", "regional.ts"):
        (project.source_root / name).unlink()
    (project.source_root / "actions.py").write_text(
        'QCoreApplication.translate("Panel", "Ready")\n'
        'QCoreApplication.translate("Panel", "Draft")\n'
        'QCoreApplication.translate("Panel", "Open", "verb")\n'
        'QCoreApplication.translate("Panel", "Open", "state")\n'
    )
    (project.source_root / "ru.ts").write_text(
        """<TS version="2.1" language="ru">
<context><name>Panel</name>
<message><source>Ready</source><translation>Готово</translation></message>
<message><source>Draft</source>
<translation type="unfinished">Черновик</translation></message>
<message><source>Open</source><comment>verb</comment>
<translation>Открыть</translation></message>
<message><source>Open</source><comment>state</comment>
<translation type="unfinished">Открыто</translation></message>
</context></TS>""",
        encoding="utf-8",
    )
    return ProjectLocator().discover(root)


@pytest.fixture
def text_project(tmp_path, monkeypatch):
    project = plain_text_project(tmp_path)
    (project.source_root / "ru.ts").write_text(TEXT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return project


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_unfinished_text_is_excluded_from_all_deliveries(
    tmp_path, monkeypatch
):
    project = plain_text_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    source = project.source_root / "ru.ts"
    original = source.read_bytes()
    result = CliRunner().invoke(app, ["i18n", "compile"])
    assert result.exit_code == 0, result.output
    installed = PluginInstaller(project).install(
        InstallOptions(output=tmp_path / "profile")
    )
    with ZipFile(PluginPackager(project).pack()) as archive:
        packed = archive.read("demo/ru.qm")
    for data in [
        Path("build/demo/ru.qm").read_bytes(),
        packed,
        (installed / "ru.qm").read_bytes(),
    ]:
        entries = read_catalog(exchange.convert(data, "qm", "ts")).entries
        assert entries[TextKey("Panel", "Ready")].translations == ("Готово",)
        assert TextKey("Panel", "Draft") not in entries
        assert TextKey("Panel", "Open") not in entries
        assert TextKey("Panel", "Open", "state") not in entries
        assert entries[TextKey("Panel", "Open", "verb")].translations == (
            "Открыть",
        )
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    ("argument", "code"),
    [("key", "I18N003"), ('""', "I18N003"), ('f"demo.{key}"', "I18N001")],
)
@pytest.mark.parametrize(
    "operation", ["compile", "pack", "install", "editable"]
)
def test_unresolved_id_without_id_catalog_blocks_delivery(
    text_project, argument, code, operation, monkeypatch
):
    project = text_project
    (project.source_root / "actions.py").write_text(f"qtTrId({argument})")
    assert_blocked_delivery(project, operation, code, monkeypatch)


@pytest.mark.parametrize("plural_call", [True, False])
@pytest.mark.parametrize(
    "operation", ["compile", "pack", "install", "editable"]
)
def test_text_numerus_conflict_blocks_delivery(
    text_project, plural_call, operation, monkeypatch
):
    root = text_project.source_root
    count = ", n=count" if plural_call else ""
    (root / "actions.py").write_text(
        f'QCoreApplication.translate("Panel", "Open", "verb"{count})'
    )
    if not plural_call:
        plural = """<message numerus="yes">
<source>Open</source><comment>verb</comment>
<translation><numerusform>Открыть</numerusform><numerusform>Открыть</numerusform>
<numerusform>Открыть</numerusform></translation></message>"""
        (root / "ru.ts").write_text(
            f"""<TS version="2.1" language="ru">
<context><name>Panel</name>{plural}</context></TS>""",
            encoding="utf-8",
        )
    assert_blocked_delivery(
        text_project, operation, "Plural form changed", monkeypatch
    )


@pytest.mark.parametrize(
    "operation", ["compile", "pack", "install", "editable"]
)
def test_default_cannot_shadow_unfinished_qualifier(
    tmp_path, monkeypatch, operation
):
    project = plain_text_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    source = project.source_root / "ru.ts"
    source.write_bytes(
        source.read_bytes().replace(b"<comment>verb</comment>", b"")
    )
    actions = project.source_root / "actions.py"
    actions.write_text(actions.read_text().replace(', "verb"', ""))
    assert_blocked_delivery(
        project, operation, "Default translation would shadow", monkeypatch
    )


def missing_qualifier_project(root: Path):
    project = plain_text_project(root)
    (project.source_root / "actions.py").write_text(
        'QCoreApplication.translate("Panel", "Open")\n'
        'QCoreApplication.translate("Panel", "Open", "state")\n'
    )
    (project.source_root / "ru.ts").write_text(
        """<TS version="2.1" language="ru"><context><name>Panel</name>
<message><source>Open</source><translation>Открыть</translation></message>
</context></TS>""",
        encoding="utf-8",
    )
    return project


@pytest.mark.parametrize(
    "operation", ["compile", "pack", "install", "editable"]
)
@pytest.mark.parametrize("status", [None, "vanished", "obsolete"])
def test_missing_qualifier_blocks_delivery(
    tmp_path, monkeypatch, operation, status
):
    project = missing_qualifier_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    if status:
        source = project.source_root / "ru.ts"
        inactive = f'''<message><source>Open</source><comment>state</comment>
<translation type="{status}">Открыто</translation></message>'''
        source.write_text(
            source.read_text().replace("</context>", inactive + "</context>")
        )
    assert_blocked_delivery(
        project,
        operation,
        "Default translation would shadow.*state",
        monkeypatch,
    )


def assert_blocked_delivery(project, operation, code, monkeypatch):
    profile = project.root / "profile"
    for path in [
        Path("build/demo/ru.qm"),
        Path("build/demo/i18n/catalogs.json"),
        Path("dist/demo-1.0.zip"),
    ]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"old")

    def files():
        return {
            p: p.read_bytes() for p in project.root.rglob("*") if p.is_file()
        }

    def unexpected_compilation(*args, **kwargs):
        pytest.fail("Invalid translation input reached Qt compilation")

    monkeypatch.setattr("subprocess.run", unexpected_compilation)
    previous = files()
    if operation == "compile":
        result = CliRunner().invoke(app, ["i18n", "compile"])
        assert result.exit_code == 1 and re.search(code, result.output)
    elif operation == "pack":
        with pytest.raises(BuildError, match=code):
            PluginPackager(project).pack()
    else:
        with pytest.raises(BuildError, match=code):
            PluginInstaller(project).install(
                InstallOptions(
                    output=profile,
                    editable=operation == "editable",
                )
            )
    assert files() == previous
    assert not profile.exists()


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_text_project_without_ids_delivers_qm(text_project):
    project = text_project
    (project.source_root / "actions.py").write_text(
        'QCoreApplication.translate("Panel","Open","verb")\n'
        'QCoreApplication.translate("Panel","%n files", n=count)'
    )
    result = CliRunner().invoke(app, ["i18n", "compile"])
    assert result.exit_code == 0, result.output
    installed = PluginInstaller(project).install(
        InstallOptions(output=project.root / "profile")
    )
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert "demo/i18n/catalogs.json" not in archive.namelist()
        data = archive.read("demo/ru.qm")
    assert data == (installed / "ru.qm").read_bytes()
    for qm in (data, Path("build/demo/ru.qm").read_bytes()):
        entries = read_catalog(exchange.convert(qm, "qm", "ts")).entries
        assert entries[TextKey("Panel", "Open", "state")].translations == (
            "Открыто",
        )


def test_literal_brace_with_percent_placeholder():
    data = (
        '<TS version="2.1" language="ru"><context><name>P</name>'
        "<message><source>literal { %1</source>"
        "<translation>литерал { %1</translation></message></context></TS>"
    )
    for text, valid in [("литерал { %1", True), ("литерал {", False)]:
        result = Analysis()
        catalog = read_catalog(data.replace("литерал { %1", text).encode())
        CatalogQuality(result, "ru.ts").inspect(catalog)
        assert result.complete is valid


def test_quality_checks_each_form():
    result = Analysis()
    catalog = read_catalog(TEXT.replace(">%n файл", ">файл").encode())
    counts = CatalogQuality(result, "ru.ts").inspect(catalog)
    assert counts["finished"] == 3
    assert [issue.code for issue in result.diagnostics] == ["I18N007"] * 3
    assert [issue.reason[-1] for issue in result.diagnostics] == [
        "1",
        "2",
        "3",
    ]
    reordered = Analysis()
    CatalogQuality(reordered, "ru.ts").inspect(
        read_catalog(b"""<TS version="2.1" language="ru">
<context><name>P</name><message><source>{a} {b}</source>
<translation>{b} {a}</translation></message></context></TS>"""),
    )
    assert not reordered.diagnostics
    assert fields("{a} {b} %% {{x}} %Ln %L1 %(value)s") == fields(
        "%Ln {b} {a} %L1 %(value)s"
    )
    assert fields("%1 %1") != fields("%1")
    assert fields("{n:{width}}") != fields("{n}")


@pytest.mark.skipif(
    not shutil.which("lconvert"), reason="Qt Linguist required"
)
def test_exchange_and_rejected_imports(tmp_path):
    source = tmp_path / "ru.ts"
    source.write_text(
        TEXT.replace(
            "<translation>Открыто", '<translation type="unfinished">Открыто'
        )
    )
    xlf = tmp_path / "ru.xlf"
    po = tmp_path / "ru.po"
    template = tmp_path / "source.pot"
    commit_files([export(source, p) for p in (xlf, po, template)])
    assert "fuzzy" in po.read_text()
    assert "Открыть" not in template.read_text()
    restored = export(xlf, tmp_path / "restored.ts")
    exchange.check_roundtrip(
        read_catalog(source.read_bytes()), read_catalog(restored.data)
    )
    assert merge_catalogs(source, [po]).data == source.read_bytes()
    saved = po.read_text()
    assert (
        read_exchange(saved.encode(), "po", Lookup.TEXT)
        .entries[TextKey("Panel", "Open", "state")]
        .status
        == "unfinished"
    )
    po.write_text(saved.replace("Открыть", "Показать"))
    commit_files([merge_catalogs(source, [po])])
    assert "Показать" in source.read_text()
    before = source.read_bytes()
    for old, new in [
        ("Open", "Unknown"),
        ("X-Language: ru", "X-Language: de"),
        ("nplurals=3", "nplurals=2"),
    ]:
        po.write_text(saved.replace(old, new))
        with pytest.raises(ValueError):
            merge_catalogs(source, [po])
        assert source.read_bytes() == before
    source.write_text(TEXT.replace("<message>", '<message custom="yes">'))
    with pytest.raises(ValueError, match="extensions"):
        export(source, tmp_path / "rejected.xlf")


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_zip_includes_both_modes_and_fallback(tmp_path):
    project = mixed_project(tmp_path)
    before = {p: p.read_bytes() for p in project.source_root.glob("*.ts")}
    with ZipFile(PluginPackager(project).pack()) as archive:
        manifest = json.loads(archive.read("demo/i18n/catalogs.json"))[
            "catalogs"
        ]
        assert [item["mode"] for item in manifest] == [
            "source",
            "text",
            "id",
            "id",
        ]
        assert all(archive.read("demo/" + item["path"]) for item in manifest)
    assert not list(project.source_root.rglob("*.qm"))
    assert before == {p: p.read_bytes() for p in before}
    assert len(compile_project(project)) == 4
