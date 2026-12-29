# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.runtime import Output
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.project.clean import ProjectCleaner
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.qgis.models import QgisCommand
from qgsmith.infrastructure.filesystem.locking import file_lock

runner = CliRunner()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "plugin with spaces"
    result = runner.invoke(
        app,
        ["--project", str(root), "project", "create", "demo", "--no-setup"],
    )
    assert result.exit_code == 0, result.output
    return ProjectLocator().at(root)


def clean(project, *options, **kwargs):
    return runner.invoke(
        app,
        ["--project", str(project.root), "project", "clean", *options],
        **kwargs,
    )


def test_preview_preserves_everything_and_default_cleans_only_build(project):
    archive = PluginPackager(project).pack()
    built = project.root / "build/demo"
    foreign = built / "notes.txt"
    foreign.write_text("user notes")
    before = {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in project.root.rglob("*")
        if path.is_file()
    }

    preview = clean(project, "--dry-run", "--json")

    assert preview.exit_code == 0, preview.output
    data = json.loads(preview.stdout)["data"]
    planned = {Path(item["path"]) for item in data["planned"]}
    assert built / "__init__.py" in planned
    assert archive not in planned
    assert [item["path"] for item in data["skipped"]] == [str(foreign)]
    assert {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in project.root.rglob("*")
        if path.is_file()
    } == before

    result = clean(project, "--yes", "--json")

    assert result.exit_code == 0, result.output
    assert {
        Path(item["path"])
        for item in json.loads(result.stdout)["data"]["removed"]
    } == planned
    assert all(not path.exists() for path in planned)
    assert archive.is_file()
    assert foreign.read_text() == "user notes"
    assert (project.source_root / "__init__.py").is_file()
    BuildDirectory(project).build()
    assert (built / "__init__.py").is_file()


@pytest.mark.parametrize("scope", ["--all", "--dist", "--cache"])
def test_expanded_scope_preserves_unmanaged_outputs(project, scope):
    archive = PluginPackager(project).pack()
    other_zip = archive.with_name("other.zip")
    other_zip.write_bytes(archive.read_bytes())
    cache = project.root / ".qgsmith/cache"
    cache.mkdir(parents=True)
    foreign = cache / "foreign.bin"
    foreign.write_bytes(b"not managed")
    result = clean(project, scope, "--yes")

    assert result.exit_code == 0, result.output
    assert archive.exists() == (scope == "--cache")
    assert ("No verified build cache outputs" in result.stdout) == (
        scope != "--dist"
    )
    assert foreign.read_bytes() == b"not managed"
    assert other_zip.is_file()


def test_preserves_modified_and_replaced_outputs(project):
    archive = PluginPackager(project).pack()
    archive.write_bytes(b"updated archive")
    built = project.root / "build/demo"
    modified = built / "metadata.txt"
    modified.write_text("user changes")
    replaced = built / "__init__.py"
    replacement = built / "replacement"
    replacement.write_bytes(replaced.read_bytes())
    replacement.replace(replaced)

    result = clean(project, "--all", "--yes")

    assert result.exit_code == 0, result.output
    assert result.stdout.count("differs from the ownership receipt") == 3
    assert modified.read_text() == "user changes"
    assert replaced.is_file()
    assert archive.read_bytes() == b"updated archive"


def test_preserves_symlinks_hardlinks_and_editable_targets(project, tmp_path):
    archive = PluginPackager(project).pack()
    built = project.root / "build/demo"
    target = built / "__init__.py"
    plugins = tmp_path / "simulated-profiles/default/custom-plugins"
    installation = plugins / "demo"
    installation.mkdir(parents=True)
    editable = installation / "__init__.py"
    editable.symlink_to(target)
    synthetic_profile = QgisTarget(
        "test",
        QgisCommand("/unused/qgis"),
        "default",
        plugins.parent.parent,
        plugins.parent,
        plugins,
    )
    ConfigurationCache(project.root).write(
        Configuration({"test": synthetic_profile}, "test")
    )
    hardlink = tmp_path / "archive-hardlink.zip"
    hardlink.hardlink_to(archive)
    dangling = built / "foreign-link"
    dangling.symlink_to(tmp_path / "missing")

    result = clean(project, "--all", "--yes")

    assert result.exit_code == 0, result.output
    assert "Target of a symbolic link" in result.stdout
    assert target.is_file() and editable.is_file()
    assert hardlink.samefile(archive)
    assert dangling.is_symlink()
    assert not (built / "metadata.txt").exists()


