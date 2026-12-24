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


@pytest.mark.parametrize(
    "provider,cli", [("github", "gh"), ("gitlab", "glab")]
)
def test_forge(monkeypatch, provider, cli, artifact):
    import json

    from qgsmith.features.publish import forge
    from qgsmith.features.publish.plan import Target

    calls = []
    target = Target("test", provider, "org/project", "v1", "Title")
    assets = [{"name": "plugin.zip"}]

    def run(command, **kwargs):
        calls.append(command)
        if kwargs.get("missing_ok"):
            return ""
        return json.dumps(
            {
                "tag_name": "v1",
                "assets": assets if cli == "gh" else {"links": assets},
            }
        )

    monkeypatch.setattr(forge.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(forge, "_run", run)
    upload = forge.prepare_forge(target, artifact)
    assert len(calls) == 2
    upload()
    assert calls[2][:4] == [cli, "release", "create", "v1"]
    assert ("--verify-tag" if cli == "gh" else "--no-update") in calls[2]
