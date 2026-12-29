# SPDX-License-Identifier: GPL-2.0-or-later

import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.catalogs.reader import Lookup, read_catalog
from qgsmith.features.i18n.catalogs.storage import CatalogWrites
from qgsmith.features.i18n.catalogs.update import CatalogUpdate
from qgsmith.features.i18n.compilation.compiler import (
    Delivery,
    QtToolchain,
    RuntimeCatalog,
    compile_project,
)
from qgsmith.features.i18n.exchange.conversion import (
    check_roundtrip,
    convert,
    export,
)
from qgsmith.features.i18n.model import TextKey
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.project.context import ProjectLocator
from qgsmith.infrastructure.filesystem.atomic import commit_files


@pytest.fixture
def project(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="maps"
version="1"
description="Maps"
authors=[{name="Q",email="a@example.com"}]
[tool.qgsmith]
display-name="Maps"
description="Maps"
about="Maps"
requires-qgis=">=3.32"
[tool.qgsmith.i18n.domains.viewer]
include=["src/maps/viewer/**"]
files=["src/maps/viewer/ru.ts"]
[tool.qgsmith.i18n.domains.editor]
include=["src/maps/editor/**"]
files=["src/maps/editor/ru.ts"]
""")
    for domain in ["viewer", "editor"]:
        folder = Path("src/maps") / domain
        folder.mkdir(parents=True)
        (folder / "panel.py").write_text(f'''from maps.shared import label
#: {domain}
label("Open")
label("{domain}")
''')
        (folder / "ru.ts").write_text(f"""<TS version="2.1" language="ru">
<context><name>P</name><message><source>Open</source>
<translation>{domain} translation</translation></message></context></TS>""")
    Path("src/maps/shared.py").write_text(
        'def label(text): return QCoreApplication.translate("P",text)'
    )
    Path("src/maps/__init__.py").touch()
    return ProjectLocator().discover()


@pytest.mark.parametrize("main", ["plugin", "maps"])
def test_default_metadata_follows_plugin_root(project, main):
    groups = {"shared": {"root": "src/maps/editor"}}
    if main != "plugin":
        groups[main] = {"root": "src/maps"}
    project.qgsmith_settings["i18n"] = {"languages": ["ru"], "domains": groups}
    key = TextKey("maps.metadata", "Maps", "description")
    result = analyze(project)
    assert result.complete, result.diagnostics
    assert key in result.domains[main]
    assert key not in result.domains["shared"]
    project.qgsmith_settings["i18n"]["metadata"] = False
    assert key not in analyze(project).domains[main]


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_project_exclusions_match_the_packaged_python_tree(project):
    project.qgsmith_settings["i18n"] = {
        "languages": ["ru"],
        "metadata": False,
        "include": ["src/maps"],
        "exclude": ["src/maps/extraction_only.py"],
        "files": ["src/maps/i18n/ru.ts", "src/maps/i18n/*.ts"],
    }
    project.qgsmith_settings["exclude-files"] = [
        "src/maps/**/generated.py",
        "src/maps/prefix*",
        "src/maps/skip_dir",
        "src/maps/exact.py",
        "src/maps/name?.py",
        "src/maps/name*/",
    ]
    retained = {
        "keep.py",
        "nested/keep.py",
        "exact_match.py",
        "namedir/keep.py",
    }
    excluded = {
        "generated.py",
        "nested/generated.py",
        "prefix_dir/filtered.py",
        "prefix_match.py",
        "skip_dir/filtered.py",
        "exact.py",
        "name1.py",
    }
    for name in retained | excluded | {"extraction_only.py"}:
        path = project.source_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'QCoreApplication.translate("Selection", "{name}")')

    # Bootstrap the exact configured catalog; the overlapping wildcard then
    # finds the same primary, independent of the source include/exclude rules.
    catalog = project.source_root / "i18n/ru.ts"
    catalog.parent.mkdir()
    catalog.write_text('<TS version="2.1" language="ru"/>')
    result = analyze(project, catalog_action="update")
    assert result.complete, result.errors()
    assert CatalogUpdate(project.root, result, False).write(None) == [
        "src/maps/i18n/ru.ts"
    ]
    current = analyze(project, catalog_action="compare")
    current.check_current()
    assert current.complete, current.errors()
    entries = read_catalog(catalog.read_bytes()).entries
    assert {
        key.source for key in entries if key.context == "Selection"
    } == retained
    candidates = retained | excluded | {"extraction_only.py"}
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert set(archive.namelist()) & {
            f"maps/{name}" for name in candidates
        } == {f"maps/{name}" for name in retained | {"extraction_only.py"}}


def test_default_metadata_requires_text_catalog(project):
    for settings in (
        {},
        {"languages": ["ru"], "lookup": "id"},
        {"languages": ["ru"], "metadata": False},
    ):
        project.qgsmith_settings["i18n"] = settings
        result = analyze(project)
        assert result.complete and not result.metadata_context


def test_metadata_domain_ownership(project):
    settings = project.qgsmith_settings["i18n"]
    settings["metadata"] = True
    assert not analyze(project).complete
    del settings["metadata"]
    for domain in settings["domains"].values():
        domain["metadata"] = True
    assert not analyze(project).complete


def test_shared_module_keeps_its_own_catalog(project):
    project.qgsmith_settings["i18n"]["domains"] = {
        "plugin": {
            "include": ["src/maps/**"],
            "exclude": ["src/maps/shared.py"],
            "files": ["src/maps/viewer/ru.ts"],
        },
        "shared": {
            "include": ["src/maps/shared.py"],
            "files": ["src/maps/editor/ru.ts"],
        },
    }
    with Path("src/maps/shared.py").open("a") as module:
        module.write('\nlabel("Common")\n')
    result = analyze(project, catalog_action="compare")
    assert result.complete, result.diagnostics
    assert set(result.domains["shared"]) == {TextKey("P", "Common")}
    assert TextKey("P", "Open") in result.domains["plugin"]
    assert (
        TextKey("maps.metadata", "Maps", "description")
        in result.domains["plugin"]
    )
    assert result.catalogs.plans["src/maps/editor/ru.ts"]["added"] == [
        TextKey("P", "Common")
    ]


def test_metadata_in_one_domain(project):
    settings = project.qgsmith_settings
    settings["i18n"]["domains"]["viewer"]["metadata"] = True
    settings["changelog"] = {"file": "changes.txt"}
    Path("changes.txt").write_text("First release")
    project.project_settings["keywords"] = ["GIS", "maps"]
    result = analyze(project, catalog_action="compare")
    assert result.complete, result.diagnostics
    keys = {
        TextKey("maps.metadata", "Maps", field)
        for field in ("display-name", "description", "about")
    }
    keys.update(
        {
            TextKey("maps.metadata", "First release", "changelog"),
            TextKey("maps.metadata", "GIS, maps", "keywords"),
        }
    )
    assert keys <= result.domains["viewer"].keys()
    assert not keys & result.domains["editor"].keys()
    commit_files(CatalogWrites(project.root, result).prepare())
    updated = analyze(project, catalog_action="compare")
    path = "src/maps/viewer/ru.ts"
    original = updated.catalogs.snapshots[path]
    delivery = Delivery.prepare(updated)
    assert keys <= original.catalog.entries.keys()
    assert not keys & delivery.catalogs[path].catalog.entries.keys()
    assert not commit_files(CatalogWrites(project.root, updated).prepare())
    for name in ("viewer", "editor"):
        catalog = read_catalog(Path(f"src/maps/{name}/ru.ts").read_bytes())
        assert keys & catalog.entries.keys() == (
            keys if name == "viewer" else set()
        )


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
@pytest.mark.parametrize("suffix", ["ts", "xlf"])
@pytest.mark.parametrize("explicit", [True, False])
def test_metadata_in_archive(project, suffix, explicit):
    groups = project.qgsmith_settings["i18n"]["domains"]
    domain = groups["viewer"]
    if explicit:
        domain["metadata"] = True
    else:
        groups["plugin"] = groups.pop("viewer")
    path = Path("src/maps/viewer/ru.ts")
    data = (
        path.read_text()
        .replace(
            "</TS>",
            """<context><name>maps.metadata</name>
<message><source>Maps</source><comment>description</comment>
<translation>Карты</translation></message>
<message><source>Maps</source><comment>about</comment>
<translation type="unfinished">Черновик</translation></message>
<message><source>Old</source><comment>display-name</comment>
<translation>Старое</translation></message></context></TS>""",
        )
        .encode()
    )
    if suffix == "xlf":
        path = path.with_suffix(".xlf")
        domain["files"] = [path.as_posix()]
        data = convert(data, "ts", "xlf")
    path.write_bytes(data)
    with ZipFile(PluginPackager(project).pack()) as archive:
        metadata = archive.read("maps/metadata.txt").decode()
        assert "description[ru]=Карты" in metadata
        assert "about[ru]" not in metadata and "name[ru]" not in metadata
        for name in ("editor", "viewer"):
            qm = archive.read(f"maps/{name}/ru.qm")
            entries = read_catalog(convert(qm, "qm", "ts")).entries
            assert set(entries) == {TextKey("P", "Open")}
    assert path.read_bytes() == data


def test_domain_plan_and_update(project):
    result = analyze(project, catalog_action="compare")
    assert result.complete, result.diagnostics
    for name in ("editor", "viewer"):
        path = f"src/maps/{name}/ru.ts"
        assert result.catalogs.catalog_domains[path] == name
        assert result.catalogs.plans[path]["added"] == [TextKey("P", name)]
        assert result.catalogs.plans[path]["vanished"] == []
        common = result.domains[name][TextKey("P", "Open")]
        assert common.extra_comments == [name]
        assert [loc.path for loc in common.locations] == [
            f"src/maps/{name}/panel.py"
        ]
    writes = CatalogWrites(project.root, result)
    assert len(commit_files(writes.prepare())) == 2
    for name in ("editor", "viewer"):
        path = Path(f"src/maps/{name}/ru.ts")
        entries = read_catalog(path.read_bytes()).entries
        assert set(entries) == {TextKey("P", "Open"), TextKey("P", name)}
        assert entries[TextKey("P", "Open")].translations == (
            name + " translation",
        )
    Path("src/maps/editor/panel.py").write_text(
        'from maps.shared import label\nlabel("Open")'
    )
    preview = CliRunner().invoke(
        app, ["i18n", "update", "--dry-run", "-f", "json"]
    )
    assert preview.exit_code == 0, preview.stdout
    plans = json.loads(preview.stdout)["catalogs"]
    assert plans["src/maps/editor/ru.ts"]["vanished"][0]["source"] == "editor"
    assert not plans["src/maps/viewer/ru.ts"]["vanished"]
    assert not plans["src/maps/viewer/ru.ts"]["added"]


def test_domain_cli_selection(project):
    runner = CliRunner()
    both = runner.invoke(
        app, ["i18n", "stats", "-d", "editor", "-d", "viewer", "-f", "json"]
    )
    assert set(json.loads(both.stdout)["catalog_domains"].values()) == {
        "editor",
        "viewer",
    }
    editor = Path("src/maps/editor/ru.ts")
    before = editor.read_bytes()
    for command in ["extract", "check", "stats", "update"]:
        args = ["i18n", command, "-d", "viewer", "-f", "json"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert "editor" not in data["catalog_domains"].values()
        if command != "stats":
            assert {m["domain"] for m in data["messages"]} == {"viewer"}
    assert data["updated"] == ["src/maps/viewer/ru.ts"]
    assert editor.read_bytes() == before
    assert runner.invoke(app, ["i18n", "update", "-d", "typo"]).exit_code == 1


def test_overlap_and_duplicate_primaries(project):
    viewer = project.qgsmith_settings["i18n"]["domains"]["viewer"]
    viewer["include"] = ["src/maps/**"]
    assert not analyze(project).complete
    viewer["include"] = ["src/maps/viewer/**"]
    viewer["files"] = ["src/maps/viewer/*.ts"]
    shutil.copy("src/maps/viewer/ru.ts", "src/maps/viewer/second.ts")
    result = analyze(project, catalog_action="compare")
    assert not result.complete
    assert "Ambiguous primary" in result.diagnostics[-1].reason


qt_tools = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("lconvert", "lrelease")),
    reason="Qt Linguist tools required",
)


@qt_tools
def test_domain_qms_in_archive(project):
    artifacts = compile_project(project)
    assert {a.domain for a in artifacts} == {"editor", "viewer"}
    with ZipFile(PluginPackager(project).pack()) as archive:
        manifest = json.loads(archive.read("maps/i18n/catalogs.json"))[
            "catalogs"
        ]
        assert len(manifest) == 2
        for item in manifest:
            name = item["domain"]
            assert item["path"] == f"{name}/ru.qm"
            data = archive.read("maps/" + item["path"])
            catalog = read_catalog(convert(data, "qm", "ts"))
            assert catalog.entries[TextKey("P", "Open")].translations == (
                name + " translation",
            )


@qt_tools
def test_separate_id_fallbacks_and_global_collisions(project):
    for name, options in project.qgsmith_settings["i18n"]["domains"].items():
        path = Path(f"src/maps/{name}/ids.ts")
        options["catalogs"] = [
            {"files": options.pop("files"), "lookup": "text"},
            {"files": [str(path)], "lookup": "id"},
        ]
        path.write_text(f'''<TS version="2.1" language="ru"><context>
<name>P</name><message id="{name}.open"><source>Open</source>
<translation>Открыть</translation></message></context></TS>''')
    artifacts = compile_project(project)
    assert {str(a.path) for a in artifacts if a.mode == "source"} == {
        "i18n/editor/ids_source_en.qm",
        "i18n/viewer/ids_source_en.qm",
    }
    shutil.copy("src/maps/editor/ids.ts", "src/maps/viewer/ids.ts")
    with pytest.raises(ValueError, match="Duplicate ID"):
        compile_project(project)


@pytest.mark.parametrize(
    ("language", "context", "source"),
    [
        ("ja", "Panel", "%n files"),
        ("en", "Panel", "%n files"),
        ("en", "", "demo.files"),
    ],
)
def test_verify_qm_rejects_lost_numerus_with_equal_text(
    monkeypatch, language, context, source
):
    data = f"""<TS version="2.1" language="{language}">
<context><name>{context}</name>
<message numerus="yes"><source>{source}</source><translation>
<numerusform>Same</numerusform></translation></message></context></TS>""".encode()
    ordinary = (
        data.replace(b' numerus="yes"', b"")
        .replace(b"<numerusform>", b"")
        .replace(b"</numerusform>", b"")
        .replace(b"<translation>\n", b"<translation>")
    )
    expected = read_catalog(data)
    key = TextKey(context, source)
    assert (
        expected.entries[key].translations
        == read_catalog(ordinary).entries[key].translations
    )
    monkeypatch.setattr(
        "qgsmith.features.i18n.compilation.compiler.convert",
        lambda *args: ordinary,
    )
    with pytest.raises(ValueError, match="numerus"):
        QtToolchain("lrelease").verify(expected, b"qm")


@pytest.mark.parametrize("by_id", [False, True])
@pytest.mark.parametrize(
    "attribute,translation",
    [("", "<numerusform>Same</numerusform>"), (' numerus="yes"', "Same")],
)
def test_inconsistent_single_form_ts_rejected_before_compilation(
    by_id, attribute, translation
):
    data = f'''<TS version="2.1" language="ja"><context><name>P</name>
<message id="demo.files"{attribute}><source>%n files</source>
<translation>{translation}</translation></message></context></TS>'''.encode()
    with pytest.raises(ValueError, match="numerus"):
        catalog = read_catalog(data, Lookup.ID if by_id else Lookup.TEXT)
        RuntimeCatalog(catalog).render()


@pytest.mark.parametrize(
    "tool,reader", [("lrelease", "lconvert"), ("lrelease6", "lconvert6")]
)
@pytest.mark.parametrize(
    "by_id,source",
    [(False, "%n files"), (False, "%Ln files"), (True, "%n files")],
)
def test_real_single_form_target_qm(tool, reader, by_id, source):
    if not shutil.which(tool) or not shutil.which(reader):
        pytest.skip("Qt Linguist required")
    data = f"""<TS version="2.1" language="ja"><context><name>Panel</name>
<message id="demo.files" numerus="yes"><source>{source}</source>
<translation><numerusform>%n 件</numerusform></translation>
</message></context></TS>""".encode()
    catalog = read_catalog(data, Lookup.ID if by_id else Lookup.TEXT)
    ts = RuntimeCatalog(catalog).render()
    key = TextKey("", "demo.files") if by_id else TextKey("Panel", source)
    assert read_catalog(ts).entries[key].plural
    qm = QtToolchain(tool).compile(ts)
    restored = read_catalog(convert(qm, "qm", "ts", reader)).entries[key]
    assert restored.translations == ("%n 件",)
    assert restored.plural == ("%n" in key.source)


def test_qm_lookup_qualifiers(monkeypatch):
    data = b"""<TS version="2.1" language="ru"><context><name>P</name>
<message><source>Open</source><comment>verb</comment>
<translation>V</translation></message>
<message><source>Open</source><comment>state</comment>
<translation>S</translation></message></context></TS>"""
    expected = read_catalog(data)
    normalized = data.replace(b"<comment>verb</comment>", b"")
    monkeypatch.setattr(
        "qgsmith.features.i18n.compilation.compiler.convert",
        lambda data, *args: data,
    )
    QtToolchain("lrelease").verify(expected, data)
    for bad in [
        normalized,
        normalized.replace(b"state", b"wrong"),
        data.replace(b"state", b"temp")
        .replace(b"verb", b"state")
        .replace(b"temp", b"verb"),
        data.replace(b"<comment>state</comment>", b""),
    ]:
        with pytest.raises(ValueError, match="lookup"):
            QtToolchain("lrelease").verify(expected, bad)


@pytest.mark.parametrize(
    "tool,reader", [("lrelease", "lconvert"), ("lrelease6", "lconvert6")]
)
def test_real_qm_rejects_exchanged_qualifiers(tool, reader):
    if not shutil.which(tool) or not shutil.which(reader):
        pytest.skip("Qt Linguist required")
    data = b"""<TS version="2.1" language="ru"><context><name>P</name>
<message><source>A</source><comment>first</comment>
<translation>One</translation></message>
<message><source>A</source><comment>second</comment>
<translation>Two</translation></message></context></TS>"""
    qm = QtToolchain(tool).compile(data)
    changed = (
        data.replace(b"first", b"tmp")
        .replace(b"second", b"first")
        .replace(b"tmp", b"second")
    )
    with pytest.raises(ValueError, match="lookup"):
        QtToolchain(tool).verify(read_catalog(changed), qm)


@qt_tools
def test_independent_ts_and_xliff_domains(project):
    options = project.qgsmith_settings["i18n"]["domains"]["viewer"]
    viewer = Path("src/maps/viewer/ru.xlf")
    options["files"] = [str(viewer)]
    viewer.write_bytes(
        convert(viewer.with_suffix(".ts").read_bytes(), "ts", "xlf")
    )
    result = analyze(project, catalog_action="compare")
    commit_files(CatalogWrites(project.root, result).prepare())
    assert set(read_catalog(viewer.read_bytes()).entries) == {
        TextKey("P", "Open"),
        TextKey("P", "viewer"),
    }
    second = analyze(project, catalog_action="compare")
    assert second.complete and not any(second.catalogs.refresh.values())
    assert all(
        not plan["vanished"] and not plan["added"]
        for plan in second.catalogs.plans.values()
    )
    assert {a.domain for a in compile_project(project)} == {"editor", "viewer"}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b"panel.py", b"lost.py"),
        (b">42<", b">7<"),
        (b'flag="keep"', b""),
        (b"<ext:tag/>", b""),
        (b'approved="yes"', b'approved="yes" state="new"'),
    ],
)
def test_xliff_metadata_loss(old, new):
    data = b"""<xliff version="1.2"
 xmlns="urn:oasis:names:tc:xliff:document:1.2"
 xmlns:ext="urn:test"><file original="panel.py" source-language="en"
 target-language="ru"><body><group restype="x-trolltech-linguist-context"
 resname="Panel" flag="keep"><trans-unit id="m" approved="yes">
 <source>Open</source><target>Show</target><context-group purpose="location">
 <context context-type="linenumber">42</context></context-group>
 <ext:tag/></trans-unit></group></body></file></xliff>"""
    with pytest.raises(ValueError, match="metadata"):
        check_roundtrip(
            read_catalog(data), read_catalog(data.replace(old, new))
        )


@qt_tools
def test_linguist_location_roundtrip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nname="example"')
    for name in ("panel", "second"):
        Path(name + ".py").write_text('QCoreApplication.translate("P","Map")')
    output = CliRunner().invoke(
        app, ["i18n", "add", "ru", "-o", "example.xlf"]
    )
    assert output.exit_code == 0, output.stdout
    payload = Path("example.xlf").read_bytes()
    exported = export(Path("example.xlf"), Path("example.ts"))
    assert (
        read_catalog(exported.data).entries.keys()
        == read_catalog(payload).entries.keys()
    )
    catalog = read_catalog(convert(payload, "xlf", "ts"))
    item = catalog.entries[TextKey("P", "Map")].element
    assert [
        (e.get("filename"), e.get("line")) for e in item.findall("location")
    ] == [("panel.py", "1"), ("second.py", "1")]


@qt_tools
def test_runtime_in_packaged_domains(project, tmp_path):
    import os
    import subprocess

    python = os.getenv("QGSMITH_QGIS_PYTHON")
    if not python:
        pytest.skip("Set QGSMITH_QGIS_PYTHON to a Python with QGIS")
    config = Path("pyproject.toml")
    config.write_text(config.read_text() + 'runtime="src/maps/editor/i18n"\n')
    project = ProjectLocator().discover()
    root = project.source_root
    (root / "viewer/panel.py").write_text("""from maps.i18n import qtTranslate
def label(): return qtTranslate("Viewer", "Open")""")
    (root / "editor/panel.py").write_text("""from .i18n import qtTranslate
def label(): return qtTranslate("Editor", "Open")""")
    for name in ("editor", "viewer"):
        ts = root / name / "ru.ts"
        ts.write_text(ts.read_text().replace(">P<", f">{name.title()}<"))
    for command in ("setup", "update", "check"):
        result = CliRunner().invoke(app, ["i18n", command])
        assert result.exit_code == 0, result.output
    out = tmp_path / "unpacked"
    with ZipFile(PluginPackager(project).pack()) as archive:
        document = json.loads(archive.read("maps/i18n/catalogs.json"))
        assert document["version"] == 1
        assert len(document["catalogs"]) == 2
        archive.extractall(out)
    probe = """import sys
from pathlib import Path
from qgis.core import QgsApplication, Qgis
from maps import i18n
from maps.editor import i18n as local
from maps.viewer.panel import label as view
from maps.editor.panel import label as edit
app = QgsApplication([], False, str(Path.cwd() / 'profile'))
assert i18n.__version__ == local.__version__ == '1.2.0'
assert local.qtTranslate('P', '{item[key]}', item={'key':'OK'}) == 'OK'
try:
    local.qtTrId('id', source='reserved')
except TypeError:
    pass
else:
    raise AssertionError('Expected reserved argument rejection')
assert i18n.Translations is not local.Translations
assert i18n.QT_TRANSLATE_NOOP3('P','Open','verb') == ('Open','verb')
assert i18n.QT_TRID_NOOP('id') == 'id'
assert i18n.QT_TR_NOOP('Test') == 'Test'
assert local.QT_TR_N_NOOP('%n') == '%n'
assert local.QT_TRANSLATE_N_NOOP('P', '%n') == '%n'
assert local.QT_TRID_N_NOOP('id') == 'id'
assert local.qtTrId('id') == 'id'
assert i18n.QT_TRANSLATE_NOOP('P','Open') == 'Open'
loader = i18n.Translations()
loader.load()
loader.load('ru_RU')
assert view() == 'viewer translation' and edit() == 'editor translation'
loader.load('ru', domain='editor')
assert view() == 'Open' and edit() == 'editor translation'
loader.unload()
assert edit() == view() == 'Open'
assert 'qgsmith' not in sys.modules
print(Qgis.QGIS_VERSION, i18n.interface_language(), 'two copies OK')
"""
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH="")
    subprocess.run([python, "-c", probe], cwd=out, env=env, check=True)
