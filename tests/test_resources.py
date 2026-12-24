from pathlib import Path
from zipfile import ZipFile

import pytest

from qgsmith.features.build_cmd.builder import BuildError
from qgsmith.features.install.installer import InstallOptions, PluginInstaller
from qgsmith.features.pack.packager import PluginPackager
from qgsmith.project.context import ProjectContext


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "src" / "maps"
    (root / "ui").mkdir(parents=True)
    (root / "ui/icons.qrc").touch()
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
                "qrc-files": ["src/maps/ui/*.qrc"],
                "target-prefix": "_",
                "target-suffix": "_rc",
            },
        },
    )


@pytest.mark.parametrize("binding", ["PySide2", "PySide6"])
def test_resources_in_zip_and_install(project, monkeypatch, binding):
    from subprocess import CompletedProcess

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
    expected = "from qgis.PyQt import QtCore\n"
    with ZipFile(PluginPackager(project).pack()) as archive:
        data = archive.read("maps/ui/_icons_rc.py")
        assert data.decode().splitlines() == expected.splitlines()
    try:
        (project.root / "probe").symlink_to(stale)
    except OSError:
        editable = False
    else:
        editable = True
    options = InstallOptions(
        output=project.root / "profile", editable=editable
    )
    installed = PluginInstaller(project).install(options)
    assert (installed / output).read_text(encoding="utf-8") == expected
    assert stale.read_text(encoding="utf-8") == "old"


def test_catalogs_in_zip_and_install(project, monkeypatch):
    from subprocess import CompletedProcess

    source = project.source_root / "i18n/maps_ru.ts"
    source.parent.mkdir()
    source.touch()
    project.qgsmith_settings.pop("resources")
    project.qgsmith_settings["translations"] = {
        "ts-files": ["src/maps/i18n/*.ts"],
        "no-obsolete": True,
    }
    project.qgsmith_settings["package-data"] = {"maps.i18n": ["*.qm"]}
    data = b"\x00\xffcatalog"

    def compile_catalog(command, **kwargs):
        assert command[:-1] == ["lrelease", str(source), "-qm"]
        Path(command[-1]).write_bytes(data)
        return CompletedProcess(command, 0, stdout="")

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


def test_missing_resource_fails_before_replacing_plugin(project):
    (project.source_root / "ui/icons.qrc").unlink()
    output = project.root / "profile"
    existing = output / "maps/plugin.py"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    with pytest.raises(BuildError, match="No resource file"):
        PluginInstaller(project).install(
            InstallOptions(output=output, force=True)
        )
    assert existing.read_bytes() == b"old"
