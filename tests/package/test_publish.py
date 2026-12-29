# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import pytest
from test_pack import _project

from qgsmith.features.package.publishing.plan import plan
from qgsmith.features.package.publishing.service import publish
from qgsmith.features.package.validation.check import Artifact


@pytest.mark.parametrize("version", ["1.0", "1.0rc1"])
def test_forgejo_cli(tmp_path, artifact, monkeypatch, version):
    from dataclasses import replace
    from hashlib import sha256
    from subprocess import CompletedProcess

    from qgsmith.features.package.publishing import forgejo
    from qgsmith.features.package.publishing.service import prepare_target

    project = _project(tmp_path)
    project.qgsmith_settings["publish"] = {
        "home": {
            "provider": "forgejo",
            "server": "https://git.example.org",
            "repository": "org/maps",
        }
    }
    artifact = replace(
        artifact, version=version, digest=sha256(b"zip").hexdigest()
    )
    (target,) = plan(project, artifact, ["home"], False)
    created = []

    def run(cmd, **kwargs):
        assert cmd[:5] == ["fj", "--style", "minimal", "-H", "git.example.org"]
        assert cmd[6:8] == ["-r", "org/maps"]
        if cmd[5] == "tag":
            assert cmd[8:] == ["view", f"v{version}"]
            return CompletedProcess(cmd, 0, b"tag id")
        if cmd[8] == "create":
            created.append(cmd)
        elif cmd[8] == "asset":
            assert cmd[9:13] == [
                "download",
                f"v{version}",
                "plugin.zip",
                "--output",
            ]
            Path(cmd[-1]).write_bytes(b"zip")
        elif not created:
            error = (
                b"Error: not found: missing"
                if "--by-tag" in cmd
                else b"Error: could not find release v1.0"
            )
            return CompletedProcess(cmd, 1, b"", error)
        return CompletedProcess(cmd, 0, b"release")

    monkeypatch.setattr(forgejo.shutil, "which", lambda _: "fj")
    monkeypatch.setattr(forgejo.subprocess, "run", run)
    upload = prepare_target(target, artifact)
    assert not created
    upload()
    assert prepare_target(target, artifact) is None
    (command,) = created
    assert f"--body={artifact.notes}" in command
    assert ("--prerelease" in command) == ("rc" in version)
    assert command[9:12] == [f"v{version}", "--tag", f"v{version}"]
    with pytest.raises(forgejo.PublicationError, match="Conflicting"):
        prepare_target(target, replace(artifact, digest="other"))
    with pytest.raises(forgejo.PublicationError, match="unsupported"):
        prepare_target(target, replace(artifact, digest="other"), replace=True)
    assert len(created) == 1


@pytest.mark.parametrize(
    "status,match", [(200, True), (200, False), (403, False)]
)
def test_existing_qgis_release(artifact, monkeypatch, status, match):
    from dataclasses import replace
    from hashlib import sha256
    from unittest.mock import Mock

    from qgsmith.features.package.publishing import qgis
    from qgsmith.features.package.publishing.plan import Target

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
    notes = "20% faster, literal %%\nSee https://example.org/release%20notes"
    return Artifact(Path("plugin.zip"), "plugin", "1.0", "abc", notes, False)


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
    from dataclasses import replace
    from hashlib import sha256

    from qgsmith.features.package.publishing import forge
    from qgsmith.features.package.publishing.plan import Target

    calls = []
    repo = "org/project" if cli == "gh" else "gitlab.com/org/project"
    target = Target("test", provider, repo, "v1", "Title")
    data = b"PK\x03\x04example"
    artifact = replace(artifact, digest=sha256(data).hexdigest())
    url = f"https://{repo}/uploads/{'a' * 32}/plugin.zip"
    assets = [{"name": "plugin.zip", "url": url, "id": 1}]
    monkeypatch.setattr(forge, "_bytes", lambda command: data)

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
    assert calls[2][calls[2].index("--notes") + 1] == artifact.notes
    monkeypatch.setattr(forge, "_run", lambda command, **kw: run(command))
    assert forge.prepare_forge(target, artifact, replace=True) is None
    conflict = replace(artifact, digest="different")
    with pytest.raises(RuntimeError, match="conflicting"):
        forge.prepare_forge(target, conflict)