def test_legacy_or_pending_publication_is_not_cleaned(project):
    BuildDirectory(project).build()
    receipt = project.build_receipt(project.root / "build")
    pending = receipt.with_suffix(".pending")
    pending.mkdir()
    assert "publication is pending" in clean(project, "--yes").stdout
    pending.rmdir()
    receipt.write_text(
        json.dumps(
            {
                "version": 1,
                "project": str(project.root),
                "files": ["demo/__init__.py"],
            }
        )
    )

    result = clean(project, "--yes")

    assert result.exit_code == 0, result.output
    assert "Legacy receipt" in result.stdout
    assert (project.root / "build/demo/__init__.py").is_file()


def test_refuses_symlinked_build_and_leaves_venv_profiles_and_config(
    project, tmp_path
):
    BuildDirectory(project).build()
    relocated = tmp_path / "relocated"
    (project.root / "build").rename(relocated)
    (project.root / "build").symlink_to(relocated, target_is_directory=True)
    for subpath in (".venv/pyvenv.cfg", ".qgsmith/profiles/default/local.ini"):
        path = project.root / subpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("protected")

    result = clean(project, "--all", "--yes")

    assert result.exit_code == 0, result.output
    assert "symbolic link" in result.stdout
    assert (relocated / "demo/__init__.py").is_file()
    assert (project.root / ".venv/pyvenv.cfg").is_file()
    assert (project.root / ".qgsmith/profiles/default/local.ini").is_file()


def test_apply_revalidates_approved_files_and_reports_locked_scope(project):
    archive = PluginPackager(project).pack()
    cleaner = ProjectCleaner(project, dist=True)
    plan = cleaner.plan()
    archive.write_bytes(b"changed after preview")
    lock = project.build_receipt(project.root / "build").with_suffix(".lock")

    with file_lock(lock):
        result = cleaner.apply(plan)

    assert not result.removed
    assert {entry.scope for entry in result.failed} == {"build"}
    assert [entry.path for entry in result.skipped] == [archive]
    assert archive.read_bytes() == b"changed after preview"


def test_noninteractive_delete_requires_yes_and_interactive_can_cancel(
    project, monkeypatch
):
    BuildDirectory(project).build()
    target = project.root / "build/demo/__init__.py"
    result = clean(project, "--no-input")
    assert result.exit_code == 2 and "Specify --yes" in result.stderr

    monkeypatch.setattr(Output, "can_prompt", lambda self, no_input: True)
    result = clean(project, input="n\n")

    assert "Would remove" in result.stderr
    assert "[y/N]" in result.stderr
    assert result.exit_code == 1 and "Clean cancelled" in result.stderr
    assert target.is_file()


def test_revalidates_source_configuration_after_approval(project):
    BuildDirectory(project).build()
    cleaner = ProjectCleaner(project)
    plan = cleaner.plan()
    config = project.root / "pyproject.toml"
    config.write_text(
        config.read_text().replace('source = "."', 'source = "build/demo"')
    )
    assert (
        ProjectLocator().at(project.root).source_root
        == project.root / "build/demo"
    )

    result = cleaner.apply(plan)

    assert not result.removed
    assert all(
        item.reason == "Project configuration changed"
        for item in result.skipped
    )
    assert all(entry.path.is_file() for entry in plan.files)


def test_cli_reports_partial_unlink_failure_and_retry(project, monkeypatch):
    archive = PluginPackager(project).pack()
    original_unlink = Path.unlink

    def unlink(path, *args, **kwargs):
        if path == archive:
            raise PermissionError("denied for test")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        result = clean(project, "--dist", "--yes", "--json")

    assert result.exit_code == 3, result.output
    data = json.loads(result.stdout)["data"]
    assert [item["path"] for item in data["failed"]] == [str(archive)]
    assert all(not Path(item["path"]).exists() for item in data["removed"])
    assert data["removed"] and archive.is_file()
    assert clean(project, "--dist", "--yes").exit_code == 0
    assert not archive.exists()


