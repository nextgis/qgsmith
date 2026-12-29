# SPDX-License-Identifier: GPL-2.0-or-later

import os
import shutil
import stat
from pathlib import Path

import pytest

from qgsmith.infrastructure.filesystem import text
from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


def test_atomic_writer_cleans_staging_when_backup_copy_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_file = tmp_path / "new.txt"
    existing = tmp_path / "settings.json"
    existing.write_text("original", encoding="utf-8")

    def fail_copy(source, destination):
        Path(destination).write_text("partial backup", encoding="utf-8")
        raise OSError("backup failed")

    monkeypatch.setattr(shutil, "copy2", fail_copy)
    with pytest.raises(OSError, match="backup failed"):
        AtomicTextWriter().write_many(((new_file, "new"), (existing, "edit")))

    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_text(encoding="utf-8") == "original"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions are required")
def test_atomic_writer_preserves_existing_file_permissions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    path.write_text("old\n", encoding="utf-8")
    path.chmod(0o640)

    AtomicTextWriter().write(path, "new\n")

    assert path.read_text(encoding="utf-8") == "new\n"
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions are required")
def test_atomic_writer_applies_permissions_per_target(tmp_path: Path) -> None:
    wrapper = tmp_path / "wrapper"
    settings = tmp_path / "settings.json"
    wrapper.write_text("old", encoding="utf-8")
    wrapper.chmod(0o600)

    AtomicTextWriter().write_many(
        ((wrapper, "wrapper"), (settings, "settings")), modes={wrapper: 0o755}
    )

    assert wrapper.stat().st_mode & 0o777 == 0o755
    assert settings.stat().st_mode & 0o777 == 0o644


def test_atomic_writer_restores_earlier_files_when_group_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_path = tmp_path / "settings.json"
    launch_path = tmp_path / "launch.json"
    settings_path.write_text("old settings\n", encoding="utf-8")
    launch_path.write_text("old launch\n", encoding="utf-8")
    original_replace = os.replace

    def fail_launch_replacement(
        source: Path | str, target: Path | str
    ) -> None:
        if Path(target) == launch_path:
            raise OSError("simulated write failure")
        original_replace(source, target)

    monkeypatch.setattr(os, "replace", fail_launch_replacement)

    with pytest.raises(OSError, match="simulated write failure"):
        AtomicTextWriter().write_many(
            ((settings_path, "new settings\n"), (launch_path, "new launch\n"))
        )

    assert settings_path.read_text(encoding="utf-8") == "old settings\n"
    assert launch_path.read_text(encoding="utf-8") == "old launch\n"


