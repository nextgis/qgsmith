from pathlib import Path

import pytest
from test_pack import _project

from qgsmith.features.check import Artifact
from qgsmith.features.publish.plan import plan
from qgsmith.features.publish.service import publish


@pytest.mark.parametrize(
    "status,match", [(200, True), (200, False), (403, False)]
)
def test_existing_qgis_release(artifact, monkeypatch, status, match):
    from dataclasses import replace
    from hashlib import sha256
    from unittest.mock import Mock

    from qgsmith.features.publish import qgis
    from qgsmith.features.publish.plan import Target

    data = b"PK\x03\x04example"
    if match:
        artifact = replace(artifact, digest=sha256(data).hexdigest())
    monkeypatch.delenv("QGIS_PLUGIN_TOKEN", raising=False)
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = status
    response.read.return_value = data
    monkeypatch.setattr(qgis, "HTTPSConnection", Mock(return_value=connection))
    monkeypatch.setattr(qgis, "_request", Mock(side_effect=[200, 200]))
    targets = [
        Target(key, key, "repo", "1", "title") for key in ("github", "qgis")
    ]
    upload = Mock()
    messages = []

    def prepare(target, checked):
        return (
            upload
            if target.provider == "github"
            else qgis.prepare_qgis(checked)
        )

    if match:
        publish(targets, artifact, prepare, messages.append)
        upload.assert_called_once()
        assert messages[-1].startswith("Skipped qgis")
    else:
        with pytest.raises(RuntimeError, match="differs|unavailable"):
            publish(targets, artifact, prepare, messages.append)
        upload.assert_not_called()
    connection.request.assert_called_once_with(
        "GET", "/plugins/plugin/version/1.0/download/"
    )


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
    repo = "org/project" if cli == "gh" else "gitlab.com/org/project"
    target = Target("test", provider, repo, "v1", "Title")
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


def test_repka(monkeypatch, artifact):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from qgsmith.features.publish.plan import Target
    from qgsmith.features.publish.repka import prepare_repka

    sdk = pytest.importorskip("repka_sdk")
    target = Target(
        "test",
        "repka",
        "repo",
        "1.0",
        "title",
        "https://rm.nextgis.com",
        "plugin",
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.repositories.get.return_value = SimpleNamespace(
        id=1, type=sdk.RepositoryType.QGIS
    )
    client.packages.get.return_value = SimpleNamespace(repository_id=1)
    client.releases.list.return_value = []
    create = client.releases.create_from_paths
    create.return_value.assets = [SimpleNamespace(name="plugin.zip")]
    monkeypatch.setattr(sdk, "RepkaClient", lambda *a, **k: client)
    monkeypatch.setattr(
        sdk.config,
        "resolve_configuration",
        lambda url: SimpleNamespace(username="user", password="test"),
    )
    upload = prepare_repka(target, artifact)
    create.assert_not_called()
    upload()
    assert create.call_args.args[2].tags == ["1.0"]
    assert create.call_args.args[1] == [artifact.path]


@pytest.mark.parametrize("final", [200, 404])
def test_qgis_submission(tmp_path, artifact, monkeypatch, final):
    from dataclasses import replace
    from hashlib import sha256
    from unittest.mock import Mock

    from qgsmith.features.publish import qgis

    path = tmp_path / "plugin.zip"
    path.write_bytes(b"plugin bytes")
    request = Mock(side_effect=[200, 404, 302, final])
    monkeypatch.setattr(qgis, "_request", request)
    monkeypatch.setenv("QGIS_PLUGIN_TOKEN", "test")
    upload = qgis.prepare_qgis(
        replace(
            artifact, path=path, digest=sha256(path.read_bytes()).hexdigest()
        )
    )
    assert request.call_count == 2
    if final == 404:
        with pytest.raises(RuntimeError, match="not confirmed"):
            upload()
    else:
        upload()
    endpoint, body, headers = request.call_args_list[2].args
    assert endpoint == "/plugins/api/plugin/version/add/"
    assert b"plugin bytes" in body
    assert b'name="package"' in body
    assert headers["Authorization"] == "Bearer test"


def test_offline_cli(tmp_path, monkeypatch):
    pytest.importorskip("bandit")
    from typer.testing import CliRunner

    from qgsmith.cli.app import app
    from qgsmith.features.pack.packager import PluginPackager

    project = _project(tmp_path)
    (project.source_root / "plugin.py").write_text("value = 1")
    path = PluginPackager(project).pack()
    with (project.root / "pyproject.toml").open("a") as config:
        config.write(
            '\n[tool.qgsmith.publish.official]\nprovider="github"\nrepository="owner/project"\n'
        )
    monkeypatch.chdir(project.root)
    monkeypatch.delenv("QGIS_PLUGIN_TOKEN", raising=False)
    runner = CliRunner()
    assert runner.invoke(app, ["publish"]).exit_code == 2
    for action in (["check"], ["publish", "--dry-run", "--all"]):
        result = runner.invoke(app, [*action, str(path)])
        assert result.exit_code == 0, result.exception
        assert "SHA-256" in result.output
    assert "owner/project" in result.output


def test_partial_failure_stops_batch(tmp_path, artifact):
    project = _project(tmp_path)
    project.qgsmith_settings["publish"] = {
        key: {"provider": "github", "repository": f"org/{key}"}
        for key in ("one", "two", "three")
    }
    calls = []

    def prepare(target, checked):
        def upload():
            calls.append((target.name, checked))
            if target.name == "two":
                raise RuntimeError("network")

        return upload

    with pytest.raises(RuntimeError, match="two: publication not confirmed"):
        publish(plan(project, artifact, [], True), artifact, prepare, print)
    assert calls == [("one", artifact), ("two", artifact)]