def _declare_archive_input(project, archive):
    config = project.root / "pyproject.toml"
    original = config.read_text()
    source = f"./{archive.relative_to(project.root).as_posix()}"
    config.write_text(
        original + "\n[[tool.qgsmith.build.files]]\n"
        f'source = "{source}"\ntarget = "assets/archive.zip"\n'
    )
    return config, original


def test_dist_respects_normalized_build_input(project):
    archive = PluginPackager(project).pack()
    _declare_archive_input(project, archive)

    result = clean(project, "--dist", "--yes")

    assert result.exit_code == 0, result.output
    assert archive.is_file()
    assert "Declared project input" in result.stdout


@pytest.mark.parametrize("explicit_output", [True, False])
def test_editable_install_pins_zip_after_removing_declaration_and_profile(
    project, tmp_path, explicit_output
):
    archive = PluginPackager(project).pack()
    config, original = _declare_archive_input(project, archive)
    settings_root = tmp_path / "outside" / "QGIS4"
    profile_dir = settings_root / "profiles" / "default"
    profile_dir.mkdir(parents=True)
    plugins = profile_dir / "custom-plugins"
    args = ["--project", str(project.root), "plugin", "install", "-e"]
    if explicit_output:
        args.extend(["--output", str(plugins)])
    else:
        target = QgisTarget(
            "test",
            QgisCommand("/unused/qgis"),
            "default",
            settings_root,
            profile_dir,
            plugins,
        )
        ConfigurationCache(project.root).write(
            Configuration({"test": target}, "test")
        )
    install = runner.invoke(app, args)
    assert install.exit_code == 0, install.output
    link = plugins / "demo/assets/archive.zip"
    assert link.is_symlink() and link.samefile(archive)
    config.write_text(original)
    ConfigurationCache(project.root).path.unlink(missing_ok=True)

    original_walk = os.walk

    def guarded_walk(root, *args, **kwargs):
        assert not Path(root).is_relative_to(plugins.parent.parent)
        return original_walk(root, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "walk", guarded_walk)
        result = clean(project, "--all", "--yes")

    assert result.exit_code == 0, result.output
    assert link.is_symlink() and link.samefile(archive)
    assert not (project.root / "build/demo/assets/archive.zip").exists()


def test_archive_replacement_failure_preserves_previous_ownership(
    project, monkeypatch
):
    packager = PluginPackager(project)
    archive = packager.pack()
    old_bytes = archive.read_bytes()
    original_replace = Path.replace

    def replace(path, target):
        if target == archive:
            raise PermissionError("archive is in use")
        return original_replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", replace)
        with pytest.raises(PermissionError, match="archive is in use"):
            packager.pack()

    preview = clean(project, "--dist", "--dry-run", "--json")
    assert archive.read_bytes() == old_bytes
    assert preview.exit_code == 0, preview.output
    assert str(archive) in {
        entry["path"]
        for entry in json.loads(preview.stdout)["data"]["planned"]
    }


def test_package_reports_zip_when_receipt_publication_fails(
    project, monkeypatch
):
    import zipfile

    original = os.link

    def deny_receipt(source, target, *args, **kwargs):
        if Path(target).name.startswith(".qgsmith+dist-"):
            raise PermissionError("receipt publication failed")
        return original(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "link", deny_receipt)
    result = runner.invoke(
        app, ["--project", str(project.root), "package", "build", "--json"]
    )
    assert result.exit_code == 3, result.output
    archive = PluginPackager(project).archive_target()
    assert json.loads(result.stdout)["data"]["updated"] == [str(archive)]
    assert zipfile.is_zipfile(archive)
    plan = clean(project, "--dist", "--dry-run", "--json")
    assert plan.exit_code == 0, plan.output
    assert str(archive) in {
        row["path"] for row in json.loads(plan.stdout)["data"]["skipped"]
    }


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("force", [False, True])
def test_package_build_preserves_unowned_and_modified_zip(
    project, custom, force
):
    args = ["--project", str(project.root), "package", "build"]
    output = (
        project.root.parent / "external output"
        if custom
        else project.root / "dist"
    )
    if custom:
        args += ["-o", str(output)]
    if force:
        args.append("--force")
    output.mkdir()
    archive = output / PluginPackager(project).archive_target().name
    archive.write_bytes(b"foreign archive")
    result = runner.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert archive.read_bytes() == b"foreign archive"
    archive.unlink()
    for _ in range(2):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    archive.write_bytes(b"edited archive")
    result = runner.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert archive.read_bytes() == b"edited archive"
    if custom:
        assert list(output.iterdir()) == [archive]


