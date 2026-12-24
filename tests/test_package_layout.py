from pathlib import Path
from zipfile import ZipFile

import pytest

from qgsmith.features.pack.packager import PluginPackager
from qgsmith.project.context import ProjectLocator


@pytest.mark.parametrize("base", ["", "src"])
def test_package_data_uses_same_root_as_sources(tmp_path: Path, base: str):
    package = tmp_path / base / "maps"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    unrelated = tmp_path / "src" / "other"
    unrelated.mkdir(parents=True)
    (unrelated / "__init__.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        """[project]
name = 'maps'
version = '1.0'
description = 'Test maps'
authors = [{name = 'Alice', email = 'alice@example.com'}]
[tool.qgsmith]
display-name = 'Map Browser'
description = 'Test maps'
about = 'Maps'
requires-qgis = '>=3.32'
[tool.qgsmith.package-data]
'maps.pack' = ['*.ini', '*.svg']
'maps.i18n' = ['*.qm']
""",
        encoding="utf-8",
    )
    paths = [
        "pack/groups/osm/map.ini",
        "pack/groups/osm/icon.svg",
        "i18n/ru.qm",
    ]
    for relative in paths:
        path = package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"data")
    (package / "pack/private.txt").touch()
    archive = PluginPackager(ProjectLocator().discover(tmp_path)).pack()
    with ZipFile(archive) as result:
        assert sorted(result.namelist()) == sorted(
            f"maps/{path}" for path in [*paths, "__init__.py", "metadata.txt"]
        )
        assert b"name=Map Browser" in result.read("maps/metadata.txt")
    assert not (package / "metadata.txt").exists()
