# SPDX-License-Identifier: GPL-2.0-or-later

import shutil
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess
from zipfile import ZipFile

import pytest

from qgsmith.features.build.builder import BuildError
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.plugin.installer import InstallOptions, PluginInstaller
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.resources.compiler import collections


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "src" / "maps"
    (root / "ui").mkdir(parents=True)
    (root / "ui/icons.qrc").write_text("<RCC/>")
    (root / "__init__.py").touch()
    return ProjectContext(
        tmp_path,
        "maps",
        root,
        dict(
            version="1",
            description="Maps",
            authors=[dict(name="Q", email="a@example.com")],
        ),
        {
            "display-name": "Maps",
            "description": "Maps",
            "about": "Test maps",
            "requires-qgis": ">=3.32",
            "resources": {
                "files": ["src/maps/ui/*.qrc"],
                "filename": "_{stem}_rc.py",
            },
        },
    )


@pytest.mark.parametrize("binding", ["PySide2", "PySide6"])
def test_resources_in_zip_and_install(project, monkeypatch, binding):
    def compile_resource(command, **kwargs):
        assert command[:-1] == [
            "rcc",
            "-g",
            "python",
            "--compress-algo",
            "zlib",
        ]
        return CompletedProcess(
            command, 0, stdout=f"from {binding} import QtCore\n"
        )

    monkeypatch.setattr("subprocess.run", compile_resource)
    output = Path("ui/_icons_rc.py")
    stale = project.source_root / output
    stale.write_text("old", encoding="utf-8")
    with pytest.raises(BuildError, match=r"Output conflict.*_icons_rc.py"):
        PluginPackager(project).pack()
    assert stale.read_text(encoding="utf-8") == "old"
    stale.unlink()
    expected = "from qgis.PyQt import QtCore\n"
    with ZipFile(PluginPackager(project).pack()) as archive:
        data = archive.read("maps/ui/_icons_rc.py")
        assert data.decode().splitlines() == expected.splitlines()
    try:
        (project.root / "probe").symlink_to(
            project.source_root / "__init__.py"
        )
    except OSError:
        editable = False
    else:
        editable = True
    options = InstallOptions(
        output=project.root / "profile", editable=editable
    )
    installed = PluginInstaller(project).install(options)
    assert (installed / output).read_text(encoding="utf-8") == expected
    assert not stale.exists()


@pytest.fixture
def text_catalog(project):
    source = project.source_root / "i18n/maps_ru.ts"
    source.parent.mkdir()
    source.write_text("""<TS version="2.1" language="ru"><context>
    <name>Maps</name><message><source>Map</source><translation>Карта</translation>
    </message></context></TS>""")
    project.qgsmith_settings.pop("resources")
    project.qgsmith_settings["i18n"] = {
        "files": ["src/maps/i18n/*.ts"],
    }
    return source


def test_legacy_translation_settings_block_pack(project, text_catalog):
    settings = project.qgsmith_settings
    settings["translations"] = {"ts-files": settings.pop("i18n")["files"]}
    before = text_catalog.read_bytes()
    with pytest.raises(BuildError, match="tool.qgsmith.i18n"):
        PluginPackager(project).pack()
    assert text_catalog.read_bytes() == before
    assert not list(project.root.rglob("*.zip"))


def test_catalogs_in_zip_and_install(project, text_catalog, monkeypatch):
    source = text_catalog
    project.qgsmith_settings["i18n"]["files"].append(
        "src/maps/i18n/maps_ru.ts"
    )
    data = b"\x00\xffcatalog"
    compiled = []
    tool = project.root / "qt-tool"
    tool.write_bytes(b"mock executable")
    monkeypatch.setattr("shutil.which", lambda name: str(tool))

    def compile_catalog(command, **kwargs):
        if command[0] == "lconvert":
            assert kwargs["input"] == data
            return CompletedProcess(
                command, 0, stdout=source.read_bytes(), stderr=b""
            )
        assert command[:2] == ["lrelease", "-nounfinished"]
        assert command[-2] == "-qm"
        staged = Path(command[2])
        assert staged != source
        assert b"<source>Map</source>" in staged.read_bytes()
        compiled.append(source)
        Path(command[-1]).write_bytes(data)
        return CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr("subprocess.run", compile_catalog)
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert archive.read("maps/i18n/maps_ru.qm") == data
    stale = source.with_suffix(".qm")
    assert not stale.exists()
    stale.write_bytes(b"old")
    target = PluginInstaller(project).install(
        InstallOptions(output=project.root / "profile")
    )
    assert (target / "i18n/maps_ru.qm").read_bytes() == data
    assert stale.read_bytes() == b"old"
    assert compiled == [source]


@pytest.mark.parametrize("operation", ["pack", "install", "editable"])
def test_successful_lrelease_losing_a_key_blocks_delivery(
    project, text_catalog, monkeypatch, operation
):
    def incomplete(command, **kwargs):
        if command[0] == "lrelease":
            Path(command[-1]).write_bytes(b"incomplete QM")
            return CompletedProcess(command, 0, stdout=b"", stderr=b"")
        assert command[0] == "lconvert" and kwargs["input"] == b"incomplete QM"
        return CompletedProcess(
            command, 0, stdout=b'<TS version="2.1" language="ru"/>', stderr=b""
        )

    monkeypatch.setattr("subprocess.run", incomplete)
    assert_delivery_blocked(
        project, operation, "Compiled QM changed lookup.*Map"
    )
    assert not text_catalog.with_suffix(".qm").exists()


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_distinct_text_languages_in_zip(project, text_catalog):
    second = text_catalog.with_name("maps_fr.ts")
    second.write_bytes(
        text_catalog.read_bytes()
        .replace(b'"ru"', b'"fr"')
        .replace("Карта".encode(), b"Carte")
    )
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert archive.read("maps/i18n/maps_ru.qm")
        assert archive.read("maps/i18n/maps_fr.qm")


