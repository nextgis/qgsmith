from pathlib import Path

import pytest
from test_pack import _project

from qgsmith.features.check import Artifact
from qgsmith.features.publish.plan import plan
from qgsmith.features.publish.service import publish


@pytest.fixture
def artifact():
    return Artifact(Path("plugin.zip"), "plugin", "1.0", "abc", "notes", False)


def test_plan(tmp_path, artifact):
    project = _project(tmp_path)
    project.qgsmith_settings["publish"] = {
        "public": {
            "provider": "github",
            "repository": "org/repo",
            "tag": "v{version}",
        },
        "official": {"provider": "qgis"},
    }
    targets = plan(project, artifact, [], True)
    assert [t.tag for t in targets] == ["v1.0", "1.0"]
    for names in ([], ["missing"], ["public", "public"]):
        with pytest.raises(ValueError):
            plan(project, artifact, names, False)
    calls = []

    def prepare(target, artifact):
        if target.name == "official":
            raise RuntimeError("credentials missing")
        return lambda: calls.append(target.name)

    with pytest.raises(RuntimeError, match="credentials missing"):
        publish(targets, artifact, prepare, calls.append)
    assert not calls