def test_rollback_continues_and_reports_preserved_backup(
    tmp_path, monkeypatch
):
    first, second, last = (
        tmp_path / name for name in ("first", "second", "last")
    )
    first.write_text("first original", encoding="utf-8")
    second.write_text("second original", encoding="utf-8")
    replace = os.replace
    held_backup = None

    def fail_publication(source, target):
        if target == last:
            raise OSError("publication failed")
        replace(source, target)

    restore = os.rename if os.name == "nt" else os.link

    def fail_restore(source, target, **kwargs):
        nonlocal held_backup
        if target == second and Path(source).read_text() == "second original":
            held_backup = Path(source)
            raise OSError("restore refused")
        restore(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", fail_publication)
    monkeypatch.setattr(
        os, "rename" if os.name == "nt" else "link", fail_restore
    )
    with pytest.raises(OSError, match="publication failed") as caught:
        AtomicTextWriter().write_many(
            ((first, "new"), (second, "new"), (last, "new"))
        )

    assert first.read_text() == "first original"
    assert not second.exists()
    assert (
        held_backup is not None
        and held_backup.read_text() == "second original"
    )
    assert str(held_backup) in str(caught.value)
    assert "restore refused" in str(caught.value)
    assert isinstance(caught.value.__cause__, OSError)
    (published,) = tmp_path.glob(".qgsmith-recovery-*/second")
    assert published.read_text() == "new"
    assert str(published) in str(caught.value)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("replacement", [False, True])
def test_rollback_keeps_competing_edits(
    tmp_path, monkeypatch, existing, replacement
):
    target = tmp_path / "settings"
    if existing:
        target.write_text("original", encoding="utf-8")
    failing = tmp_path / "failure"
    replace = os.replace

    def edit_after_publish(source, destination):
        if destination != failing:
            replace(source, destination)
            return
        if replacement:
            other = tmp_path / "other"
            other.write_text("foreign", encoding="utf-8")
            replace(other, target)
        else:
            target.write_text("foreign", encoding="utf-8")
        raise OSError("publication failed")

    monkeypatch.setattr(os, "replace", edit_after_publish)
    with pytest.raises(OSError, match="published file changed") as caught:
        AtomicTextWriter().write_many(((target, "ours"), (failing, "fail")))

    assert target.read_text() == "foreign"
    preserved = set(tmp_path.iterdir()) - {target}
    if existing:
        (backup,) = preserved
        assert backup.read_text() == "original"
        assert str(backup) in str(caught.value)
    else:
        assert not preserved


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("claim_destination", [False, True])
def test_rollback_preserves_file_swapped_after_its_check(
    tmp_path, monkeypatch, existing, claim_destination
):
    target = tmp_path / "settings"
    failing = tmp_path / "launch"
    if existing:
        target.write_text("original", encoding="utf-8")
    replace = os.replace

    def swap_at_move(source, destination):
        if destination == failing:
            raise OSError("publication failed")
        if source == target:
            foreign = tmp_path / "foreign"
            foreign.write_text("foreign", encoding="utf-8")
            replace(foreign, target)
            replace(source, destination)
            if claim_destination:
                target.write_text("another writer", encoding="utf-8")
            return
        replace(source, destination)

    monkeypatch.setattr(os, "replace", swap_at_move)
    with pytest.raises(OSError, match="rollback incomplete") as caught:
        AtomicTextWriter().write_many(((target, "ours"), (failing, "fail")))

    if claim_destination:
        assert target.read_text() == "another writer"
        (saved,) = tmp_path.glob(".qgsmith-recovery-*/settings")
        assert saved.read_text() == "foreign"
        assert str(saved) in str(caught.value)
    else:
        assert target.read_text() == "foreign"
        assert not list(tmp_path.glob(".qgsmith-recovery-*"))
    if existing:
        (backup,) = tmp_path.glob(".settings.*")
        assert backup.read_text() == "original"
        assert str(backup) in str(caught.value)


@pytest.mark.parametrize("dangling", [False, True])
def test_atomic_writer_rejects_vscode_settings_symlink_before_writing(
    tmp_path, monkeypatch, dangling
):
    directory = tmp_path / ".vscode"
    directory.mkdir()
    settings = directory / "settings.json"
    launch = directory / "launch.json"
    target = tmp_path / "shared.json"
    if not dangling:
        target.write_text("original", encoding="utf-8")
    try:
        settings.symlink_to(target)
    except OSError as error:
        if os.name == "nt" and error.winerror == 1314:
            pytest.skip("Windows symlink privilege is unavailable")
        raise
    launches = []

    def fail_if_publishing(source, destination):
        launches.append(destination)
        raise OSError("launch write failed")

    monkeypatch.setattr(os, "replace", fail_if_publishing)
    with pytest.raises(OSError, match="Unsafe write target.*settings.json"):
        AtomicTextWriter().write_many(((settings, "ours"), (launch, "fail")))

    assert not launches
    assert settings.readlink() == target
    assert list(directory.iterdir()) == [settings]
    if dangling:
        assert not target.exists()
    else:
        assert target.read_text() == "original"


@pytest.mark.parametrize("existing", [False, True])
def test_interrupt_after_replace_accounts_for_the_completed_write(
    tmp_path, monkeypatch, existing
):
    target = tmp_path / "settings"
    if existing:
        target.write_text("original", encoding="utf-8")
    replace = os.replace
    interrupted = False

    def interrupt_after_replace(source, destination):
        nonlocal interrupted
        replace(source, destination)
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt_after_replace)
    with pytest.raises(KeyboardInterrupt):
        AtomicTextWriter().write_many(((target, "new"),))

    if existing:
        assert target.read_text() == "original"
    else:
        assert not target.exists()
    assert set(tmp_path.iterdir()) == ({target} if existing else set())


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory descriptors")
def test_interrupt_after_link_accounts_for_the_completed_write(
    tmp_path, monkeypatch
):
    target = tmp_path / "settings"
    link = os.link

    def interrupt_after_link(source, destination, **kwargs):
        link(source, destination, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", interrupt_after_link)
    with AtomicTextWriter().confined(tmp_path) as writer:
        with pytest.raises(KeyboardInterrupt):
            writer.write_many(((target, "new"),))

    assert not list(tmp_path.iterdir())


def test_read_only_staging_cleanup_keeps_preparation_error(
    tmp_path, monkeypatch
):
    first = tmp_path / "read-only"
    second = tmp_path / "second"
    second.write_text("original", encoding="utf-8")
    unlink = os.unlink

    def windows_unlink(path, **kwargs):
        if not os.stat(path).st_mode & stat.S_IWRITE:
            raise PermissionError("read-only")
        unlink(path, **kwargs)

    def fail_copy(*args, **kwargs):
        raise OSError("backup failed")

    monkeypatch.setattr(text, "_WINDOWS", True, raising=False)
    monkeypatch.setattr(shutil, "copy2", fail_copy)
    if os.name != "nt":
        monkeypatch.setattr(os, "unlink", windows_unlink)
    with pytest.raises(OSError, match="backup failed"):
        AtomicTextWriter().write_many(
            ((first, "new"), (second, "edit")), modes={first: 0o444}
        )

    assert list(tmp_path.iterdir()) == [second]
    assert second.read_text() == "original"


def test_staging_cleanup_failure_also_reports_preparation_error(
    tmp_path, monkeypatch
):
    target = tmp_path / "settings"
    target.write_text("original", encoding="utf-8")
    unlink = os.unlink
    failed = False

    def fail_copy(source, destination):
        raise OSError("backup failed")

    def fail_first_unlink(path, **kwargs):
        nonlocal failed
        if not failed:
            failed = True
            raise PermissionError("cleanup refused")
        unlink(path, **kwargs)

    monkeypatch.setattr(shutil, "copy2", fail_copy)
    monkeypatch.setattr(os, "unlink", fail_first_unlink)
    with pytest.raises(
        OSError, match="backup failed.*cleanup refused"
    ) as caught:
        AtomicTextWriter().write(target, "new")

    assert str(caught.value.__cause__) == "backup failed"
    assert target.read_text() == "original"
    assert len(list(tmp_path.iterdir())) == 2
