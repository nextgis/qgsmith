"""Safe filesystem operations used by feature services."""

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass
class _PreparedWrite:
    """One temporary replacement and optional backup for a target file."""

    path: Path
    temporary_path: Path
    backup_path: Path | None


class AtomicTextWriter:
    """Own atomic UTF-8 replacement of project files."""

    def write(self, path: Path, content: str) -> None:
        """Atomically replace a text file, creating its parent directory."""
        self.write_many(((path, content),))

    def write_many(self, files: tuple[tuple[Path, str], ...]) -> None:
        """Write related files with rollback on failure."""
        prepared_writes = self._prepare(files)
        replaced_writes: list[_PreparedWrite] = []
        try:
            for prepared_write in prepared_writes:
                os.replace(prepared_write.temporary_path, prepared_write.path)
                replaced_writes.append(prepared_write)
        except BaseException:
            self._restore(replaced_writes)
            raise
        finally:
            self._cleanup(prepared_writes)

    @staticmethod
    def _prepare(files: tuple[tuple[Path, str], ...]) -> list[_PreparedWrite]:
        paths = [path for path, _ in files]
        if len(paths) != len(set(paths)):
            raise ValueError(
                "A grouped file write cannot contain duplicate paths"
            )
        prepared_writes: list[_PreparedWrite] = []
        try:
            for path, content in files:
                prepared_writes.append(
                    AtomicTextWriter._prepare_one(path, content)
                )
        except BaseException:
            AtomicTextWriter._cleanup(prepared_writes)
            raise
        return prepared_writes

    @staticmethod
    def _prepare_one(path: Path, content: str) -> _PreparedWrite:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as temporary_file:
            temporary_file.write(content)
            temporary_path = Path(temporary_file.name)
        os.chmod(temporary_path, mode)
        backup_path = AtomicTextWriter._backup(path) if path.exists() else None
        return _PreparedWrite(path, temporary_path, backup_path)

    @staticmethod
    def _backup(path: Path) -> Path:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as backup_file:
            backup_path = Path(backup_file.name)
        shutil.copy2(path, backup_path)
        return backup_path

    @staticmethod
    def _restore(prepared_writes: list[_PreparedWrite]) -> None:
        for prepared_write in reversed(prepared_writes):
            if prepared_write.backup_path is None:
                prepared_write.path.unlink(missing_ok=True)
            else:
                os.replace(prepared_write.backup_path, prepared_write.path)

    @staticmethod
    def _cleanup(prepared_writes: list[_PreparedWrite]) -> None:
        for prepared_write in prepared_writes:
            prepared_write.temporary_path.unlink(missing_ok=True)
            if prepared_write.backup_path is not None:
                prepared_write.backup_path.unlink(missing_ok=True)
