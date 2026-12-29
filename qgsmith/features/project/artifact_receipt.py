# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import stat
from contextlib import ExitStack
from dataclasses import astuple, dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from qgsmith.infrastructure.filesystem.atomic import CommitError, Replacement

from .build_state import FileIdentity
from .paths import relative_path


@dataclass(frozen=True)
class ArtifactReceipt:
    """Record identities for ZIP archives in one distribution directory.

    Bind the record to the project, package and output directory.
    Producers must record identities from files they created; reporting an
    existing pathname or a known ZIP layout does not establish ownership.
    """

    project: Path
    root: Path
    package: str
    state: Path | None = None

    def read(self, data: bytes) -> dict[Path, FileIdentity]:
        """Return verified scope metadata and decoded relative identities."""
        record = json.loads(data)
        if not isinstance(record, dict) or any(
            record.get(key) != value for key, value in self._header().items()
        ):
            raise ValueError("Receipt does not belong to this output")
        files = record.get("files")
        if not isinstance(files, dict):
            raise ValueError("Invalid artifact receipt files")
        return {
            self._relative(name): FileIdentity.parse(identity)
            for name, identity in files.items()
        }

    def archive_receipt(self, archive: Path) -> Path:
        """Return the sidecar used for this ZIP without extending its name."""
        key = sha256(
            os.fsencode(archive if self.state else archive.name)
        ).hexdigest()
        return (self.state or self.root) / f".qgsmith+dist-{key}.json"

    @property
    def lock_path(self) -> Path:
        """Return the persistent lock shared by writers and the cleaner."""
        return (self.state or self.root) / f".qgsmith+dist-{self.package}.lock"

    def check_archive(self, archive: Path) -> None:
        """Reject an existing archive without an exact ownership match."""
        _, owner = self._archive_record(archive)
        self._verify_archive(archive, owner)

    def publish_archive(self, archive: Path, staged: Path) -> None:
        """Replace the ZIP, then publish its prepared receipt under the lock.

        If ZIP replacement fails, the previous receipt stays intact. A failure
        after ZIP replacement leaves stale or missing evidence, which clean
        must reject. Refuse foreign sidecars before replacing the archive.
        """
        receipt = self.archive_receipt(archive)
        original, owner = self._archive_record(archive)
        existing = self._verify_archive(archive, owner)
        identity = file_identity(staged)
        content = {
            **self._header(),
            "files": {archive.name: astuple(identity)},
        }
        data = (json.dumps(content, indent=2) + "\n").encode("utf-8")
        replacement = Replacement(receipt, original, data)
        with ExitStack() as stack:
            prepared = replacement.stage(stack)
            replacement.verify()
            if self._verify_archive(archive, owner) != existing:
                raise ValueError(
                    f"Archive changed during publication: {archive}"
                )
            if existing:
                staged.replace(archive)
            else:
                os.link(staged, archive)
            try:
                staged.unlink(missing_ok=True)
                replacement.verify()
                if original is None:
                    os.link(prepared, receipt)
                else:
                    os.replace(prepared, receipt)
            except (OSError, ValueError) as error:
                raise CommitError(error, [archive]) from error

    def _archive_record(
        self, archive: Path
    ) -> tuple[bytes | None, FileIdentity | None]:
        receipt = self.archive_receipt(archive)
        try:
            original = regular_file(receipt)
        except FileNotFoundError:
            return None, None
        records = self.read(original)
        name = Path(archive.name)
        if records.keys() != {name}:
            raise ValueError(f"Unmanaged archive receipt: {receipt}")
        return original, records[name]

    @staticmethod
    def _verify_archive(archive: Path, owner: FileIdentity | None) -> bool:
        if archive.resolve() != archive:
            raise ValueError(f"Unsafe archive output: {archive}")
        try:
            existing = file_identity(archive)
        except FileNotFoundError:
            return False
        if owner != existing:
            raise ValueError(f"Unmanaged or modified ZIP archive: {archive}")
        return True

    def _header(self) -> dict[str, int | str]:
        return {
            "version": 1,
            "project": str(self.project),
            "root": str(self.root),
            "package": self.package,
            "scope": "dist",
        }

    def _relative(self, text: object) -> Path:
        path = relative_path(text, "archive receipt")
        if len(path.parts) != 1 or path.suffix != ".zip":
            raise ValueError(f"Invalid archive receipt path: {path}")
        return path


def regular_file(path: Path) -> bytes:
    """Read a single-linked regular file without following symbolic links."""
    with _open_regular(path) as stream:
        return stream.read()


def file_identity(path: Path) -> FileIdentity:
    """Hash a regular file and reject changes observed while reading it."""
    with _open_regular(path) as stream:
        before = os.fstat(stream.fileno())
        digest = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        current = path.lstat()
        if (
            not os.path.samestat(before, current)
            or before.st_ctime_ns != current.st_ctime_ns
            or path.resolve() != path
        ):
            raise ValueError(f"File changed while reading: {path}")
    return FileIdentity(
        before.st_dev, before.st_ino, before.st_mtime_ns, digest.hexdigest()
    )


def _open_regular(path: Path) -> BinaryIO:
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or path.resolve() != path
    ):
        raise ValueError(f"Not a regular file with one link: {path}")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    stream = os.fdopen(os.open(path, os.O_RDONLY | flags), "rb")
    opened = os.fstat(stream.fileno())
    if not os.path.samestat(before, opened) or opened.st_nlink != 1:
        stream.close()
        raise ValueError(f"File changed while opening: {path}")
    return stream