@pytest.mark.parametrize("github", [True, False])
@pytest.mark.parametrize("bad_upload", [True, False])
def test_staged_replacement(
    tmp_path, monkeypatch, artifact, github, bad_upload
):
    import json
    from dataclasses import replace
    from hashlib import sha256

    from qgsmith.features.package.publishing import forge
    from qgsmith.features.package.publishing.plan import Target

    provider = "github" if github else "gitlab"
    repo = "org/repo" if github else "gitlab.com/org/repo"
    target = Target("test", provider, repo, "v1", "Title")
    path = tmp_path / "plugin.zip"
    payload = b"PK\x03\x04new"
    path.write_bytes(payload)
    artifact = replace(artifact, path=path, digest=sha256(payload).hexdigest())
    old_url = f"https://{repo}/uploads/{'a' * 32}/plugin.zip"
    assets = [{"name": path.name, "id": 1, "url": old_url}]
    changes = []

    def run(command, **kwargs):
        if command[1:3] == ["release", "upload"]:
            assets.append({"name": Path(command[4]).name, "id": 2})
        elif "--form" in command:
            return json.dumps({"url": f"/uploads/{'b' * 32}/plugin.zip"})
        elif "-X" in command:
            method = command[command.index("-X") + 1]
            changes.append(method)
            if method == "DELETE":
                assets.pop(0)
            else:
                key, value = command[-1].split("=", 1)
                assets[int(command[4].split("/")[-1]) - 1][key] = value
        elif "releases/" in command[-1]:
            return json.dumps(
                {
                    "tag_name": "v1",
                    "assets": assets if github else {"links": assets},
                }
            )
        return "ref"

    def download(command):
        if bad_upload or "/assets/1" in command[4] or "a" * 32 in command[4]:
            return b"PK\x03\x04old"
        return payload

    monkeypatch.setattr(forge.shutil, "which", lambda cmd: cmd)
    monkeypatch.setattr(forge, "_run", run)
    monkeypatch.setattr(forge, "_bytes", download)
    swap = forge.prepare_forge(target, artifact, replace=True)
    assert not changes and len(assets) == 1
    if bad_upload:
        with pytest.raises(RuntimeError):
            swap()
        assert not changes
    else:
        swap()
        assert changes == (["PATCH", "PATCH", "DELETE"] if github else ["PUT"])


def test_repka(monkeypatch, artifact):
    from dataclasses import replace
    from hashlib import sha256
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from qgsmith.features.package.publishing.plan import Target
    from qgsmith.features.package.publishing.repka import prepare_repka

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
    data = b"PK\x03\x04example"
    artifact = replace(artifact, digest=sha256(data).hexdigest())
    client.assets.download.return_value = data
    create.return_value.assets = [SimpleNamespace(name="plugin.zip", id=1)]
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
    assert create.call_args.args[2].description == artifact.notes
    assert create.call_args.args[1] == [artifact.path]
    old = SimpleNamespace(
        id=12, name="1.0", tags=["1.0"], assets=create.return_value.assets
    )
    client.releases.list.return_value = [old]
    client.releases.get.return_value = old
    assert prepare_repka(target, artifact) is None
    updated = b"PK\x03\x04new"
    artifact = replace(artifact, digest=sha256(updated).hexdigest())
    with pytest.raises(RuntimeError, match="conflicting"):
        prepare_repka(target, artifact)
    swap = prepare_repka(target, artifact, replace=True)
    client.assets.upload.assert_not_called()
    client.releases.update.return_value.assets = [
        SimpleNamespace(name="plugin.zip", id=2)
    ]
    client.assets.download.return_value = updated
    swap()
    assert client.releases.update.call_args.args[0] == 12


@pytest.mark.parametrize("final", [200, 404])
def test_qgis_submission(tmp_path, artifact, monkeypatch, final):
    from dataclasses import replace
    from hashlib import sha256
    from unittest.mock import Mock

    from qgsmith.features.package.publishing import qgis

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


@pytest.mark.parametrize(
    ("version", "experimental"), [("1.0", True), ("1.0rc1", False)]
)
def test_qgis_submission_uses_packaged_experimental_flag(
    tmp_path, monkeypatch, version, experimental
):
    from unittest.mock import Mock

    from qgsmith.features.package.packager import PluginPackager
    from qgsmith.features.package.publishing import qgis
    from qgsmith.features.package.validation.check import check

    pytest.importorskip("bandit")
    pytest.importorskip("detect_secrets")
    project = _project(tmp_path)
    project.project_settings["version"] = version
    project.qgsmith_settings["experimental"] = experimental
    (project.source_root / "plugin.py").write_text("value = 1\n")
    archive = PluginPackager(project).pack()
    artifact = check(project, archive)
    assert artifact.experimental is experimental

    request = Mock(side_effect=[200, 404, 302, 200])
    monkeypatch.setattr(qgis, "_request", request)
    monkeypatch.setenv("QGIS_PLUGIN_TOKEN", "test")
    upload = qgis.prepare_qgis(artifact)
    assert upload is not None
    upload()
    body = request.call_args_list[2].args[1]
    field = b'name="experimental"'
    if experimental:
        assert field + b"\r\n\r\ntrue\r\n" in body
    else:
        assert field not in body


