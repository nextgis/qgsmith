# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.profile.probe import ProfileKind, QgisProfileProbe
from qgsmith.features.profile.resolver import ProfileCatalog
from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.processes import ProcessError, QgisProcess
from qgsmith.features.qgis.service import DiscoveryReport, QgisDiscoveryService

RUNNER = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "maps"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "maps"\n')
    user_root = tmp_path / "user data" / "profiles"
    runtime = QgisEnvironment(
        QgisCommand(tmp_path / "qgis"),
        tmp_path,
        tmp_path / "plugins",
        "4.4.1",
        QgisCommand(tmp_path / "python"),
        "3.13",
        "6.10",
        "test",
    )
    monkeypatch.setattr(
        QgisDiscoveryService,
        "discover_with_report",
        lambda self, **kwargs: DiscoveryReport((), (runtime,)),
    )
    monkeypatch.setattr(
        QgisDiscoveryService, "probe_command", lambda self, command: runtime
    )
    monkeypatch.setattr(
        "qgsmith.cli.commands.profile.list_processes", lambda: ()
    )

    def probe(self, environment):
        assert environment == runtime
        return QgisProfileProbe.parse_output(
            json.dumps(
                {
                    "root": str(user_root),
                    "profiles": [
                        {
                            "name": p.name,
                            "directory": str(p.directory),
                            "plugins_directory": str(p.plugins_directory),
                        }
                        for p in ProfileCatalog(user_root).list()
                    ],
                }
            )
        )

    monkeypatch.setattr(QgisProfileProbe, "probe", probe)
    return project, user_root


def test_profile_commands_share_scope_and_save_only_on_use(workspace):
    project, user_root = workspace
    prefix = ["--project", str(project)]
    cache = ConfigurationCache(project)
    user_profile = user_root / "Work space"
    isolated_profile = project / ".qgsmith/profiles/Work space"
    user = RUNNER.invoke(app, ["profile", "create", "Work space", "--json"])
    assert user.exit_code == 0, user.output
    assert user.stderr == "" and user_profile.is_dir()
    isolated = RUNNER.invoke(
        app, [*prefix, "profile", "create", "Work space", "--isolated"]
    )
    assert isolated.exit_code == 0 and isolated_profile.is_dir()
    assert not cache.exists()

    listed = RUNNER.invoke(app, [*prefix, "profile", "list", "--json"])
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.stdout) == {
        "schemaVersion": 1,
        "data": [
            {"name": "Work space", "type": "user", "path": str(user_profile)},
            {
                "name": "Work space",
                "type": "isolated",
                "path": str(isolated_profile),
            },
        ],
        "warnings": [],
    }
    ambiguous = RUNNER.invoke(app, [*prefix, "profile", "use", "Work space"])
    assert (
        ambiguous.exit_code == 1 and "--user or --isolated" in ambiguous.stderr
    )
    assert not cache.exists()

    selected = RUNNER.invoke(
        app, [*prefix, "profile", "use", "Work space", "--isolated"]
    )
    assert selected.exit_code == 0, selected.output
    target = cache.read().active_target
    assert target.profile_kind is ProfileKind.ISOLATED
    assert target.profiles_root == isolated_profile.parent
    assert target.plugins_dir == isolated_profile / "python/plugins"
    original_config = cache.path.read_bytes()
    for options, scope, path in (
        ([], "isolated", isolated_profile),
        (["Work space", "--isolated"], "isolated", isolated_profile),
        (["Work space", "--user"], "user", user_profile),
    ):
        info = RUNNER.invoke(
            app, [*prefix, "profile", "info", *options, "--json"]
        )
        assert info.exit_code == 0, info.output
        assert json.loads(info.stdout)["data"] == {
            "name": "Work space",
            "path": str(path),
            "type": scope,
        }
    assert cache.path.read_bytes() == original_config


