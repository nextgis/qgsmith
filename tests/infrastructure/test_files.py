import os
from pathlib import Path

import pytest

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter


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
