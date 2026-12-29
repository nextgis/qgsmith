# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
from collections.abc import Iterator, Mapping, Set
from contextlib import ExitStack, contextmanager
from dataclasses import astuple
from pathlib import Path
from tempfile import mkdtemp

from qgsmith.features.project.build_state import (
    PENDING_INDEX,
    PENDING_VERSION,
    RECEIPT_VERSION,
    BuildState,
    FileIdentity,
    PendingFile,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import reject_python_cache
from qgsmith.infrastructure.filesystem.atomic import (
    CommitError,
    Replacement,
    commit_files,
)
from qgsmith.infrastructure.filesystem.locking import (
    LockError,
    UnsafeLockPath,
    file_lock,
)

from .destination import check_destination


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
        self._state = BuildState(
            project.root, root, project.package_name, standalone
        )
        self.receipt = self._state.receipt
        self.pending = self._state.pending
        self.lock_path = self.receipt.with_suffix(".lock")
        self.standalone = standalone

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Exclude another publisher while reading or changing the output."""
        check_destination(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.lock_path
        with ExitStack() as stack:
            try:
                stack.enter_context(file_lock(path))
            except UnsafeLockPath as error:
                raise ValueError(f"Unsafe build lock: {path}") from error
            except IsADirectoryError as error:
                raise ValueError(
                    f"Legacy build lock has no owner information: {path}; "
                    "verify no older qgsmith process is running "
                    "before moving it"
                ) from error
            except LockError as error:
                raise ValueError(f"Build output is locked: {path}") from error
            yield

    def has_state(self) -> bool:
        """Detect existing state without opening it or creating a lock."""
        return any(
            path.exists() or path.is_symlink()
            for path in (self.lock_path, self.receipt, self.pending)
        )

    def publish(
        self,
        payload: Mapping[Path, bytes],
        *,
        inputs: Set[Path] = frozenset(),
        prune: bool = False,
        fingerprints: Mapping[Path, str] | None = None,
        preserve: Set[Path] = frozenset(),
    ) -> None:
        """Publish files under the lock and optionally prune stale outputs.

        :param fingerprints: Successful generator keys for payload files.
            Payload files without a key invalidate any previous key. Recovery
            drops keys for interrupted writes and preserves ownership only
            when the journal confirms it.
        """
        inputs = self.check_inputs(inputs)
        original, owned = self._read_receipt()
        original = self._recover(original, owned)
        changes = [
            self._prepare(path, data, owned, inputs)
            for path, data in sorted(payload.items())
        ]
        stale = self._stale(owned, payload, inputs | preserve) if prune else []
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
            try:
                original = self._recover(original, owned)
            except (OSError, ValueError) as error:
                raise CommitError(
                    error, [change.target for change in updated]
                ) from error
        published = [change.target for change in updated]
        self._prune(stale, owned, published)
        entries = self._fingerprints(original)
        if prune:
            entries = {
                path: key
                for path, key in entries.items()
                if self.root / path in preserve
            }
        for path in payload:
            entries.pop(path, None)
        entries.update(fingerprints or {})
        entries = {path: entries[path] for path in owned if path in entries}
        if original != self._receipt_data(owned, entries):
            try:
                self._save(original, owned, entries)
            except (OSError, ValueError) as error:
                if published:
                    raise CommitError(error, published) from error
                raise

    def check_inputs(self, inputs: Set[Path]) -> set[Path]:
        """Resolve inputs and reject overlaps with publication state."""
        resolved = {path.resolve() for path in inputs}
        if {self.receipt, self.lock_path} & resolved or any(
            path.is_relative_to(self.pending) for path in resolved
        ):
            raise ValueError("Build state would overwrite a build input")
        return resolved

    def check_generator_targets(
        self, targets: Set[Path], inputs: Set[Path]
    ) -> None:
        """Reject unsafe paths before invoking a generator for them."""
        for relative in sorted(targets):
            path = self._target(relative)
            if path in inputs:
                raise ValueError(
                    f"Build output would overwrite a build input: {path}"
                )
            if path.exists() and not path.is_file():
                raise ValueError(f"Unmanaged build file: {path}")

    def generation_state(self) -> dict[Path, tuple[str, FileIdentity]]:
        """Read fingerprints and their associated ownership records."""
        # A partial publication proves ownership but not successful generation.
        self._safe(self.pending)
        if self.pending.exists():
            return {}
        original, owned = self._read_receipt()
        return {
            path: (key, owned[path])
            for path, key in self._fingerprints(original).items()
            if path in owned
        }

    def read_generated(
        self, relative: Path, owner: FileIdentity
    ) -> bytes | None:
        """Read an output only while it matches the receipt's identity."""
        return self._owned_bytes(self._target(relative), owner, frozenset())

    def _fingerprints(self, receipt: bytes | None) -> dict[Path, str]:
        if receipt is None:
            return {}
        raw = json.loads(receipt).get("generators", {})
        if not isinstance(raw, dict):
            return {}
        try:
            return {
                self._state.relative(path): value
                for path, value in raw.items()
                if isinstance(value, str) and len(value) == 64
            }
        except ValueError:
            return {}  # Optional cache data never grants ownership.

    def _prepare(
        self,
        relative: Path,
        data: bytes,
        owned: dict[Path, FileIdentity],
        inputs: Set[Path],
    ) -> Replacement:
        path = self._target(relative)
        if path in inputs:
            raise ValueError(
                f"Build output would overwrite a build input: {path}"
            )
        if path.exists() and not path.is_file():
            raise ValueError(f"Unmanaged build file: {path}")
        before = path.read_bytes() if path.exists() else None
        owner = owned.get(relative)
        if before is not None and (
            owner is None or not owner.matches(path, before)
        ):
            raise ValueError(f"Unmanaged build file: {path}")
        if before is None:
            owned.pop(relative, None)
        return Replacement(path, before, data)

    def check_targets(self, targets: list[Path], inputs: set[Path]) -> None:
        """Check output ownership without recovering or writing build state."""
        resolved = self.check_inputs(inputs)
        for path in (self.lock_path, self.receipt):
            self._safe(path)
            if path.exists() and not path.is_file():
                raise ValueError(f"Build state is not a regular file: {path}")
        self._safe(self.pending)
        if self.pending.exists() and not self.pending.is_dir():
            raise ValueError(
                f"Build journal is not a directory: {self.pending}"
            )
        _, owned = self._read_receipt()
        if self.pending.is_dir():
            self._inspect_pending(owned)
        for path in targets:
            self._prepare(path, b"", owned, resolved)

    def target_status(
        self,
        target: Path,
        fingerprint: str | None,
        *,
        expected: bytes | None = None,
    ) -> str:
        """Compare a verified output with its generator key or copied bytes."""
        path = self._target(target)
        if not path.exists():
            return "missing"
        if not path.is_file():
            return "unmanaged"
        original, owned = self._read_receipt()
        if self.pending.is_dir():
            self._inspect_pending(owned)
        identity = owned.get(target)
        if identity is None:
            return "unmanaged"
        actual = path.read_bytes()
        if not identity.matches(path, actual):
            return "unmanaged"
        if self.pending.exists():
            return "outdated"
        if expected is not None:
            return "current" if actual == expected else "outdated"
        recorded = self._fingerprints(original).get(target)
        if fingerprint is not None and recorded == fingerprint:
            return "current"
        return "outdated"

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
    ) -> PendingFile:
        self._write_prepared(path, change.data, prepared)
        if change.original is not None:
            path.chmod(change.target.stat().st_mode & 0o777)
        return PendingFile(
            change.target.relative_to(self.root),
            FileIdentity.at(path, change.data),
            change.original is not None,
        )

    def _write_index(
        self,
        work: Path,
        records: list[PendingFile],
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
            "version": PENDING_VERSION,
            "project": str(self.project.root),
            "files": files,
        }
        self._write_prepared(
            work / PENDING_INDEX, json.dumps(data).encode(), prepared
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
        published = []
        for index, change in enumerate(changes):
            try:
                self._publish_file(self.pending / str(index), change)
            except (OSError, ValueError) as error:
                if published:
                    raise CommitError(error, published) from error
                raise
            published.append(change.target)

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
        self, original: bytes | None, owned: dict[Path, FileIdentity]
    ) -> bytes | None:
        self._safe(self.pending)
        if not self.pending.exists():
            return original
        staged, index_file, records = self._inspect_pending(owned)
        fingerprints = self._fingerprints(original)
        for record in records:
            fingerprints.pop(record.target, None)
        saved = self._save(original, owned, fingerprints)
        self._discard_pending(staged, index_file)
        return saved

    def _inspect_pending(
        self, owned: dict[Path, FileIdentity]
    ) -> tuple[dict[str, FileIdentity], FileIdentity, list[PendingFile]]:
        """Apply journal evidence to in-memory ownership without writing."""
        records, index_file = self._read_index()
        staged = self._pending_files(records, index_file)
        for index, record in enumerate(records):
            self._recover_file(index, record, owned)
        return staged, index_file, records

    def _recover_file(
        self,
        index: int,
        record: PendingFile,
        owned: dict[Path, FileIdentity],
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

    def _read_index(self) -> tuple[list[PendingFile], FileIdentity]:
        path = self.pending / PENDING_INDEX
        self._safe(path)
        if not path.is_file():
            raise ValueError(f"Unconfirmed build publication: {path}")
        contents = path.read_bytes()
        records = self._state.read_pending(contents)
        return records, FileIdentity.at(path, contents)

    def _pending_files(
        self,
        records: list[PendingFile],
        index_file: FileIdentity,
    ) -> dict[str, FileIdentity]:
        expected = {PENDING_INDEX: index_file}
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
        if found.pop(PENDING_INDEX, None) is None:
            raise ValueError(
                f"Build publication index disappeared: {self.pending}"
            )
        return found

    def _discard_pending(
        self, staged: dict[str, FileIdentity], index_file: FileIdentity
    ) -> None:
        for name, owner in staged.items():
            self._remove_pending_file(self.pending / name, owner)
        if {path.name for path in self.pending.iterdir()} != {PENDING_INDEX}:
            raise ValueError(
                f"Build publication changed during cleanup: {self.pending}"
            )
        # Retire the recovery name with the index still present, so an
        # interruption cannot leave an ambiguous, unindexed recovery directory.
        retired = self._private_directory("cleanup")
        directory = retired / "publication"
        self.pending.rename(directory)
        self._remove_pending_file(directory / PENDING_INDEX, index_file)
        directory.rmdir()
        retired.rmdir()

    def _private_directory(self, purpose: str) -> Path:
        return Path(
            mkdtemp(dir=self.root, prefix=f"{self.pending.name}.{purpose}-")
        )

    @staticmethod
    def _matches_file(path: Path, owner: FileIdentity) -> bool:
        return (
            not path.is_symlink()
            and path.is_file()
            and owner.matches(path, path.read_bytes())
        )

    def _remove_pending_file(self, path: Path, owner: FileIdentity) -> None:
        if not self._matches_file(path, owner):
            raise ValueError(f"Unconfirmed file in build publication: {path}")
        path.unlink()

    @staticmethod
    def _confirmed(staged: Path, target: Path, owner: FileIdentity) -> bool:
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
        owned: dict[Path, FileIdentity],
        payload: Mapping[Path, bytes],
        inputs: Set[Path],
    ) -> list[Replacement]:
        stale = []
        for relative in sorted(owned.keys() - payload.keys()):
            target = self.root / relative
            if target in inputs:
                continue
            data = self._owned_bytes(target, owned[relative], inputs)
            if data is None:
                owned.pop(relative)
            else:
                stale.append(Replacement(target, data, data))
        return stale

    @staticmethod
    def _owned_bytes(
        target: Path, owner: FileIdentity, inputs: Set[Path]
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
        self,
        stale: list[Replacement],
        owned: dict[Path, FileIdentity],
        updated: list[Path],
    ) -> None:
        try:
            for item in stale:
                item.verify()
                relative = item.target.relative_to(self.root)
                if owned.pop(relative).matches(item.target, item.data):
                    item.target.unlink()
                    updated.append(item.target)
        except (OSError, ValueError) as error:
            raise CommitError(error, updated) from error

    def _read_receipt(self) -> tuple[bytes | None, dict[Path, FileIdentity]]:
        self._safe(self.receipt)
        if not self.receipt.exists():
            if not self.pending.exists():
                self._check_legacy()
            return None, {}
        original = self.receipt.read_bytes()
        files = self._state.read_receipt(original)
        if files is None:
            self._check_legacy()
            return original, {}
        return original, files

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
        self,
        original: bytes | None,
        owned: dict[Path, FileIdentity],
        fingerprints: Mapping[Path, str] | None = None,
    ) -> bytes:
        data = self._receipt_data(owned, fingerprints)
        commit_files([Replacement(self.receipt, original, data)])
        return data

    def _receipt_data(
        self,
        owned: dict[Path, FileIdentity],
        fingerprints: Mapping[Path, str] | None = None,
    ) -> bytes:
        data: dict[str, object] = {
            "version": RECEIPT_VERSION,
            "project": str(self.project.root),
            "files": {
                path.as_posix(): astuple(record)
                for path, record in sorted(owned.items())
            },
        }
        if fingerprints:
            data["generators"] = {
                path.as_posix(): key
                for path, key in sorted(fingerprints.items())
            }
        return json.dumps(data, indent=2).encode("utf-8") + b"\n"

    def _target(self, relative: Path) -> Path:
        path = self.root / self._state.relative(relative.as_posix())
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