def test_info_uses_saved_isolated_profile_with_explicit_runtime(
    workspace, monkeypatch
):
    project, user_root = workspace
    profile = ProfileCatalog(user_root, project).create(
        "work", ProfileKind.ISOLATED
    )
    command = ["--project", str(project), "profile"]
    selected = RUNNER.invoke(app, [*command, "use", "work", "--isolated"])
    assert selected.exit_code == 0, selected.output
    config = ConfigurationCache(project).path
    before = config.read_bytes()

    def forbid_probe(*args):
        pytest.fail("a saved isolated profile does not use the user root")

    monkeypatch.setattr(QgisProfileProbe, "probe", forbid_probe)
    result = RUNNER.invoke(
        app, [*command, "info", "--qgis", "4.4.1", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["path"] == str(profile.directory)
    assert config.read_bytes() == before


def test_setup_resolves_existing_profiles_with_type(workspace, monkeypatch):
    project, user_root = workspace
    command = ["--project", str(project), "project", "setup", "--no-vscode"]
    cache = ConfigurationCache(project)
    isolated_root = project / ".qgsmith/profiles"
    (isolated_root / "default").mkdir(parents=True)
    (user_root / "work").mkdir(parents=True)

    missing = RUNNER.invoke(app, [*command, "--no-input"])
    assert (
        missing.exit_code == 1 and "No default QGIS profile" in missing.stderr
    )
    assert not cache.exists() and not (user_root / "default").exists()

    (user_root / "default").mkdir()
    (isolated_root / "work").mkdir()
    ambiguous = RUNNER.invoke(app, [*command, "-p", "work", "--no-input"])
    assert (
        ambiguous.exit_code == 1 and "--user or --isolated" in ambiguous.stderr
    )
    assert not cache.exists()

    def forbid_probe(*args):
        pytest.fail("isolated setup must not read the user's profile root")

    with monkeypatch.context() as patch:
        patch.setattr(QgisProfileProbe, "probe", forbid_probe)
        for args in (["--isolated", "-p", "work"], []):
            selected = RUNNER.invoke(app, [*command, *args, "--no-input"])
            assert selected.exit_code == 0, selected.output
            target = cache.read().active_target
            assert target.profile_kind is ProfileKind.ISOLATED
            assert target.profile_dir == isolated_root / "work"

    selected = RUNNER.invoke(app, [*command, "--user", "--no-input"])
    assert selected.exit_code == 0, selected.output
    assert cache.read().active_target.profile_dir == user_root / "default"


def test_setup_prompts_with_default_highlighted(workspace, monkeypatch):
    project, user_root = workspace
    (user_root / "alpha").mkdir(parents=True)
    (user_root / "default").mkdir()
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    result = RUNNER.invoke(
        app,
        ["--project", str(project), "project", "setup", "--no-vscode"],
        input="\n",
    )
    assert result.exit_code == 0, result.output
    assert "Select a QGIS profile" in result.stderr
    assert "(default)" in result.stderr
    assert (
        ConfigurationCache(project).read().active_target.profile == "default"
    )


def test_clean_all_leaves_both_profile_types(workspace):
    project, user_root = workspace
    catalog = ProfileCatalog(user_root, project)
    user = catalog.create("work")
    isolated = catalog.create("work", ProfileKind.ISOLATED)
    for profile in (user, isolated):
        (profile.directory / "settings.ini").write_text("plugins=enabled\n")
    prefix = ["--project", str(project)]
    selected = RUNNER.invoke(
        app, [*prefix, "profile", "use", "work", "--user"]
    )
    assert selected.exit_code == 0, selected.output
    cleaned = RUNNER.invoke(app, [*prefix, "project", "clean", "--all"])
    assert cleaned.exit_code == 0, cleaned.output
    for profile in (user, isolated):
        assert (
            profile.directory / "settings.ini"
        ).read_text() == "plugins=enabled\n"


def test_remove_previews_prompts_and_preserves_ambiguous_profiles(
    workspace, monkeypatch
):
    project, user_root = workspace
    user = ProfileCatalog(user_root, project).create("work")
    isolated = ProfileCatalog(user_root, project).create(
        "work", ProfileKind.ISOLATED
    )
    for profile in (user, isolated):
        (profile.directory / "settings.ini").write_text("plugins=enabled\n")
    command = ["--project", str(project), "profile", "remove", "work"]
    ambiguous = RUNNER.invoke(app, [*command, "--yes"])
    assert (
        ambiguous.exit_code == 1 and "--user or --isolated" in ambiguous.stderr
    )
    scope = [*command, "--isolated"]
    preview = RUNNER.invoke(app, [*scope, "--dry-run", "--json"])
    assert (
        preview.exit_code == 0
        and not json.loads(preview.stdout)["data"]["removed"]
    )
    missing_confirmation = RUNNER.invoke(app, [*scope, "--no-input"])
    assert (
        missing_confirmation.exit_code == 2
        and "--yes" in missing_confirmation.stderr
    )
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    cancelled = RUNNER.invoke(app, scope, input="\n")
    assert cancelled.exit_code == 1 and "cancelled" in cancelled.stderr
    assert (
        str(isolated.directory) in cancelled.stderr
        and "[y/N]" in cancelled.stderr
    )
    assert (isolated.directory / "settings.ini").is_file()
    deleted = RUNNER.invoke(app, [*scope, "--yes", "--json"])
    assert deleted.exit_code == 0, deleted.output
    assert json.loads(deleted.stdout)["data"]["removed"] is True
    assert not isolated.directory.exists()
    assert (user.directory / "settings.ini").is_file()


def test_remove_rejects_profile_selected_in_project_and_requires_name(
    workspace,
):
    project, user_root = workspace
    catalog = ProfileCatalog(user_root, project)
    profile = catalog.create("work", ProfileKind.ISOLATED)
    catalog.create("work", ProfileKind.USER)
    prefix = ["--project", str(project), "profile"]
    used = RUNNER.invoke(app, [*prefix, "use", "work", "--isolated"])
    assert used.exit_code == 0, used.output
    missing = RUNNER.invoke(app, [*prefix, "remove", "--yes"])
    assert (
        missing.exit_code == 2
        and "Usage: qgsmith profile remove NAME" in missing.stderr
    )
    result = RUNNER.invoke(
        app, [*prefix, "remove", "work", "--isolated", "--yes"]
    )
    assert result.exit_code == 1 and "profile use" in result.stderr
    assert profile.directory.is_dir()


@pytest.mark.parametrize("failure", [PermissionError, KeyboardInterrupt])
def test_remove_reports_partial_failure_after_recursive_delete_starts(
    workspace, monkeypatch, failure
):
    project, user_root = workspace
    profile = ProfileCatalog(user_root, project).create(
        "work", ProfileKind.ISOLATED
    )
    removed = profile.directory / "old.ini"
    removed.touch()
    (profile.directory / "keep.ini").touch()

    def fail_after_one_file(name, *, dir_fd):
        os.unlink(f"{name}/old.ini", dir_fd=dir_fd)
        raise failure("Cannot delete remaining file")

    fail_after_one_file.avoids_symlink_attacks = True
    with monkeypatch.context() as patch:
        patch.setattr(
            "qgsmith.features.profile.resolver.shutil.rmtree",
            fail_after_one_file,
        )
        result = RUNNER.invoke(
            app,
            [
                "--project",
                str(project),
                "profile",
                "remove",
                "work",
                "--isolated",
                "--yes",
                "--json",
            ],
        )
    assert result.exit_code == 3, result.output
    assert "Inspect the profile directory" in result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["removed"] is False
    remaining = Path(data["remainingPath"])
    assert remaining.is_dir() and not (remaining / removed.name).exists()
    assert (remaining / "keep.ini").is_file()
    assert not profile.directory.exists()


@pytest.mark.parametrize("state", ["default", None, "error", "started"])
def test_remove_refuses_running_or_unverified_profile_outside_project(
    workspace, monkeypatch, state
):
    _, user_root = workspace
    profile = ProfileCatalog(user_root).create("default")
    (profile.directory / "keep.ini").touch()
    checks = []

    def processes():
        checks.append(True)
        if state == "error":
            raise ProcessError("Inventory incomplete")
        if state == "started" and len(checks) == 1:
            return ()
        return (
            QgisProcess(
                123, profile="default" if state == "started" else state
            ),
        )

    monkeypatch.setattr(
        "qgsmith.cli.commands.profile.list_processes", processes
    )
    result = RUNNER.invoke(
        app, ["profile", "remove", "default", "--user", "--yes"]
    )
    assert result.exit_code == 1 and (
        "PID 123" in result.stderr or "Inventory incomplete" in result.stderr
    )
    assert len(checks) == (2 if state == "started" else 1)
    assert (profile.directory / "keep.ini").is_file()


@pytest.mark.parametrize("entry", [".qgsmith", ".qgsmith/configure.json"])
def test_profile_use_refuses_redirected_configuration(
    workspace, tmp_path, entry
):
    project, user_root = workspace
    ProfileCatalog(user_root).create("work")
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "configure.json"
    marker.write_text("external settings")
    link = project / entry
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(outside if entry == ".qgsmith" else marker)
    result = RUNNER.invoke(
        app, ["--project", str(project), "profile", "use", "work", "--user"]
    )
    assert result.exit_code == 1 and "symbolic link" in result.stderr
    assert marker.read_text() == "external settings" and link.is_symlink()


def test_create_rejects_profile_path_before_scaffolding(workspace):
    project, _ = workspace
    result = RUNNER.invoke(
        app,
        [
            "project",
            "create",
            "new",
            "--setup",
            "--profile",
            "../other",
            "--no-input",
        ],
    )
    assert result.exit_code == 2 and "--profile" in result.stderr
    assert not (project.parent / "new").exists()


def test_setup_rechecks_interactive_profile_mount(workspace, monkeypatch):
    project, user_root = workspace
    profile = ProfileCatalog(user_root, project).create(
        "work", ProfileKind.ISOLATED
    )
    mounts = set()

    def select(*args, **kwargs):
        mounts.add(profile.directory)
        return 0

    monkeypatch.setattr("qgsmith.cli.commands.project.choose", select)
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt", lambda self, no_input: True
    )
    monkeypatch.setattr(
        "qgsmith.features.profile.resolver._linux_mount_points", lambda: mounts
    )
    result = RUNNER.invoke(
        app,
        [
            "--project",
            str(project),
            "project",
            "setup",
            "--isolated",
            "--no-vscode",
        ],
    )
    assert result.exit_code == 1 and "mount point" in result.stderr
    assert not ConfigurationCache(project).exists()


def test_isolated_commands_without_qgis_and_invalid_flags(
    workspace, monkeypatch
):
    project, user_root = workspace
    monkeypatch.setattr(
        QgisDiscoveryService,
        "discover_with_report",
        lambda self, **kwargs: DiscoveryReport((), ()),
    )
    prefix = ["--project", str(project), "profile"]
    wrong = RUNNER.invoke(app, [*prefix, "create", "../other", "--isolated"])
    assert wrong.exit_code == 2 and not (project / ".qgsmith").exists()
    wrong = RUNNER.invoke(
        app, [*prefix, "create", "work", "--isolated", "--user"]
    )
    assert wrong.exit_code == 2 and not user_root.exists()
    isolated = RUNNER.invoke(app, [*prefix, "create", "work", "--isolated"])
    assert isolated.exit_code == 0, isolated.output
    listed = RUNNER.invoke(app, [*prefix, "list", "--json"])
    assert listed.exit_code == 0, listed.output
    envelope = json.loads(listed.stdout)
    assert [item["name"] for item in envelope["data"]] == ["work"]
    assert "user profiles are unavailable" in envelope["warnings"][0]
