import json
import os
import re
from collections.abc import Iterator, Mapping, Set
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

from qgsmith.features.i18n.storage import Replacement, commit_files
from qgsmith.infrastructure.file_lock import file_lock
from qgsmith.project.context import ProjectContext
from qgsmith.project.paths import reject_python_cache, relative_path


@dataclass(frozen=True)
class _OwnedFile:
    device: int
    inode: int
    modified_ns: int
    digest: str

    @classmethod
    def at(cls, path: Path, data: bytes) -> "_OwnedFile":
        stat = path.stat()
        return cls(stat.st_dev, stat.st_ino, stat.st_mtime_ns, _digest(data))

    @classmethod
    def parse(cls, record: object) -> "_OwnedFile":
        if (
            not isinstance(record, list)
            or len(record) != 4
            or any(type(value) is not int for value in record[:3])
        ):
            raise ValueError("Invalid build receipt file identity")
        return cls(*record[:3], _valid_digest(record[3]))

    def matches(self, path: Path, data: bytes) -> bool:
        return self == self.at(path, data)


@dataclass(frozen=True)
class _PendingFile:
    target: Path
    staged: _OwnedFile
    replacing: bool


class BuildPublication:
    """Own publication and recovery for one package's generated outputs.

    A pending file stays hard-linked to the inode being published until the
    receipt is saved. Recovery checks identity and contents against that link;
    an independently created target with equal bytes grants no rights. The
    receipt keeps the published identity and digest for later updates.
    Preparation happens away from the recovery path; only a complete index
    is moved there. Cleanup checks each staged file against that index.
    Standalone i18n outputs use their own receipt, journal and lock even
    when their destination is also the root of a package build.
    """

    def __init__(
        self, project: ProjectContext, root: Path, *, standalone: bool = False
    ):
        self.project = project
        self.root = root
        # '+' cannot occur in a package name; standalone state cannot alias
        # another package's build receipt in the same directory.
        self.receipt = (
            root / f".qgsmith+i18n-{project.package_name}.json"
            if standalone
            else project.build_receipt(root)
        )
        self.pending = self.receipt.with_suffix(".pending")
        self.lock_path = self.receipt.with_suffix(".lock")
        self.standalone = standalone

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Exclude another publisher while reading or changing the output."""
        self._safe(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        with file_lock(self.lock_path):
            yield

    def publish(
        self,
        payload: Mapping[Path, bytes],
        *,
        inputs: Set[Path] = frozenset(),
        prune: bool = False,
    ) -> None:
        """Publish files under the lock and optionally prune stale outputs."""
        inputs = {path.resolve() for path in inputs}
        if {self.receipt, self.lock_path} & inputs or any(
            path.is_relative_to(self.pending) for path in inputs
        ):
            raise ValueError("Build state would overwrite a build input")
        original, owned = self._read_receipt()
        original = self._recover(original, owned)
        changes = [
            self._prepare(path, data, owned, inputs)
            for path, data in sorted(payload.items())
        ]
        stale = self._stale(owned, payload, inputs) if prune else []
        updated = [
            change for change in changes if change.original != change.data
        ]
        if updated:
            self._stage(updated)
            try:
                self._publish_pending(updated)
            except BaseException as error:
                try:
                    self._recover(original, owned)
                except (ValueError, OSError) as recovery_error:
                    raise error from recovery_error
                raise
            original = self._recover(original, owned)
        self._prune(stale, owned)
        if original != self._receipt_data(owned):
            self._save(original, owned)

    def _prepare(
        self,
        relative: Path,
        data: bytes,
        owned: dict[Path, _OwnedFile],
        inputs: Set[Path],
    ) -> Replacement:
        path = self._target(relative)
        if path in inputs:
            raise ValueError(
                f"Build output would overwrite a build input: {path}"
            )
        before = path.read_bytes() if path.exists() else None
        owner = owned.get(relative)
        if before is not None and (
            owner is None or not owner.matches(path, before)
        ):
            raise ValueError(f"Unmanaged build file: {path}")
        if before is None:
            owned.pop(relative, None)
        return Replacement(path, before, data)

    def _stage(self, changes: list[Replacement]) -> None:
        self._safe(self.pending)
        work = self._private_directory("prepare")
        stat = work.stat()
        identity = (stat.st_dev, stat.st_ino)
        prepared = {}
        try:
            records = [
                self._stage_record(work / str(index), change, prepared)
                for index, change in enumerate(changes)
            ]
            self._write_index(work, records, prepared)
            if self.pending.exists() or self.pending.is_symlink():
                raise ValueError(
                    f"Build publication already exists: {self.pending}"
                )
            work.rename(self.pending)
        except BaseException:
            if work.is_dir():
                self._discard_preparation(work, identity, prepared)
            raise

    def _stage_record(
        self,
        path: Path,
        change: Replacement,
        prepared: dict[Path, tuple[int, int]],
    ) -> _PendingFile:
        self._write_prepared(path, change.data, prepared)
        if change.original is not None:
            path.chmod(change.target.stat().st_mode & 0o777)
        return _PendingFile(
            change.target.relative_to(self.root),
            _OwnedFile.at(path, change.data),
            change.original is not None,
        )

    def _write_index(
        self,
        work: Path,
        records: list[_PendingFile],
        prepared: dict[Path, tuple[int, int]],
    ) -> None:
        files = [
            [
                record.target.as_posix(),
                astuple(record.staged),
                record.replacing,
            ]
            for record in records
        ]
        data = {
            "version": 2,
            "project": str(self.project.root),
            "files": files,
        }
        self._write_prepared(
            work / "index.json", json.dumps(data).encode(), prepared
        )

    @staticmethod
    def _write_prepared(
        path: Path, data: bytes, prepared: dict[Path, tuple[int, int]]
    ) -> None:
        with path.open("xb") as stream:
            stat = os.fstat(stream.fileno())
            prepared[path] = (stat.st_dev, stat.st_ino)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _discard_preparation(
        work: Path,
        identity: tuple[int, int],
        prepared: dict[Path, tuple[int, int]],
    ) -> None:
        if work.is_symlink():
            return
        stat = work.stat()
        if (stat.st_dev, stat.st_ino) != identity:
            return
        for path, file_identity in prepared.items():
            if path.is_file() and not path.is_symlink():
                stat = path.stat()
                if (stat.st_dev, stat.st_ino) == file_identity:
                    path.unlink()
        if not any(work.iterdir()):
            work.rmdir()

    def _publish_pending(self, changes: list[Replacement]) -> None:
        for change in changes:
            change.verify()
        for index, change in enumerate(changes):
            self._publish_file(self.pending / str(index), change)

    @staticmethod
    def _publish_file(staged: Path, change: Replacement) -> None:
        change.target.parent.mkdir(parents=True, exist_ok=True)
        change.verify()
        if change.original is None:
            os.link(staged, change.target)
            return
        sibling = staged.with_suffix(".replace")
        os.link(staged, sibling)
        os.replace(sibling, change.target)

    def _recover(
        self, original: bytes | None, owned: dict[Path, _OwnedFile]
    ) -> bytes | None:
        self._safe(self.pending)
        if not self.pending.exists():
            return original
        records, index_file = self._read_index()
        staged = self._pending_files(records, index_file)
        for index, record in enumerate(records):
            self._recover_file(index, record, owned)
        saved = self._save(original, owned)
        self._discard_pending(staged, index_file)
        return saved

    def _recover_file(
        self,
        index: int,
        record: _PendingFile,
        owned: dict[Path, _OwnedFile],
    ) -> None:
        staged = self.pending / str(index)
        target = self.root / record.target
        if self._confirmed(staged, target, record.staged):
            owned[record.target] = record.staged
        elif owned.get(record.target) == record.staged:
            return  # The receipt was saved before an interrupted cleanup.
        elif not staged.exists() and self._matches_file(target, record.staged):
            raise ValueError(
                f"Missing staged proof for build output: {target}"
            )
        elif not record.replacing:
            owned.pop(record.target, None)

    def _read_index(self) -> tuple[list[_PendingFile], _OwnedFile]:
        path = self.pending / "index.json"
        self._safe(path)
        if not path.is_file():
            raise ValueError(f"Unconfirmed build publication: {path}")
        contents = path.read_bytes()
        try:
            data = json.loads(contents)
        except ValueError as error:
            raise ValueError(f"Invalid build publication: {path}") from error
        if (
            not isinstance(data, dict)
            or data.get("version") != 2
            or data.get("project") != str(self.project.root)
            or not isinstance(data.get("files"), list)
            or not data["files"]
        ):
            raise ValueError(f"Invalid build publication: {path}")
        records = [self._read_record(record) for record in data["files"]]
        return records, _OwnedFile.at(path, contents)

    def _read_record(self, record: object) -> _PendingFile:
        if (
            not isinstance(record, list)
            or len(record) != 3
            or type(record[2]) is not bool
        ):
            raise ValueError(
                f"Invalid build publication record: {self.pending}"
            )
        name, staged, replacing = record
        return _PendingFile(
            self._relative(name), _OwnedFile.parse(staged), replacing
        )

    def _pending_files(
        self,
        records: list[_PendingFile],
        index_file: _OwnedFile,
    ) -> dict[str, _OwnedFile]:
        expected = {"index.json": index_file}
        for index, record in enumerate(records):
            expected[str(index)] = record.staged
            if record.replacing:
                expected[f"{index}.replace"] = record.staged
        found = {}
        for path in self.pending.iterdir():
            owner = expected.get(path.name)
            if owner is None or not self._matches_file(path, owner):
                raise ValueError(
                    f"Unconfirmed file in build publication: {path}"
                )
            found[path.name] = owner
        if found.pop("index.json", None) is None:
            raise ValueError(
                f"Build publication index disappeared: {self.pending}"
            )
        return found

    def _discard_pending(
        self, staged: dict[str, _OwnedFile], index_file: _OwnedFile
    ) -> None:
        for name, owner in staged.items():
            self._remove_pending_file(self.pending / name, owner)
        if {path.name for path in self.pending.iterdir()} != {"index.json"}:
            raise ValueError(
                f"Build publication changed during cleanup: {self.pending}"
            )
        # Retire the recovery name with the index still present, so an
        # interruption cannot leave an ambiguous, unindexed recovery directory.
        retired = self._private_directory("cleanup")
        directory = retired / "publication"
        self.pending.rename(directory)
        self._remove_pending_file(directory / "index.json", index_file)
        directory.rmdir()
        retired.rmdir()

    def _private_directory(self, purpose: str) -> Path:
        return Path(
            mkdtemp(dir=self.root, prefix=f"{self.pending.name}.{purpose}-")
        )

    @staticmethod
    def _matches_file(path: Path, owner: _OwnedFile) -> bool:
        return (
            not path.is_symlink()
            and path.is_file()
            and owner.matches(path, path.read_bytes())
        )

    def _remove_pending_file(self, path: Path, owner: _OwnedFile) -> None:
        if not self._matches_file(path, owner):
            raise ValueError(f"Unconfirmed file in build publication: {path}")
        path.unlink()

    @staticmethod
    def _confirmed(staged: Path, target: Path, owner: _OwnedFile) -> bool:
        return (
            not staged.is_symlink()
            and staged.is_file()
            and target.resolve() == target
            and target.is_file()
            and staged.samefile(target)
            and owner.matches(staged, staged.read_bytes())
        )

    def _stale(
        self,
        owned: dict[Path, _OwnedFile],
        payload: Mapping[Path, bytes],
        inputs: Set[Path],
    ) -> list[Replacement]:
        stale = []
        for relative in sorted(owned.keys() - payload.keys()):
            target = self.root / relative
            data = self._owned_bytes(target, owned[relative], inputs)
            if data is None:
                owned.pop(relative)
            else:
                stale.append(Replacement(target, data, data))
        return stale

    @staticmethod
    def _owned_bytes(
        target: Path, owner: _OwnedFile, inputs: Set[Path]
    ) -> bytes | None:
        if (
            target.resolve() != target
            or target in inputs
            or not target.is_file()
        ):
            return None
        data = target.read_bytes()
        return data if owner.matches(target, data) else None

    def _prune(
        self, stale: list[Replacement], owned: dict[Path, _OwnedFile]
    ) -> None:
        for item in stale:
            item.verify()
            relative = item.target.relative_to(self.root)
            if owned.pop(relative).matches(item.target, item.data):
                item.target.unlink()

    def _read_receipt(self) -> tuple[bytes | None, dict[Path, _OwnedFile]]:
        self._safe(self.receipt)
        if not self.receipt.exists():
            if not self.pending.exists():
                self._check_legacy()
            return None, {}
        original = self.receipt.read_bytes()
        data = json.loads(original)
        if not isinstance(data, dict) or data.get("project") != str(
            self.project.root
        ):
            raise ValueError(f"Invalid build receipt: {self.receipt}")
        files = data.get("files")
        if data.get("version") == 1 and isinstance(files, list):
            self._check_legacy()
            return original, {}
        if data.get("version") == 2 and isinstance(files, dict):
            self._check_legacy()
            return original, {}
        if data.get("version") != 3 or not isinstance(files, dict):
            raise ValueError(f"Invalid build receipt: {self.receipt}")
        return original, {
            self._relative(name): _OwnedFile.parse(record)
            for name, record in files.items()
        }

    def _check_legacy(self) -> None:
        package = (
            self.root
            if self.standalone
            else self.root / self.project.package_name
        )
        if any(
            (package / name).exists()
            for name in ("__init__.py", "metadata.txt")
        ):
            raise ValueError(
                f"Legacy build cannot prove ownership: {package}; "
                "choose a different build.output or move the old output aside"
            )

    def _save(
        self, original: bytes | None, owned: dict[Path, _OwnedFile]
    ) -> bytes:
        data = self._receipt_data(owned)
        commit_files([Replacement(self.receipt, original, data)])
        return data

    def _receipt_data(self, owned: dict[Path, _OwnedFile]) -> bytes:
        return (
            json.dumps(
                {
                    "version": 3,
                    "project": str(self.project.root),
                    "files": {
                        path.as_posix(): astuple(record)
                        for path, record in sorted(owned.items())
                    },
                },
                indent=2,
            ).encode("utf-8")
            + b"\n"
        )

    def _relative(self, text: object) -> Path:
        path = relative_path(text, "build receipt")
        package = Path(self.project.package_name)
        if not path.parts or (
            not self.standalone
            and (path == package or not path.is_relative_to(package))
        ):
            raise ValueError(f"Invalid build receipt path: {path}")
        return path

    def _target(self, relative: Path) -> Path:
        path = self.root / self._relative(relative.as_posix())
        reject_python_cache(
            path.relative_to(self.project.root)
            if path.is_relative_to(self.project.root)
            else path
        )
        self._safe(path)
        return path

    @staticmethod
    def _safe(path: Path) -> None:
        if path.resolve() != path or path.is_symlink():
            raise ValueError(f"Unsafe build output: {path}")


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _valid_digest(digest: object) -> str:
    if not isinstance(digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", digest
    ):
        raise ValueError("Invalid build receipt digest")
    return digest
