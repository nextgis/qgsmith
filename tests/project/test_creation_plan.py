# SPDX-License-Identifier: GPL-2.0-or-later

import os
import subprocess
from pathlib import Path

import pytest

from qgsmith.features.project.creation.initializer import (
    CreateOptions,
    InitError,
    ProjectInitializer,
)
from qgsmith.infrastructure.filesystem import text


@pytest.mark.skipif(os.name == "nt", reason="Windows uses native handles")
def test_scaffold_requires_confined_write_support(tmp_path, monkeypatch):
    root = tmp_path / "project"
    monkeypatch.setattr(text, "_SUPPORTS_CONFINED_WRITES", False)

    with pytest.raises(OSError, match="Safe scaffold writes are unavailable"):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert not root.exists()


@pytest.mark.parametrize("conflict", ["src", "src/maps", "pyproject.toml"])
@pytest.mark.skipif(
    os.name == "nt", reason="Windows junction test needs no privileges"
)
def test_scaffold_cannot_follow_links(tmp_path, conflict):
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    path = root / conflict
    path.parent.mkdir(parents=True)
    path.symlink_to(outside / "missing", target_is_directory=True)

    with pytest.raises(InitError, match="unsafe scaffold"):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert path.is_symlink()
    assert not list(outside.iterdir())
    assert not (root / "README.md").exists()


@pytest.mark.skipif(
    os.name == "nt", reason="Windows junction test needs no privileges"
)
def test_destination_cannot_cross_a_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside, target_is_directory=True)

    with pytest.raises(InitError, match="unsafe scaffold directory"):
        ProjectInitializer().initialize(alias / "maps", CreateOptions("maps"))

    assert not list(outside.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
def test_source_swapped_after_verification_cannot_redirect_scaffold(
    tmp_path, monkeypatch
):
    root = tmp_path / "project"
    source = root / "src"
    source.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    initializer = ProjectInitializer()
    verify = initializer._verify
    verifications = 0

    def swap_after_verify(plan):
        nonlocal verifications
        verify(plan)
        verifications += 1
        if verifications == 3:
            source.rename(root / "original-src")
            source.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(initializer, "_verify", swap_after_verify)
    with pytest.raises((InitError, OSError, ValueError)):
        initializer.initialize(root, CreateOptions("maps"))

    assert verifications == 3
    assert not list(outside.iterdir())
    assert not (root / "pyproject.toml").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
@pytest.mark.parametrize("phase", ["prepare", "publish"])
def test_source_swapped_during_write_cannot_redirect_rollback_or_cleanup(
    tmp_path, monkeypatch, phase
):
    root = tmp_path / "project"
    source = root / "src"
    moved = root / "original-src"
    target = source / "maps/plugin.py"
    target.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside_target = outside / "maps/plugin.py"
    outside_target.parent.mkdir(parents=True)
    outside_target.write_text("outside", encoding="utf-8")
    temporary = text._temporary
    link = os.link

    def swap():
        source.rename(moved)
        source.symlink_to(outside, target_is_directory=True)

    def swap_on_prepare(directory, cleanup):
        if not source.is_symlink():
            swap()
        return temporary(directory, cleanup)

    def swap_on_publish(src, dst, **kwargs):
        if Path(dst).name == "plugin.py" and not source.is_symlink():
            swap()
        link(src, dst, **kwargs)

    if phase == "prepare":
        monkeypatch.setattr(text, "_temporary", swap_on_prepare)
    else:
        monkeypatch.setattr(os, "link", swap_on_publish)
    with pytest.raises(OSError, match="Scaffold directory changed"):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert outside_target.read_text(encoding="utf-8") == "outside"
    assert list(outside.rglob("*.py")) == [outside_target]
    assert not list(outside.rglob(".qgsmith-*"))
    assert not list((moved / "maps").iterdir())
    assert not list(root.rglob(".qgsmith-*"))
    assert not (root / "pyproject.toml").exists()


def test_stale_plan_refuses_new_conflicts(tmp_path):
    root = tmp_path / "maps"
    root.mkdir()
    target = root / "README.md"
    initializer = ProjectInitializer()
    plan = initializer.plan(root, CreateOptions("maps"))
    target.write_text("new", encoding="utf-8")

    with pytest.raises(InitError, match="README.md: already exists"):
        initializer.write(plan)

    assert list(root.iterdir()) == [target]
    assert target.read_text(encoding="utf-8") == "new"


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
def test_posix_late_conflict_does_not_replace_existing_files(
    tmp_path, monkeypatch
):
    root = tmp_path / "maps"
    root.mkdir()
    target = root / "README.md"
    link = os.link

    def create_competing_readme(source, destination, **kwargs):
        if Path(destination).name == "README.md":
            target.write_text("old contents", encoding="utf-8")
        link(source, destination, **kwargs)

    monkeypatch.setattr(os, "link", create_competing_readme)
    with pytest.raises(FileExistsError):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert target.read_text(encoding="utf-8") == "old contents"
    assert sorted(path for path in root.rglob("*") if path.is_file()) == [
        target
    ]
    assert not (root / ".qgsmith-create.lock").exists()


def test_scaffold_preserves_unrelated_files(tmp_path: Path):
    root = tmp_path / "maps"
    root.mkdir()
    target = root / "README.md"
    unrelated = root / "notes.md"
    unrelated.write_text("keep", encoding="utf-8")

    ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert target.read_text(encoding="utf-8").startswith("# maps\n")
    assert unrelated.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
@pytest.mark.parametrize("after_verify", [False, True])
def test_windows_rejects_junction_without_writing_through_it(
    tmp_path, monkeypatch, after_verify
):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    initializer = ProjectInitializer()
    verify = initializer._verify
    calls = 0

    def create_junction():
        subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(root / "src"), str(outside)],
            check=True,
            capture_output=True,
            timeout=30,
        )

    def verify_then_redirect(plan):
        nonlocal calls
        verify(plan)
        calls += 1
        if calls == 3:
            create_junction()

    if after_verify:
        monkeypatch.setattr(initializer, "_verify", verify_then_redirect)
    else:
        create_junction()
    with pytest.raises((InitError, OSError)):
        initializer.initialize(root, CreateOptions("maps"))

    assert not list(outside.iterdir())
    assert not (root / "pyproject.toml").exists()
    assert not (root / ".qgsmith-create.lock").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows file handles")
