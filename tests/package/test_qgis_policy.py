# SPDX-License-Identifier: GPL-2.0-or-later

from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from test_pack import _project
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.package.publishing import service, source
from qgsmith.features.package.publishing.policy import (
    CHECKLIST,
    inspect_archive,
)
from qgsmith.features.package.validation.check import Artifact


def test_resource_index_does_not_hide_changed_code():
    original = "qt_resource_struct = b'index'\nregister()"
    changed = original.replace("index", "new")
    assert source._resource_code(original) == source._resource_code(changed)
    assert source._resource_code(original) != source._resource_code(
        changed + "\nextra()"
    )


@pytest.fixture
def candidate(tmp_path):
    project = _project(tmp_path)
    project.project_settings["urls"] = {
        "Homepage": "https://example.org/help",
        "Repository": "https://example.org/project",
        "Issues": "https://example.org/project/issues",
    }
    project.qgsmith_settings["changelog"] = "0.1.0: initial release"
    (project.source_root / "plugin.py").write_text("value = 1")
    path = PluginPackager(project).pack()
    return project, Artifact(
        path, project.name, "0.1.0", "abc", "initial", False
    )


@pytest.mark.parametrize("missing", CHECKLIST)
def test_each_confirmation_blocks_upload(candidate, missing, monkeypatch):
    project, artifact = candidate
    provider = Mock()
    monkeypatch.setattr(service, "verify_public", lambda *args: "abcdef")
    monkeypatch.setattr(service, "prepare_qgis", provider)
    with pytest.raises(RuntimeError, match=missing):
        service.prepare_submission(
            project, artifact, print, lambda key, text: key != missing
        )
    provider.assert_not_called()


@pytest.mark.parametrize(
    "name", ["lib.so", "__pycache__/x.pyc", ".git/config"]
)
def test_forbidden_files(candidate, name):
    project, artifact = candidate
    with ZipFile(artifact.path, "a") as archive:
        archive.writestr(f"{project.name}/{name}", b"x")
    with pytest.raises(ValueError):
        inspect_archive(artifact)


def test_public_source_must_match(candidate, monkeypatch):
    project, artifact = candidate
    review = inspect_archive(artifact)
    tracked = "\0".join(
        p.relative_to(project.root).as_posix()
        for p in project.root.rglob("*")
        if p.is_file() and p.suffix != ".zip"
    )
    answers = {
        "ls-files": tracked,
        "rev-parse": "abc",
        "status": "",
        "ls-remote": "abc\trefs/tags/v0.1.0^{}",
    }
    monkeypatch.setattr(source, "_public_page", lambda url: url)
    monkeypatch.setattr(
        source, "_git", lambda root, cmd, *a, **k: answers[cmd]
    )
    assert source.verify_public(project, artifact, review) == "abc"
    (project.source_root / "plugin.py").write_text("value = 2")
    with pytest.raises(ValueError, match="Source mismatch"):
        source.verify_public(project, artifact, review)
    answers["ls-remote"] = "abc\trefs/tags/v0.1.01"
    with pytest.raises(ValueError, match="public HEAD"):
        source.verify_public(project, artifact, review)


def test_yes_cannot_consent(candidate, monkeypatch):
    pytest.importorskip("detect_secrets")
    project, artifact = candidate
    with (project.root / "pyproject.toml").open("a") as config:
        config.write('\n[tool.qgsmith.publish.myrepo]\nprovider="qgis"\n')
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(service, "verify_public", lambda *args: "abcdef")
    provider = Mock()
    monkeypatch.setattr(service, "prepare_qgis", provider)
    args = ["package", "publish", "--all", "--yes", str(artifact.path)]
    runner = CliRunner()
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    result = runner.invoke(app, args, input="y\n" * 5 + "n\n")
    assert result.exit_code != 0 and "contact" in result.output
    provider.assert_not_called()
    result = runner.invoke(app, args, input="y\n" * 6)
    assert result.exit_code == 0, result.exception
    provider.return_value.assert_called_once()


def test_secret_is_not_echoed(tmp_path):
    pytest.importorskip("detect_secrets")
    from qgsmith.features.package.validation.scanning import scan_secrets

    value = "synthetic-example-credential-12345"
    (tmp_path / "settings.py").write_text(f'password = "{value}"')
    with pytest.raises(RuntimeError, match="detect-secrets failed") as error:
        scan_secrets(tmp_path)
    assert value not in str(error.value)


def test_private_redirect_stops_public_check(monkeypatch):
    monkeypatch.setattr(
        source.socket,
        "getaddrinfo",
        lambda *a, **k: [(0, 0, 0, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError, match="Non-public"):
        source._public_page("https://localhost/")


def test_failed_link_stops_before_git(candidate, monkeypatch):
    project, artifact = candidate
    review = inspect_archive(artifact)
    monkeypatch.setattr(source, "_get", lambda url: (404, None))
    with pytest.raises(RuntimeError, match="homepage"):
        source.verify_public(project, artifact, review)


@pytest.mark.parametrize("unexpected", [False, True])
def test_official_link_failure_reports_only_safe_reason(
    candidate, monkeypatch, unexpected
):
    project, artifact = candidate
    with (project.root / "pyproject.toml").open("a") as config:
        config.write('\n[tool.qgsmith.publish.official]\nprovider="qgis"\n')
    monkeypatch.chdir(project.root)
    monkeypatch.setattr("tempfile.tempdir", str(project.root))
    monkeypatch.setattr(
        "qgsmith.cli.commands.package.check", lambda *args, strict: artifact
    )
    secret = "arbitrary-link-query-secret"

    def fail(url):
        if unexpected:
            raise RuntimeError(secret)
        raise source.socket.gaierror(secret)

    monkeypatch.setattr(source, "_get", fail)
    run = CliRunner().invoke(
        app,
        [
            "package",
            "check",
            "--target",
            "official",
            "--json",
            "--log-file",
            "check.log",
            str(artifact.path),
        ],
    )
    assert run.exit_code == 1 and not run.stdout
    log = (project.root / "check.log").read_text()
    assert secret not in run.output + log
    assert bool(list(project.root.glob("qgsmith-*.log"))) == unexpected
    if unexpected:
        assert "Unexpected failure" in run.stderr
    else:
        assert "homepage (DNS lookup failed)" in run.stderr
        assert "homepage (DNS lookup failed)" in log


def test_offline_review_never_contacts_repository(candidate, monkeypatch):
    project, artifact = candidate
    verify = Mock()
    monkeypatch.setattr(service, "verify_public", verify)
    service.review_qgis(project, artifact, print, online=False)
    verify.assert_not_called()
