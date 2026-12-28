from zipfile import ZipFile

import pytest
from test_pack import _project

from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.package.validation.check import check


@pytest.mark.parametrize(
    "name", ["../escape", "other/a", "my-plugin/../a", "my-plugin/PLUGIN.py"]
)
def test_invalid_path(tmp_path, name):
    project = _project(tmp_path)
    path = PluginPackager(project).pack()
    with ZipFile(path, "a") as archive:
        archive.writestr(name, "pass")
    with pytest.raises(ValueError, match="archive path"):
        check(project, path)


def test_version_and_syntax(tmp_path):
    project = _project(tmp_path)
    path = PluginPackager(project).pack()
    project.project_settings["version"] = "0.2.0"
    with pytest.raises(ValueError, match="version differs"):
        check(project, path)
    with ZipFile(path, "a") as archive:
        archive.writestr("my-plugin/broken.py", "return 1")
    with pytest.raises(ValueError, match="broken.py"):
        check(project, path)


def test_bandit_checks_packaged_source(tmp_path):
    pytest.importorskip("bandit")
    project = _project(tmp_path)
    source = project.source_root / "plugin.py"
    source.write_text("value = 1")
    artifact = check(project)
    source.write_text("assert value")
    assert check(project, artifact.path) == artifact
    with pytest.raises(RuntimeError, match="B101"):
        check(project)