def test_windows_rolls_back_created_files_after_late_conflict(
    tmp_path, monkeypatch
):
    root = tmp_path / "project"
    target = root / "README.md"
    create_file = text._WindowsFileApi.create_file

    def introduce_conflict(self, path, *args, **kwargs):
        if path == target:
            target.write_text("competing writer", encoding="utf-8")
        return create_file(self, path, *args, **kwargs)

    monkeypatch.setattr(
        text._WindowsFileApi, "create_file", introduce_conflict
    )
    with pytest.raises(FileExistsError):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert [path for path in root.rglob("*") if path.is_file()] == [target]
    assert target.read_text(encoding="utf-8") == "competing writer"


@pytest.mark.skipif(os.name != "nt", reason="Windows file handles")
@pytest.mark.parametrize("interrupt_at", ["open_child", "create_file"])
def test_windows_interrupt_after_create_rolls_back_file(
    tmp_path, monkeypatch, interrupt_at
):
    root = tmp_path / "project"
    target = root / "README.md"
    method = "_open_child" if interrupt_at == "open_child" else "create_file"
    create = getattr(text._WindowsFileApi, method)

    def interrupt(self, path, *args, **kwargs):
        result = create(self, path, *args, **kwargs)
        if path == target:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(text._WindowsFileApi, method, interrupt)
    with pytest.raises(KeyboardInterrupt):
        ProjectInitializer().initialize(root, CreateOptions("maps"))

    assert not [path for path in root.rglob("*") if path.is_file()]