def test_offline_cli(tmp_path, monkeypatch):
    pytest.importorskip("bandit")
    from typer.testing import CliRunner

    from qgsmith.cli.app import app
    from qgsmith.features.package.packager import PluginPackager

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
    assert runner.invoke(app, ["package", "publish"]).exit_code == 2
    for action in (["check"], ["publish", "--dry-run", "--all"]):
        result = runner.invoke(app, ["package", *action, str(path)])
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


@pytest.mark.parametrize(
    "change",
    ["remove", "replace", "remove_snapshot", "interrupt", "interrupt_json"],
)
def test_cli_partial_publication_keeps_verified_archive(
    tmp_path, monkeypatch, change
):
    pytest.importorskip("bandit")
    pytest.importorskip("detect_secrets")
    from typer.testing import CliRunner

    from qgsmith.cli.app import app
    from qgsmith.features.package.packager import PluginPackager

    project = _project(tmp_path)
    (project.source_root / "plugin.py").write_text("value = 1")
    path = PluginPackager(project).pack()
    original = path.read_bytes()
    with (project.root / "pyproject.toml").open("a") as config:
        for name in ("one", "two", "three"):
            config.write(
                f'\n[tool.qgsmith.publish.{name}]\nprovider="github"\nrepository="owner/{name}"\n'
            )
    calls = []

    def prepare(target, artifact, **kwargs):
        def upload():
            calls.append(target.name)
            assert artifact.path.read_bytes() == original
            if target.name == "two":
                if change == "remove":
                    path.unlink()
                elif change == "remove_snapshot":
                    artifact.path.unlink()
                else:
                    path.write_bytes(b"not the checked archive")
                if change.startswith("interrupt"):
                    raise KeyboardInterrupt
                raise RuntimeError("network failure")

        return upload

    monkeypatch.chdir(project.root)
    monkeypatch.setattr("qgsmith.cli.commands.package.prepare_target", prepare)
    args = ["package", "publish", "--all", "-y", str(path)]
    if change == "interrupt_json":
        args.append("--json")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 3, (result.output, result.exception)
    if change == "interrupt_json":
        import json

        data = json.loads(result.stdout)["data"]
        assert data["status"] == ["Published to one", "Not attempted: three"]
        assert data["unconfirmed"] == "two" and data["notAttempted"] == [
            "three"
        ]
        assert Path(data["verifiedZip"]).read_bytes() == original
    else:
        assert "Published to one" in result.stdout
        assert "Not attempted: three" in result.stdout
    assert "two: publication not confirmed" in result.stderr
    from hashlib import sha256

    retained = Path(result.stderr.split("Verified ZIP: ")[1].splitlines()[0])
    assert retained != path and retained.read_bytes() == original
    assert sha256(original).hexdigest() in result.stderr
    assert calls == ["one", "two"]


def test_interrupt_before_any_upload_completed_keeps_failure_code(
    tmp_path, artifact
):
    project = _project(tmp_path)
    project.qgsmith_settings["publish"] = {
        name: {"provider": "github", "repository": f"owner/{name}"}
        for name in ("one", "two")
    }
    reports = []

    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(
        RuntimeError, match="one: publication not confirmed"
    ) as error:
        publish(
            plan(project, artifact, [], True),
            artifact,
            lambda *args: interrupt,
            reports.append,
        )
    from qgsmith.features.package.publishing.service import PartialPublication

    assert not isinstance(error.value, PartialPublication)
    assert "Not attempted: two" in reports


def test_publish_plan_is_on_prompt_stream_when_stdout_is_piped(
    tmp_path, monkeypatch
):
    pytest.importorskip("bandit")
    pytest.importorskip("detect_secrets")
    from typer.testing import CliRunner

    from qgsmith.cli.app import app
    from qgsmith.cli.commands import package
    from qgsmith.features.package.packager import PluginPackager

    project = _project(tmp_path)
    (project.source_root / "plugin.py").write_text("value = 1")
    path = PluginPackager(project).pack()
    with (project.root / "pyproject.toml").open("a") as config:
        config.write(
            '\n[tool.qgsmith.publish.demo]\nprovider="github"\n'
            'repository="owner/demo"\n'
        )
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(
        package.Output, "can_prompt", lambda self, no_input: not no_input
    )
    monkeypatch.setattr(
        package,
        "prepare_target",
        lambda *args, **kwargs: pytest.fail("cancelled"),
    )
    run = CliRunner().invoke(
        app, ["package", "publish", "--all", str(path)], input="n\n"
    )
    assert run.exit_code == 1, run.output
    assert "SHA-256:" in run.stderr and "owner/demo" in run.stderr
    assert run.stderr.index("owner/demo") < run.stderr.index(
        "Publish this ZIP?"
    )
    assert "owner/demo" not in run.stdout