@pytest.mark.parametrize("operation", ["pack", "install", "editable"])
@pytest.mark.parametrize("languages", [("ru", "ru"), ("ru_RU", "ru-ru")])
def test_duplicate_text_primaries_block_delivery(
    project, text_catalog, monkeypatch, operation, languages
):
    second = text_catalog.with_name("other_ru.ts")
    original = text_catalog.read_bytes()
    for path, language in zip((text_catalog, second), languages, strict=True):
        path.write_bytes(original.replace(b'"ru"', f'"{language}"'.encode()))

    def unexpected_compile(*args, **kwargs):
        pytest.fail("Duplicate primary catalogs reached lrelease")

    monkeypatch.setattr("subprocess.run", unexpected_compile)
    assert_delivery_blocked(
        project,
        operation,
        r"Ambiguous primary catalogs: .*maps_ru\.ts, .*other_ru\.ts",
    )
    assert not list(text_catalog.parent.glob("*.qm"))


def assert_delivery_blocked(project, operation, reason):
    profile = project.root / "profile"
    old = project.root / "dist/maps-1.zip"
    if operation == "pack":
        old.parent.mkdir(parents=True)
        old.write_bytes(b"original")
    with pytest.raises(BuildError, match=reason):
        if operation == "pack":
            PluginPackager(project).pack()
        else:
            PluginInstaller(project).install(
                InstallOptions(
                    output=profile,
                    editable=operation == "editable",
                )
            )
    if operation == "pack":
        assert old.read_bytes() == b"original"
        assert list(old.parent.iterdir()) == [old]
    else:
        assert not profile.exists()


def test_missing_resource_fails_before_replacing_plugin(project, monkeypatch):
    monkeypatch.setattr(
        "subprocess.run",
        lambda command, **kwargs: CompletedProcess(
            command, 0, stdout="from PySide6 import QtCore\n"
        ),
    )
    output = project.root / "profile"
    installer = PluginInstaller(project)
    existing = (
        installer.install(InstallOptions(output=output)) / "ui/_icons_rc.py"
    )
    before = existing.read_bytes()
    (project.source_root / "ui/icons.qrc").unlink()
    with pytest.raises(BuildError, match="No resource file"):
        installer.install(InstallOptions(output=output, force=True))
    assert existing.read_bytes() == before


def _declare_actions(project):
    asset = project.source_root / "assets/icons/add.svg"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"<svg/>")
    project.qgsmith_settings["resources"]["collections"] = [
        {
            "name": "actions",
            "prefix": "/maps",
            "base": "src/maps/assets",
            "files": ["src/maps/assets/icons/add.svg"],
        }
    ]
    return asset


@pytest.mark.skipif(not shutil.which("rcc"), reason="Qt rcc required")
@pytest.mark.parametrize("mode", ["qrc", "toml", "both"])
def test_resource_models_compile_through_real_rcc(project, mode):
    asset = _declare_actions(project)
    qrc = project.source_root / "ui/icons.qrc"
    original = (
        b'<RCC><qresource prefix="/designer"><file alias="icon.svg">'
        b"../assets/icons/add.svg</file></qresource></RCC>"
    )
    qrc.write_bytes(original)
    settings = project.qgsmith_settings["resources"]
    settings.pop("filename")
    if mode == "qrc":
        settings.pop("collections")
    if mode == "toml":
        settings.pop("files")
    targets = []
    if mode != "toml":
        targets.append("ui/icons_rc.py")
    if mode != "qrc":
        targets.append("actions_rc.py")

    packager = PluginPackager(project)
    archive_path = packager.pack()
    initial = archive_path.read_bytes()
    with ZipFile(archive_path) as archive:
        for target in targets:
            assert b"from qgis.PyQt import QtCore" in archive.read(
                f"maps/{target}"
            )
    asset.touch()
    assert packager.pack().read_bytes() == initial
    assert qrc.read_bytes() == original

    settings["output"] = "generated"
    with ZipFile(packager.pack()) as archive:
        assert sorted(
            name for name in archive.namelist() if name.endswith("_rc.py")
        ) == sorted(
            f"maps/generated/{Path(target).name}" for target in targets
        )
        assert not any(name.endswith(".qrc") for name in archive.namelist())
    assert list(project.root.rglob("*.qrc")) == [qrc]


def test_toml_resource_xml_is_removed_on_compiler_error(project, monkeypatch):
    _declare_actions(project)
    settings = project.qgsmith_settings["resources"]
    settings.pop("files")
    (collection,) = collections(project)
    assert collection.entries[0].qt_path == ":/maps/icons/add.svg"
    temporary = []

    def fail(command, **kwargs):
        path = Path(command[-1])
        temporary.append(path)
        assert b'alias="icons/add.svg"' in path.read_bytes()
        assert not path.is_relative_to(project.root)
        raise CalledProcessError(1, command, stderr="test failure")

    monkeypatch.setattr("subprocess.run", fail)
    with pytest.raises(ValueError, match=r"rcc failed \(exit 1\)") as error:
        collection.compile()
    assert "test failure" not in str(error.value)
    assert len(temporary) == 1 and not temporary[0].exists()