def test_check_and_publish_use_private_zip_when_dist_is_unmanaged(project):
    pytest.importorskip("bandit")
    archive = PluginPackager(project).archive_target()
    archive.parent.mkdir()
    archive.write_bytes(b"foreign archive")
    config = project.root / "pyproject.toml"
    with config.open("a", encoding="utf-8") as handle:
        handle.write(
            '\n[tool.qgsmith.publish.test]\nprovider="github"\n'
            'repository="owner/project"\n'
        )
    for action in (["check"], ["publish", "--all", "--dry-run"]):
        result = runner.invoke(
            app, ["--project", str(project.root), "package", *action]
        )
        assert result.exit_code == 0, result.output
    assert archive.read_bytes() == b"foreign archive"
    assert list(archive.parent.iterdir()) == [archive]
    assert not (project.root / ".qgsmith/archives").exists()


def test_normal_build_has_no_verified_cache(project):
    BuildDirectory(project).build()
    cache = project.root / ".qgsmith/cache"

    result = clean(project, "--cache", "--dry-run", "--json")

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    assert {item["scope"] for item in data["planned"]} == {"build"}
    assert any(
        item["scope"] == "cache" and "No verified" in item["reason"]
        for item in data["skipped"]
    )
    assert not cache.exists()

    applied = clean(project, "--cache", "--yes")
    assert applied.exit_code == 0, applied.output
    assert "No verified build cache outputs" in applied.stdout
    assert not cache.exists()


@pytest.mark.parametrize("invalid_state", ["invalid JSON", "symlink"])
def test_invalid_editable_state_blocks_install_and_clean(
    project, tmp_path, invalid_state
):
    archive = PluginPackager(project).pack()
    state = project.root / ".qgsmith/editable-targets.json"
    state.parent.mkdir(exist_ok=True)
    if invalid_state == "symlink":
        elsewhere = tmp_path / "foreign.json"
        elsewhere.write_text('{"version": 1, "targets": []}')
        state.symlink_to(elsewhere)
    else:
        state.write_text(invalid_state)
    plugins = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "--project",
            str(project.root),
            "plugin",
            "install",
            "-e",
            "-o",
            str(plugins),
        ],
    )

    assert result.exit_code == 1, result.output
    assert not (plugins / "demo").exists()
    removal = clean(project, "--all", "--yes")
    assert removal.exit_code == 1, removal.output
    assert archive.is_file()
    assert (project.root / "build/demo/__init__.py").is_file()


def test_install_refuses_to_publish_if_clean_removed_its_target(
    project, tmp_path, monkeypatch
):
    archive = PluginPackager(project).pack()
    config, original = _declare_archive_input(project, archive)
    original_build = BuildDirectory.build

    def build_then_clean(directory, **kwargs):
        build = original_build(directory, **kwargs)
        config.write_text(original)
        result = clean(project, "--dist", "--yes")
        assert result.exit_code == 0, result.output
        assert not archive.exists()
        return build

    monkeypatch.setattr(BuildDirectory, "build", build_then_clean)
    plugins = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "--project",
            str(project.root),
            "plugin",
            "install",
            "-e",
            "-o",
            str(plugins),
        ],
    )

    assert result.exit_code == 1, result.output
    assert str(archive) in result.stderr
    assert not (plugins / "demo").exists()
